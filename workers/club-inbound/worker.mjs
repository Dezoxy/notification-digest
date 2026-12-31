const CIRCLE_SENDER = "no-reply@notification.circle.so";
const CIRCLE_DOMAIN = "notification.circle.so";
const MAX_AUTH_HEADER = 8192;
const MAX_HEADER_BYTES = 32 * 1024;
const MAX_ACK_BYTES = 128;
const RETENTION_SECONDS = 14 * 24 * 60 * 60;
const MAX_FINGERPRINTS = 4096;
const encoder = new TextEncoder();

async function digest(text) {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", encoder.encode(text)));
}

async function authorized(request, token) {
  const header = request.headers.get("authorization") ?? "";
  if (!token || !header.startsWith("Bearer ") || header.length > 1024) return false;
  const [presented, expected] = await Promise.all([digest(header.slice(7)), digest(token)]);
  let mismatch = 0;
  for (let i = 0; i < expected.length; i++) mismatch |= presented[i] ^ expected[i];
  return mismatch === 0;
}

function address(value) {
  if (!value) return null;
  const match = /^(?:(?:"[^"\\]*"\s*|[^<>,";]*)<([^\s@<>,";]+@[a-z0-9.-]+)>|([^\s@<>,";]+@[a-z0-9.-]+))$/i.exec(
    value.trim(),
  );
  return (match?.[1] ?? match?.[2])?.toLowerCase() ?? null;
}

function domain(value) {
  return value?.split("@").at(-1)?.toLowerCase();
}

// Retain ordered header fields only. Fetch Headers would join repeated fields,
// losing where the trusted Authentication-Results ends.
async function orderedHeaders(raw) {
  const reader = raw.getReader();
  const bytes = new Uint8Array(MAX_HEADER_BYTES);
  let length = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return [];
      for (const byte of value) {
        if (length === bytes.length) return [];
        bytes[length++] = byte;
        if (length >= 4 && byte === 10 && bytes[length - 2] === 13 &&
            bytes[length - 3] === 10 && bytes[length - 4] === 13) {
          const fields = [];
          const text = new TextDecoder("latin1").decode(bytes.subarray(0, length - 4));
          for (const line of text.split("\r\n")) {
            if (/^[ \t]/.test(line) && fields.length) {
              fields.at(-1)[1] += " " + line.trim();
            } else {
              const field = /^([!-9;-~]+):([^\r\n]*)$/.exec(line);
              if (!field) return [];
              fields.push([field[1].toLowerCase(), field[2].trim()]);
            }
          }
          return fields;
        }
      }
    }
  } finally {
    await reader.cancel();
  }
}

// Cloudflare is the receiving MX and prepends its field. Parse that single
// raw field, refusing forms outside the supported, unambiguous grammar.
function cloudflareResults(value) {
  if (!value || value.length > MAX_AUTH_HEADER) return [];
  const head = /^\s*mx\.cloudflare\.net(?:[ \t]+1)?\s*;/i.exec(value);
  if (!head) return [];
  let depth = 0;
  let results = "";
  for (const char of value.slice(head[0].length)) {
    if (char === "," && depth === 0) return [];
    if (char === '"' || char === "\\") return [];
    if (char === "(") {
      depth++;
      if (depth === 1) results += " ";
    } else if (char === ")") {
      depth--;
      if (depth < 0) return [];
    } else if (depth === 0) {
      results += char;
    }
  }
  return depth === 0 ? results.toLowerCase().split(";").map((part) => part.trim()) : [];
}

function passes(results, method, property, expected) {
  const matching = results.filter((result) =>
    result.startsWith(method + "=") &&
    (method !== "spf" || result.split(/\s+/).some((part) => part.startsWith(property + "=")))
  );
  return matching.length > 0 && matching.every((result) => {
    const [verdict, ...properties] = result.split(/\s+/);
    const values = properties.filter((part) => part.startsWith(property + "="));
    const identity = values[0]?.slice(property.length + 1);
    const verifiedDomain = method === "spf" && identity?.includes("@")
      ? domain(address(identity))
      : identity;
    return verdict === method + "=pass" &&
      values.length === 1 &&
      verifiedDomain === expected;
  });
}

