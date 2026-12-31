import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";

import worker from "../worker.mjs";

const MIGRATION = readFileSync(new URL("../migrations/0001_trigger.sql", import.meta.url), "utf8");
const AUTH = "mx.cloudflare.net; " +
  "spf=pass (forwarded with SRS0=x=y) smtp.mailfrom=SRS0=x=y@forwarder.example; " +
  "dmarc=pass header.from=notification.circle.so";

function setup(t) {
  const sqlite = new DatabaseSync(":memory:");
  t.after(() => sqlite.close());
  sqlite.exec(MIGRATION);
  const env = {
    CLUB_TRIGGER_TOKEN: "synthetic-test-token",
    CLUB_TRIGGER_RECIPIENT: "inbound@example.net",
    CLUB_FORWARDER_DOMAIN: "forwarder.example",
    CLUB_TRIGGER_DB: {
      prepare(sql) {
        const statement = sqlite.prepare(sql);
        const bound = (...params) => ({
          first: async () => statement.get(...params),
          run: async () => statement.run(...params),
        });
        return { ...bound(), bind: bound };
      },
      async batch(statements) {
        sqlite.exec("BEGIN");
        try {
          for (const statement of statements) await statement.run();
          sqlite.exec("COMMIT");
        } catch (error) {
          sqlite.exec("ROLLBACK");
          throw error;
        }
      },
    },
  };
  const request = (path, data, token = env.CLUB_TRIGGER_TOKEN) => worker.fetch(
    new Request("https://worker.example" + path, {
      method: data === undefined ? "GET" : "POST",
      headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
      body: data === undefined ? undefined : JSON.stringify(data),
    }),
    env,
  );
  return { env, request, sqlite };
}

function mail(id, {
  from, auth = AUTH, envelope, to = "inbound@example.net", extra = "",
} = {}) {
  const raw = [
    "Authentication-Results: " + auth,
    "From: " + (from ?? "Circle <no-reply@notification.circle.so>"),
    "Message-ID: " + id,
    "Subject: =?UTF-8?B?RWd5IHRldHN6xZFsZWdlcyBjaWtrY8OtbQ==?=",
    ...(extra ? [extra] : []),
    "",
    "",
  ].join("\r\n");
  const bytes = new TextEncoder().encode(raw);
  let offset = 0;
  return {
    from: envelope ?? "SRS0=x=y@forwarder.example",
    to,
    raw: new ReadableStream({
      pull(controller) {
        assert.ok(offset < bytes.length, "the Worker must stop before reading the message body");
        const end = Math.min(offset + 17, bytes.length);
        controller.enqueue(bytes.subarray(offset, end));
        offset = end;
      },
    }, { highWaterMark: 0 }),
    get headers() {
      assert.fail("the Worker must use the ordered raw header fields");
    },
  };
}

test("HTTP requires configured bearer and starts at zero", async (t) => {
  const { env, request } = setup(t);
  const unauthorized = await request("/pending", undefined, "wrong");
  assert.equal(unauthorized.status, 401);
  assert.equal((await request("/ack", { generation: 1 }, "wrong")).status, 401);
  assert.deepEqual(await (await request("/pending")).json(), { generation: 0, acknowledged: 0 });
  env.CLUB_TRIGGER_TOKEN = "";
  assert.equal((await request("/pending")).status, 401);
});

test("verified messages coalesce and deduplicate, preserving newer generations on ACK", async (t) => {
  const { env, request, sqlite } = setup(t);
  await worker.email(mail("<first@creator.example>"), env);
  await worker.email(mail("<first@creator.example>"), env);
  const seen = await request("/pending");
  assert.equal(seen.headers.get("cache-control"), "no-store");
  assert.deepEqual(await seen.json(), { generation: 1, acknowledged: 0 });
  await worker.email(mail("<second@creator.example>", {
    auth: AUTH.replace("spf=pass", "spf=softfail smtp.helo=helo.example;\r\n\tspf=pass"),
    from: '"Circle, Notifications" <no-reply@notification.circle.so>',
    extra: "Authentication-Results: mx.attacker.example; dmarc=fail",
  }), env);
  assert.equal((await request("/ack", { generation: 1 })).status, 204);
  assert.deepEqual(await (await request("/pending")).json(), { generation: 2, acknowledged: 1 });
  for (const generation of [0, 3, 1]) {
    assert.equal((await request("/ack", { generation })).status, 204);
  }
  assert.deepEqual(await (await request("/pending")).json(), { generation: 2, acknowledged: 1 });
  assert.equal((await request("/ack", { generation: 2 })).status, 204);
  assert.deepEqual(await (await request("/pending")).json(), { generation: 2, acknowledged: 2 });
  const retained = sqlite.prepare("SELECT fingerprint FROM received_notifications").all();
  assert.equal(retained.length, 2);
  assert.ok(retained.every(({ fingerprint }) => /^[a-f0-9]{64}$/.test(fingerprint)));
});

