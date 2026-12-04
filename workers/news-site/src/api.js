// Shared read functions behind the MCP tools (src/mcp.js): the digest reads
// for every `digests.kind` ('daily', 'window', 'weekly'), the edition object
// they all return, and the health document. There is no HTTP route here; the
// MCP server is the only caller. An edition's `date` is the Europe/Budapest
// calendar date of its created_at; storage and range comparisons stay UTC
// text, like every other created_at query in this Worker.

import { TIMEZONE } from "./config.js";
import { budapestDateParts, budapestOffsetMinutes } from "./dates.js";

export const SCHEMA_VERSION = "1.0";
export const DEFAULT_LIMIT = 7;
export const MAX_LIMIT = 14;
export const WINDOW_DEFAULT_LIMIT = 4;
export const WINDOW_MAX_LIMIT = 12;
export const WEEKLY_DEFAULT_LIMIT = 4;
export const WEEKLY_MAX_LIMIT = 12;
// Windows run every 6 hours; 7 hours leaves room for one slow run.
const WINDOW_OVERDUE_MINUTES = 420;
const DATE_SHAPE = /^\d{4}-\d{2}-\d{2}$/;

// Never select provenance (internal), body_html or the *_hu columns.
const EDITION_COLUMNS =
  "id, created_at, tldr, item_count, section_count, body_md, source_counts, failed_sources, topics, deltas";

export const API_HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "private, no-store",
  "referrer-policy": "no-referrer",
  "x-robots-tag": "noindex, nofollow",
  "x-content-type-options": "nosniff",
};

const pad = (n) => String(n).padStart(2, "0");
export const ymdString = ({ y, m, d }) => `${y}-${pad(m)}-${pad(d)}`;

function parseJson(text, fallback) {
  if (text == null) return fallback;
  try {
    const value = JSON.parse(text);
    return value ?? fallback;
  } catch {
    return fallback;
  }
}

