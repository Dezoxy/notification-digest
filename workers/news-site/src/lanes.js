// Lane posts: the `positions` and `patreon` lanes of the digest runner.
//
// They live in their OWN table, lane_posts, and this is the only module that
// names it: no site, search, arc or push query selects from it, so
// those lanes cannot reach the HTML site by construction (test/lanes.test.mjs
// greps the sources to keep it that way). Written by PUT /ingest/lane/:id,
// read only by the MCP `list_lane_posts` tool.

import { MAX_BODY_FIELD_BYTES, MAX_REQUEST_BYTES, TIMEZONE } from "./config.js";
import { badRequest, json } from "./http.js";
import { keyMatches } from "./auth.js";
import { budapestDateParts } from "./dates.js";
import { SCHEMA_VERSION, budapestIso, ymdString } from "./api.js";
import { byteLength, isNonEmptyString, isValidCreatedAt } from "./ingest.js";

export const LANES = ["positions", "patreon"];
export const LANE_DEFAULT_LIMIT = 5;
export const LANE_MAX_LIMIT = 20;
const SOURCE_URL_MAX_LEN = 2048;

// ── ingest ──────────────────────────────────────────────────────────────

export async function handleLaneIngest(request, env, idParam) {
  const id = Number(idParam);
  if (!Number.isInteger(id) || id <= 0) {
    return badRequest("id must be a positive integer");
  }

  // Same fail-closed gate as handleIngest.
  const provided = request.headers.get("x-ingest-key") ?? "";
  if (!env.INGEST_KEY || !(await keyMatches(provided, env.INGEST_KEY))) {
    return json({ error: "unauthorized" }, 401);
  }

  const contentLength = Number(request.headers.get("content-length") ?? "0");
  if (contentLength > MAX_REQUEST_BYTES) {
    return badRequest("payload too large");
  }
  let raw;
  try {
    raw = await request.text();
  } catch {
    return badRequest("could not read request body");
  }
  if (byteLength(raw) > MAX_REQUEST_BYTES) {
    return badRequest("payload too large");
  }

  let payload;
  try {
    payload = JSON.parse(raw);
  } catch {
    return badRequest("body must be valid JSON");
  }
  const validated = validateLanePayload(payload);
  if (!validated.ok) {
    return badRequest(validated.error);
  }
  const p = validated.value;

  // Idempotent like digests: a re-run of the same runner id overwrites. No
  // push fan-out: a lane post is never announced.
  try {
    await env.DB.prepare(
      `INSERT INTO lane_posts (id, lane, created_at, item_count, body_md, source_url)
       VALUES (?, ?, ?, ?, ?, ?)
       ON CONFLICT(id) DO UPDATE SET
         lane       = excluded.lane,
         created_at = excluded.created_at,
         item_count = excluded.item_count,
         body_md    = excluded.body_md,
         source_url = excluded.source_url`,
    )
      .bind(id, p.lane, p.created_at, p.item_count, p.body_md, p.source_url)
      .run();
  } catch {
    return json({ error: "database error" }, 500);
  }
  return json({ ok: true }, 200);
}

export function validateLanePayload(payload) {
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    return { ok: false, error: "body must be a JSON object" };
  }
  const { lane, created_at, item_count, body_md, source_url } = payload;
  if (!LANES.includes(lane)) {
    return { ok: false, error: 'lane must be "positions" or "patreon"' };
  }
  if (!isValidCreatedAt(created_at)) {
    return { ok: false, error: "created_at must be a valid date string" };
  }
  if (!Number.isInteger(item_count) || item_count < 0) {
    return { ok: false, error: "item_count must be a non-negative integer" };
  }
  if (!isNonEmptyString(body_md, MAX_BODY_FIELD_BYTES)) {
    return { ok: false, error: "body_md must be a non-empty string within size limits" };
  }
  if (
    source_url != null &&
    (typeof source_url !== "string" ||
      source_url.length > SOURCE_URL_MAX_LEN ||
      !source_url.startsWith("https://"))
  ) {
    return { ok: false, error: "source_url must be an https:// URL of at most 2048 characters" };
  }
  return {
    ok: true,
    value: { lane, created_at, item_count, body_md, source_url: source_url ?? null },
  };
}

// ── MCP read ────────────────────────────────────────────────────────────

// Newest first. `limit` is already validated by the caller (1..LANE_MAX_LIMIT).
// With `sinceId`, only posts whose id is greater (ids follow ingest order).
export async function listLanePosts(env, lane, limit, sinceId = null) {
  const since = sinceId === null ? "" : " AND id > ?";
  const { results } = await env.DB.prepare(
    `SELECT id, lane, created_at, item_count, body_md, source_url FROM lane_posts
     WHERE lane = ?${since} ORDER BY created_at DESC, id DESC LIMIT ?`,
  )
    .bind(...(sinceId === null ? [lane, limit] : [lane, sinceId, limit]))
    .all();
  return results.map((row) => {
    const created = new Date(row.created_at);
    return {
      post_id: row.id,
      lane: row.lane,
      date: ymdString(budapestDateParts(created)),
      published_at: budapestIso(created),
      published_at_utc: created.toISOString().slice(0, 19) + "Z",
      item_count: row.item_count,
      ...(row.source_url ? { source_url: row.source_url } : {}),
      content: { format: "markdown", body: row.body_md },
    };
  });
}

// The highest lane post id across both lanes, or null when there are none.
export async function maxLanePostId(env) {
  const row = await env.DB.prepare("SELECT MAX(id) AS id FROM lane_posts").first();
  return row?.id ?? null;
}

export function lanePostsPayload(lane, posts) {
  return {
    schema_version: SCHEMA_VERSION,
    lane,
    timezone: TIMEZONE,
    count: posts.length,
    posts,
  };
}