async function verifiedMessageId(message, env) {
  const recipient = env.CLUB_TRIGGER_RECIPIENT?.toLowerCase();
  const forwarder = env.CLUB_FORWARDER_DOMAIN?.toLowerCase();
  if (!recipient || !forwarder || message.to?.toLowerCase() !== recipient ||
      domain(address(message.from)) !== forwarder) {
    return null;
  }
  const headers = await orderedHeaders(message.raw);
  const from = headers.filter(([name]) => name === "from");
  if (from.length !== 1 || address(from[0][1]) !== CIRCLE_SENDER) return null;
  const results = cloudflareResults(headers.find(([name]) => name === "authentication-results")?.[1]);
  if (!passes(results, "dmarc", "header.from", CIRCLE_DOMAIN) ||
      !passes(results, "spf", "smtp.mailfrom", forwarder)) {
    return null;
  }
  const ids = headers.filter(([name]) => name === "message-id");
  return ids.length === 1 ? ids[0][1] : null;
}

async function ackGeneration(request) {
  if (request.headers.get("content-type")?.split(";")[0].trim() !== "application/json") {
    return null;
  }
  const reader = request.body?.getReader();
  if (!reader) return null;
  const bytes = new Uint8Array(MAX_ACK_BYTES);
  let length = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (length + value.length > bytes.length) {
        await reader.cancel();
        return null;
      }
      bytes.set(value, length);
      length += value.length;
    }
    const generation = JSON.parse(new TextDecoder().decode(bytes.subarray(0, length)))?.generation;
    return Number.isSafeInteger(generation) && generation >= 0 ? generation : null;
  } catch {
    return null;
  }
}

export default {
  async email(message, env) {
    let messageId;
    try {
      messageId = await verifiedMessageId(message, env);
    } catch {
      return;
    }
    if (!messageId || messageId.length > 255 || !/^<[^<>\s@]+@[^<>\s@]+>$/.test(messageId)) {
      return;
    }
    const fingerprint = Array.from(await digest(messageId), (byte) =>
      byte.toString(16).padStart(2, "0")
    ).join("");
    const now = Math.floor(Date.now() / 1000);
    const db = env.CLUB_TRIGGER_DB;
    try {
      await db.batch([
        db.prepare("DELETE FROM received_notifications WHERE received_at < ?")
          .bind(now - RETENTION_SECONDS),
        db.prepare(
          "INSERT OR IGNORE INTO received_notifications (fingerprint, received_at) VALUES (?, ?)"
        ).bind(fingerprint, now),
        db.prepare(
          "DELETE FROM received_notifications WHERE fingerprint IN (" +
          "SELECT fingerprint FROM received_notifications ORDER BY received_at DESC, fingerprint DESC " +
          "LIMIT -1 OFFSET ?)"
        ).bind(MAX_FINGERPRINTS),
      ]);
    } catch {
      console.error("club_trigger_store_failed");
    }
  },

  async fetch(request, env) {
    const path = new URL(request.url).pathname;
    if (path !== "/pending" && path !== "/ack") return new Response(null, { status: 404 });
    if (!(await authorized(request, env.CLUB_TRIGGER_TOKEN))) {
      return new Response(null, { status: 401 });
    }
    const db = env.CLUB_TRIGGER_DB;
    try {
      if (path === "/pending" && request.method === "GET") {
        const state = await db.prepare(
          "SELECT generation, acknowledged FROM trigger_state WHERE singleton = 1"
        ).first();
        if (!state) return new Response(null, { status: 503 });
        return Response.json(state, { headers: { "cache-control": "no-store" } });
      }
      if (path === "/ack" && request.method === "POST") {
        const generation = await ackGeneration(request);
        if (generation === null) return new Response(null, { status: 400 });
        await db.prepare(
          "UPDATE trigger_state SET acknowledged = MAX(acknowledged, ?) " +
          "WHERE singleton = 1 AND generation >= ?"
        ).bind(generation, generation).run();
        return new Response(null, { status: 204 });
      }
      return new Response(null, { status: 405 });
    } catch {
      console.error("club_trigger_store_failed");
      return new Response(null, { status: 503 });
    }
  },
};