// created_at as Budapest wall-clock time with its real offset (DST-correct).
export function budapestIso(date) {
  const offset = budapestOffsetMinutes(date);
  const local = new Date(date.getTime() + offset * 60000).toISOString().slice(0, 19);
  const sign = offset < 0 ? "-" : "+";
  const abs = Math.abs(offset);
  return `${local}${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
}

const LINK_RE = /\[([^\]]*)\]\((https?:\/\/[^)\s]+)\)/g;

function extractSources(md) {
  const seen = new Set();
  const sources = [];
  for (const [, label, url] of md.matchAll(LINK_RE)) {
    if (seen.has(url)) continue;
    seen.add(url);
    sources.push({ label, url });
  }
  return sources;
}

async function sha256Hex(text) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function pick(obj, keys) {
  return Object.fromEntries(keys.filter((k) => obj[k] !== undefined).map((k) => [k, obj[k]]));
}

function arrayOfObjects(text, keys) {
  const parsed = parseJson(text, []);
  if (!Array.isArray(parsed)) return [];
  return parsed.filter((x) => x && typeof x === "object").map((x) => pick(x, keys));
}

// What identifies a digest row: its id string, Budapest date and title. Shared
// by the full edition object and the search summaries so the two cannot drift.
function digestHead(row, type) {
  const created = new Date(row.created_at);
  const date = ymdString(budapestDateParts(created));
  if (type === "window") {
    return {
      created,
      date,
      edition_id: `window-${row.id}`,
      title: `Window digest — ${budapestIso(created).slice(0, 16).replace("T", " ")}`,
    };
  }
  if (type === "weekly") {
    return {
      created,
      date,
      edition_id: `weekly-${row.id}`,
      title: `Weekly brief — ${date}`,
    };
  }
  return { created, date, edition_id: `daily-${date}`, title: `Daily brief — ${date}` };
}

// Daily editions, 6-hourly window digests and weekly briefs share one object
// shape; only the id, type and title differ. The daily and window output must
// stay byte-identical.
async function buildEdition(row, type = "daily") {
  const { created, date, edition_id, title } = digestHead(row, type);
  const body = row.body_md ?? "";
  const sourceCounts = parseJson(row.source_counts, null);
  const failed = parseJson(row.failed_sources, []);
  return {
    schema_version: SCHEMA_VERSION,
    edition_id,
    digest_id: row.id,
    edition_type: type,
    status: "complete",
    date,
    timezone: TIMEZONE,
    published_at: budapestIso(created),
    published_at_utc: created.toISOString().slice(0, 19) + "Z",
    title,
    tldr: row.tldr,
    content: { format: "markdown", body },
    sources: extractSources(body),
    topics: arrayOfObjects(row.topics, ["slug", "label", "key"]),
    deltas: arrayOfObjects(row.deltas, ["slug", "previously", "now"]),
    stats: {
      item_count: row.item_count,
      section_count: row.section_count,
      source_counts:
        sourceCounts && typeof sourceCounts === "object" && !Array.isArray(sourceCounts)
          ? sourceCounts
          : null,
    },
    failed_sources: Array.isArray(failed) ? failed : [],
    content_hash: `sha256:${await sha256Hex(body)}`,
  };
}

function todayYmd() {
  return ymdString(budapestDateParts(new Date()));
}

// Strict calendar validation: Date.UTC rolls 2026-02-30 over to March, so
// the round trip must reproduce the input.
function parseDateParam(s) {
  const [y, m, d] = s.split("-").map(Number);
  const probe = new Date(Date.UTC(y, m - 1, d));
  if (probe.getUTCFullYear() !== y || probe.getUTCMonth() !== m - 1 || probe.getUTCDate() !== d) {
    return null;
  }
  return { y, m, d };
}

// Budapest-local midnight as a UTC ISO string. dates.js's budapestMidnightUtcIso
// samples the offset at NOON, which is wrong on a DST transition day (the
// transition falls between midnight and noon), so a row near the boundary would
// land on the wrong date. Here the offset is re-checked at the candidate instant.
function budapestMidnightUtc(y, m, d) {
  const naive = Date.UTC(y, m - 1, d);
  let t = naive - budapestOffsetMinutes(new Date(naive + 12 * 3600000)) * 60000;
  t = naive - budapestOffsetMinutes(new Date(t)) * 60000;
  return new Date(t).toISOString();
}

async function dailyForDate({ y, m, d }, env) {
  const next = new Date(Date.UTC(y, m - 1, d + 1));
  const start = budapestMidnightUtc(y, m, d);
  const end = budapestMidnightUtc(next.getUTCFullYear(), next.getUTCMonth() + 1, next.getUTCDate());
  // Deterministic when a date holds several daily rows: newest wins.
  return env.DB.prepare(
    `SELECT ${EDITION_COLUMNS} FROM digests
     WHERE kind = 'daily' AND created_at >= ? AND created_at < ?
     ORDER BY created_at DESC, id DESC LIMIT 1`,
  )
    .bind(start, end)
    .first();
}

// ── kind-generic reads ──────────────────────────────────────────────────
// `kind` is always a bound parameter, never part of the SQL text.

// The newest digest of a kind as an edition object, or null when none exists.
export async function latestDigest(env, kind) {
  const row = await env.DB.prepare(
    `SELECT ${EDITION_COLUMNS} FROM digests WHERE kind = ?
         ORDER BY created_at DESC, id DESC LIMIT 1`,
  )
    .bind(kind)
    .first();
  return row ? buildEdition(row, kind) : null;
}

// The newest `limit` digests of a kind (full objects), newest first. With
// `sinceId`, only rows whose id is greater: ids follow ingest order and are
// never reused, while created_at of a daily/weekly row can be backfilled.
export async function listDigests(env, kind, limit, sinceId = null) {
  const since = sinceId === null ? "" : " AND id > ?";
  const { results } = await env.DB.prepare(
    `SELECT ${EDITION_COLUMNS} FROM digests WHERE kind = ?${since}
       ORDER BY created_at DESC, id DESC LIMIT ?`,
  )
    .bind(...(sinceId === null ? [kind, limit] : [kind, sinceId, limit]))
    .all();
  return Promise.all((results ?? []).map((row) => buildEdition(row, kind)));
}

// Digests of a kind created after the digest `afterId` (compared in SQL, so
// both created_at values keep the stored text format), newest first.
export async function listDigestsCreatedAfter(env, kind, afterId, limit) {
  const { results } = await env.DB.prepare(
    `SELECT ${EDITION_COLUMNS} FROM digests
       WHERE kind = ? AND created_at > (SELECT created_at FROM digests WHERE id = ?)
       ORDER BY created_at DESC, id DESC LIMIT ?`,
  )
    .bind(kind, afterId, limit)
    .all();
  return Promise.all((results ?? []).map((row) => buildEdition(row, kind)));
}

// One digest by digests.id, or null. An id of another kind is not a match.
export async function digestById(env, kind, id) {
  const row = await env.DB.prepare(
    `SELECT ${EDITION_COLUMNS} FROM digests WHERE kind = ? AND id = ?`,
  )
    .bind(kind, id)
    .first();
  return row ? buildEdition(row, kind) : null;
}

// The highest digests.id of any kind, or null on an empty table.
export async function maxDigestId(env) {
  const row = await env.DB.prepare("SELECT MAX(id) AS id FROM digests").first();
  return row?.id ?? null;
}

// The daily edition for a Budapest calendar date: { edition } or
// { error: "invalid_date" | "not_published_yet" | "not_found" }. Validates the
// shape itself because the MCP `get_daily_by_date` input is free-form.
export async function dailyEditionForDate(env, dateStr) {
  const parts = DATE_SHAPE.test(dateStr) ? parseDateParam(dateStr) : null;
  if (!parts) return { error: "invalid_date" };
  const date = ymdString(parts);
  const today = todayYmd();
  // A future date can have no row; skip the query. Same answer as today
  // before the 20:00 run, so a poller treats both as "check back later".
  const row = date > today ? null : await dailyForDate(parts, env);
  if (!row) return { error: date >= today ? "not_published_yet" : "not_found" };
  return { edition: await buildEdition(row) };
}

// ── search ──────────────────────────────────────────────────────────────

// Full-text hits over the site's FTS5 index, ranked like the site's search
// (title column weighted 10x). `match` is a buildFtsMatch string. Only the
// English body is snippeted; the MATCH may still hit the Hungarian columns.
// Never selects body_html or provenance. Throws on any D1 failure.
export async function searchDigestRows(env, { match, sinceIso, kind, limit }) {
  const byKind = kind ? " AND d.kind = ?" : "";
  const { results } = await env.DB.prepare(
    `SELECT d.id, d.created_at, d.kind, d.tldr,
            snippet(digests_fts, 1, CHAR(1), CHAR(2), '…', 12) AS snip
       FROM digests_fts
       JOIN digests d ON d.id = digests_fts.rowid
      WHERE digests_fts MATCH ? AND d.created_at >= ?${byKind}
      ORDER BY bm25(digests_fts, 10.0, 1.0, 10.0, 1.0), d.id DESC
      LIMIT ?`,
  )
    .bind(...(kind ? [match, sinceIso, kind, limit] : [match, sinceIso, limit]))
    .all();
  return results ?? [];
}

// A search hit as a summary: identity, tldr and a plain-text snippet (the
// CHAR(1)/CHAR(2) highlight markers the site turns into <mark> are dropped).
export function searchSummary(row) {
  const { created, date, edition_id, title } = digestHead(row, row.kind);
  return {
    edition_id,
    digest_id: row.id,
    edition_type: row.kind,
    date,
    published_at: budapestIso(created),
    title,
    tldr: row.tldr,
    snippet: (row.snip ?? "").replace(/[\u0001\u0002]/g, ""),
  };
}

// ── health ──────────────────────────────────────────────────────────────

async function newestMeta(env, kind) {
  return env.DB.prepare(
    `SELECT id, created_at FROM digests WHERE kind = ?
       ORDER BY created_at DESC, id DESC LIMIT 1`,
  )
    .bind(kind)
    .first();
}

// The health document, behind the MCP `health` tool and reused whole by
// `get_briefing`. The first keys are the original daily-only document; the
// window and weekly freshness keys are appended after them.
export async function healthPayload(env) {
  const [daily, windowRow, weekly] = await Promise.all(
    ["daily", "window", "weekly"].map((kind) => newestMeta(env, kind)),
  );
  const now = new Date();
  const today = todayYmd();
  let latest = null;
  if (daily) {
    const created = new Date(daily.created_at);
    const date = ymdString(budapestDateParts(created));
    latest = {
      edition_id: `daily-${date}`,
      digest_id: daily.id,
      date,
      published_at: budapestIso(created),
    };
  }
  let latestWindow = null;
  let overdue = true;
  if (windowRow) {
    const created = new Date(windowRow.created_at);
    const ageMinutes = Math.max(0, Math.floor((now.getTime() - created.getTime()) / 60000));
    latestWindow = {
      edition_id: `window-${windowRow.id}`,
      digest_id: windowRow.id,
      published_at: budapestIso(created),
      published_at_utc: created.toISOString().slice(0, 19) + "Z",
      age_minutes: ageMinutes,
    };
    overdue = ageMinutes > WINDOW_OVERDUE_MINUTES;
  }
  let latestWeekly = null;
  if (weekly) {
    const created = new Date(weekly.created_at);
    latestWeekly = {
      edition_id: `weekly-${weekly.id}`,
      digest_id: weekly.id,
      date: ymdString(budapestDateParts(created)),
      published_at: budapestIso(created),
    };
  }
  return {
    schema_version: SCHEMA_VERSION,
    status: "ok",
    timezone: TIMEZONE,
    today,
    today_published: latest?.date === today,
    latest_daily: latest,
    latest_window: latestWindow,
    window_overdue: overdue,
    latest_weekly: latestWeekly,
  };
}