test("fails closed on absent, forged, ambiguous or nonaligned authentication", async (t) => {
  const { env, request } = setup(t);
  const cases = [
    { auth: "" },
    { auth: "mx.attacker.example; " + AUTH },
    { auth: AUTH.replace("dmarc=pass", "dmarc=fail"), extra: "Authentication-Results: " + AUTH },
    { auth: AUTH.replace("dmarc=pass", "dmarc=fail") + ", " + AUTH },
    { auth: AUTH.replace("dmarc=pass", "dkim=pass") },
    { auth: AUTH.replace("header.from=notification", "header.from=other@notification") },
    { auth: AUTH + "; dmarc=fail header.from=notification.circle.so" },
    { auth: AUTH.replace("dmarc=pass", "(ignored; dmarc=pass header.from=notification.circle.so)") },
    { auth: AUTH.replace("spf=pass", "spf=fail") },
    { auth: AUTH.replace("smtp.mailfrom=SRS0=x=y@forwarder.example", "smtp.mailfrom=elsewhere.example") },
    { from: "no-reply@notification.circle.so.attacker.example" },
    { from: "no-reply@notification.circle.so, mail@elsewhere.example" },
    { extra: "From: other@elsewhere.example" },
    { extra: "Message-ID: <another@creator.example>" },
    { envelope: "direct@notification.circle.so" },
    { to: "other@example.net" },
  ];
  for (const [index, options] of cases.entries()) {
    await worker.email(mail(`<id-${index}@creator.example>`, options), env);
  }
  await worker.email(mail("missing-or-unusable"), env);
  assert.deepEqual(await (await request("/pending")).json(), { generation: 0, acknowledged: 0 });
});

test("refuses an oversized or unterminated header section", async (t) => {
  const { env, request } = setup(t);
  await worker.email(mail("<big@creator.example>", { extra: "X-Large: " + "x".repeat(34_000) }), env);
  const truncated = mail("<truncated@creator.example>");
  truncated.raw = new ReadableStream({ start(controller) { controller.close(); } });
  await worker.email(truncated, env);
  assert.deepEqual(await (await request("/pending")).json(), { generation: 0, acknowledged: 0 });
});

test("expired and excess fingerprints are pruned on the next verified message", async (t) => {
  const { env, request, sqlite } = setup(t);
  const now = Math.floor(Date.now() / 1000);
  sqlite.prepare("INSERT INTO received_notifications VALUES (?, ?)").run("expired", now - 15 * 86400);
  sqlite.exec(`
    WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i < 4097)
    INSERT INTO received_notifications SELECT 'existing-' || i, ${now} - 1 FROM n;
  `);
  await worker.email(mail("<recent@creator.example>"), env);
  assert.equal(sqlite.prepare("SELECT count(*) AS n FROM received_notifications").get().n, 4096);
  assert.equal(sqlite.prepare("SELECT fingerprint FROM received_notifications WHERE fingerprint='expired'").get(), undefined);
  assert.deepEqual(await (await request("/pending")).json(), { generation: 4099, acknowledged: 0 });
});

test("rejects malformed or oversized ACK bodies", async (t) => {
  const { env, request } = setup(t);
  for (const generation of [-1, 0.1, "1", Number.MAX_SAFE_INTEGER + 1, "a".repeat(130)]) {
    assert.equal((await request("/ack", { generation })).status, 400);
  }
  const bad = await worker.fetch(new Request("https://worker.example/ack", {
    method: "POST",
    headers: { authorization: `Bearer ${env.CLUB_TRIGGER_TOKEN}`, "content-type": "application/json" },
    body: '{"generation":',
  }), env);
  assert.equal(bad.status, 400);
});
