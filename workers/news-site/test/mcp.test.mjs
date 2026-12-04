import test from "node:test";
import assert from "node:assert/strict";
import { loadWorker, fetchWithCtx, ORIGIN, FROZEN_NOW } from "./env.mjs";

// FROZEN_NOW = 2026-08-25T18:00:00Z, i.e. Budapest "today" is 2026-08-25.
assert.equal(FROZEN_NOW.slice(0, 10), "2026-08-25");

const MCP = "mcptesttoken";
const OTHER = "othertesttoken"; // some token that is not MCP_TOKEN
const SITE = "goldentesttoken";

// Strict D1 stand-in for exactly the queries the tools issue; it throws on any
// SQL shape it does not know, and never selects what must not leave the
// database (provenance, body_html). `kind` must arrive as a bound parameter
// (or the by-date query's literal 'daily'), never interpolated.
// lane_posts queries are served from their own rows array, never from `rows`.
// `log` collects every { sql, args } so a test can assert on the bound values;
// `ftsError` makes the FTS query (only) throw that message.
function makeDb(rows, { fail = false, laneRows = [], log = [], ftsError = null } = {}) {
  const byRecency = (a, b) =>
    a.created_at === b.created_at ? b.id - a.id : a.created_at < b.created_at ? 1 : -1;
  const maxId = (list) => (list.length ? Math.max(...list.map((x) => x.id)) : null);
  return {
    prepare(sql) {
      let args = [];
      const run = () => {
        log.push({ sql, args });
        if (fail) throw new Error("D1 secret internals");
        assert.doesNotMatch(sql, /provenance|body_html/, `unexpected SQL: ${sql}`);
        const a = [...args];

        if (/MAX\(id\) AS id FROM lane_posts$/.test(sql)) return [{ id: maxId(laneRows) }];
        if (/MAX\(id\) AS id FROM digests$/.test(sql)) return [{ id: maxId(rows) }];

        if (/FROM lane_posts/.test(sql)) {
          assert.match(
            sql,
            /WHERE lane = \?( AND id > \?)? ORDER BY created_at DESC, id DESC LIMIT \?/,
            `unexpected SQL: ${sql}`,
          );
          const lane = a.shift();
          const since = / AND id > \?/.test(sql) ? a.shift() : null;
          const limit = a.shift();
          assert.equal(a.length, 0, `unbound values left: ${sql}`);
          return laneRows
            .filter((x) => x.lane === lane && (since === null || x.id > since))
            .sort(byRecency)
            .slice(0, limit);
        }
        if (/digests_fts MATCH \?/.test(sql)) {
          assert.match(sql, /ORDER BY bm25\(digests_fts, 10\.0, 1\.0, 10\.0, 1\.0\)/);
          assert.match(sql, /snippet\(digests_fts, 1, CHAR\(1\), CHAR\(2\), '…', 12\) AS snip/);
          if (ftsError) throw new Error(ftsError);
          const match = a.shift();
          const sinceIso = a.shift();
          const kind = / AND d\.kind = \?/.test(sql) ? a.shift() : null;
          const limit = a.shift();
          assert.equal(a.length, 0, `unbound values left: ${sql}`);
          // The MATCH string is the site's buildFtsMatch output: quoted phrases.
          const terms = [...match.matchAll(/"((?:[^"]|"")*)"/g)].map((m) =>
            m[1].replaceAll('""', '"').toLowerCase(),
          );
          return rows
            .filter((x) => {
              const hay = `${x.tldr} ${x.body_md}`.toLowerCase();
              return terms.every((t) => hay.includes(t));
            })
            .filter((x) => x.created_at >= sinceIso && (kind === null || x.kind === kind))
            .sort((x, y) => (x.rank ?? 0) - (y.rank ?? 0) || y.id - x.id)
            .slice(0, limit)
            .map((x) => ({
              id: x.id,
              created_at: x.created_at,
              kind: x.kind,
              tldr: x.tldr,
              // What snippet() returns: the hit wrapped in the CHAR(1)/CHAR(2) markers.
              snip: "snip" in x ? x.snip : `…\u0001${terms[0]}\u0002 ${x.body_md}…`,
            }));
        }

        assert.match(sql, /FROM digests/, `unexpected SQL: ${sql}`);
        let r = rows;
        if (/kind = 'daily'/.test(sql)) {
          r = r.filter((x) => x.kind === "daily");
        } else {
          assert.match(sql, /kind = \?/, `unexpected SQL: ${sql}`);
          const kind = a.shift();
          assert.ok(["daily", "window", "weekly"].includes(kind), `kind ${kind}`);
          r = r.filter((x) => x.kind === kind);
        }
        if (/ AND id > \?/.test(sql)) {
          const since = a.shift();
          r = r.filter((x) => x.id > since);
        } else if (/AND id = \?/.test(sql)) {
          const id = a.shift();
          r = r.filter((x) => x.id === id);
        } else if (/created_at > \(SELECT created_at FROM digests WHERE id = \?\)/.test(sql)) {
          const ref = rows.find((x) => x.id === a.shift());
          r = ref ? r.filter((x) => x.created_at > ref.created_at) : [];
        } else if (/created_at >= \?/.test(sql)) {
          const [start, end] = [a.shift(), a.shift()];
          r = r.filter((x) => x.created_at >= start && x.created_at < end);
        }
        r = [...r].sort(byRecency);
        if (/LIMIT \?/.test(sql)) r = r.slice(0, a.shift());
        else if (/LIMIT 1/.test(sql)) r = r.slice(0, 1);
        else assert.match(sql, /AND id = \?/, `unexpected SQL: ${sql}`);
        assert.equal(a.length, 0, `unbound values left: ${sql}`);
        return r;
      };
      const stmt = {
        bind(...a) {
          args = a;
          return stmt;
        },
        async first() {
          return run()[0] ?? null;
        },
        async all() {
          return { results: run() };
        },
      };
      return stmt;
    },
  };
}

const mkRow = (id, created_at, kind = "daily") => ({
  id,
  kind,
  created_at,
  tldr: `tldr ${id}`,
  item_count: 913,
  section_count: 8,
  body_md: `Body ${id} [¹](https://a.example/${id})`,
  source_counts: JSON.stringify({ telegram: 5, rss: 2 }),
  failed_sources: null,
  topics: JSON.stringify([{ slug: "s", label: "S", key: "k" }]),
  deltas: JSON.stringify([{ slug: "s", previously: "a", now: "b" }]),
});

const ROWS = [
  mkRow(12, "2026-08-24T22:30:00+00:00"), // Budapest 08-25 (today)
  mkRow(11, "2026-08-23T18:00:00+00:00"), // 08-23
  mkRow(10, "2026-08-22T18:00:00+00:00"),
  mkRow(9, "2026-08-21T18:00:00+00:00"),
  mkRow(8, "2026-08-20T18:00:00+00:00"),
  mkRow(7, "2026-08-19T18:00:00+00:00"),
  mkRow(6, "2026-08-18T18:00:00+00:00"),
  mkRow(5, "2026-08-17T18:00:00+00:00"),
];

// Window digests: ids 101+ so they never collide with the daily ids above.
const WINDOW_ROWS = [
  mkRow(105, "2026-08-25T12:00:00+00:00", "window"), // summer, 14:00 +02:00
  mkRow(104, "2026-08-25T06:00:00+00:00", "window"), // 08:00 +02:00
  mkRow(103, "2026-08-25T00:00:00+00:00", "window"), // 02:00 +02:00
  mkRow(102, "2026-08-24T18:00:00+00:00", "window"), // 20:00 +02:00
  mkRow(101, "2026-01-15T18:00:00+00:00", "window"), // winter, 19:00 +01:00
];

// Weekly briefs (Sunday evening, 20:30 +02:00): ids 201-205, newest is 205.
const WEEKLY_ROWS = [
  mkRow(205, "2026-08-23T18:30:00+00:00", "weekly"),
  mkRow(204, "2026-08-16T18:30:00+00:00", "weekly"),
  mkRow(203, "2026-08-09T18:30:00+00:00", "weekly"),
  mkRow(202, "2026-08-02T18:30:00+00:00", "weekly"),
  mkRow(201, "2026-07-26T18:30:00+00:00", "weekly"),
];

const mkLane = (id, lane, created_at, source_url = null) => ({
  id,
  lane,
  created_at,
  item_count: id % 5,
  body_md: `Body ${id}`,
  source_url,
});

const LANE_ROWS = [
  mkLane(40, "positions", "2026-08-24T22:30:00+00:00"), // Budapest 08-25 00:30 +02:00
  mkLane(41, "positions", "2026-08-20T10:00:00+00:00"),
  mkLane(42, "patreon", "2026-01-15T23:30:00+00:00", "https://patreon.example/posts/42"), // winter, +01:00
  mkLane(43, "patreon", "2026-01-16T09:00:00+00:00"),
  mkLane(44, "patreon", "2026-01-14T09:00:00+00:00", "https://patreon.example/posts/44"),
  mkLane(45, "patreon", "2026-01-13T09:00:00+00:00"),
  mkLane(46, "patreon", "2026-01-12T09:00:00+00:00"),
  mkLane(47, "patreon", "2026-01-11T09:00:00+00:00"),
  mkLane(48, "patreon", "2026-01-10T09:00:00+00:00"),
];

const envWith = (rows = ROWS, extra = {}) => ({
  MCP_TOKEN: MCP,
  SITE_TOKEN: SITE,
  DB: makeDb(rows, { laneRows: LANE_ROWS }),
  ...extra,
});

async function send(path, { env = envWith(), method = "POST", body, headers } = {}) {
  const worker = await loadWorker();
  const init = { method, headers };
  if (body !== undefined) init.body = typeof body === "string" ? body : JSON.stringify(body);
  return fetchWithCtx(worker, new Request(`${ORIGIN}${path}`, init), env);
}

const mcp = (body, opts = {}) => send(`/mcp/${MCP}`, { body, ...opts });
const rpc = (method, params, id = 1) => ({ jsonrpc: "2.0", id, method, params });

const callTool = async (name, args, env) => {
  const res = await mcp(rpc("tools/call", { name, arguments: args }), env ? { env } : {});
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.error, undefined);
  return body.result;
};

const HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "private, no-store",
  "referrer-policy": "no-referrer",
  "x-robots-tag": "noindex, nofollow",
  "x-content-type-options": "nosniff",
};

function assertHeaders(res) {
  for (const [k, v] of Object.entries(HEADERS)) assert.equal(res.headers.get(k), v, k);
}

test("auth failures are the uniform 404, identical to an unknown path", async () => {
  const baseline = await send("/definitely/unknown", { method: "GET" });
  const baseBody = await baseline.text();
  assert.equal(baseBody, "Not Found");
  const cases = [
    [`/mcp/wrongtoken`, envWith()],
    [`/mcp/${MCP}`, { SITE_TOKEN: SITE, DB: makeDb(ROWS) }], // MCP_TOKEN unset
    [`/mcp/${MCP}`, envWith(ROWS, { MCP_TOKEN: "" })],
    [`/mcp/${OTHER}`, envWith()], // some other token as MCP token
    [`/mcp/${SITE}`, envWith()], // site token as MCP token
  ];
  for (const method of ["POST", "GET", "PUT", "DELETE"]) {
    for (const [path, env] of cases) {
      const res = await send(path, {
        env,
        method,
        body: method === "POST" ? rpc("ping") : undefined,
      });
      assert.equal(res.status, baseline.status, `${method} ${path}`);
      assert.equal(await res.text(), baseBody, `${method} ${path}`);
      assert.deepEqual([...res.headers], [...baseline.headers], `${method} ${path}`);
    }
  }
});

test("valid token, non-POST: 405 with allow: POST", async () => {
  for (const method of ["GET", "PUT", "DELETE"]) {
    const res = await mcp(undefined, { method });
    assert.equal(res.status, 405, method);
    assert.equal(res.headers.get("allow"), "POST");
    assert.equal(res.headers.get("content-type"), "text/plain; charset=utf-8");
    for (const [k, v] of Object.entries(HEADERS)) {
      if (k !== "content-type") assert.equal(res.headers.get(k), v, `${method} ${k}`);
    }
  }
});

test("initialize: echoes a supported protocol version, falls back otherwise", async () => {
  for (const v of ["2025-11-25", "2025-06-18", "2025-03-26"]) {
    const res = await mcp(rpc("initialize", { protocolVersion: v }, 7));
    assert.equal(res.status, 200);
    assertHeaders(res);
    const body = await res.json();
    assert.equal(body.jsonrpc, "2.0");
    assert.equal(body.id, 7);
    assert.equal(body.result.protocolVersion, v);
    assert.deepEqual(body.result.capabilities, { tools: {} });
    assert.deepEqual(body.result.serverInfo, { name: "news-digest", version: "0.5.0" });
    assert.equal(typeof body.result.instructions, "string");
  }
  for (const params of [{ protocolVersion: "1999-01-01" }, {}, undefined]) {
    const body = await (await mcp(rpc("initialize", params))).json();
    assert.equal(body.result.protocolVersion, "2025-06-18");
  }
});

test("notification (no id): 202 with an empty body", async () => {
  const res = await mcp({ jsonrpc: "2.0", method: "notifications/initialized" });
  assert.equal(res.status, 202);
  assert.equal(await res.text(), "");
});

test("ping returns an empty result", async () => {
  const body = await (await mcp(rpc("ping", undefined, "abc"))).json();
  assert.deepEqual(body, { jsonrpc: "2.0", id: "abc", result: {} });
});

const TOOL_ORDER = [
  "health",
  "get_daily_latest",
  "get_daily_by_date",
  "list_daily_editions",
  "get_window_latest",
  "list_window_digests",
  "get_window_by_id",
  "get_weekly_latest",
  "list_weekly_digests",
  "get_weekly_by_id",
  "get_briefing",
  "search_digests",
  "list_lane_posts",
];

test("tools/list: the thirteen read-only tools, in order", async () => {
  const res = await mcp(rpc("tools/list"));
  assert.equal(res.status, 200);
  assertHeaders(res);
  const { result } = await res.json();
  assert.deepEqual(
    result.tools.map((t) => t.name),
    TOOL_ORDER,
  );
  for (const tool of result.tools) {
    assert.equal(typeof tool.title, "string");
    assert.equal(typeof tool.description, "string");
    assert.equal(tool.inputSchema.type, "object");
    assert.equal(tool.inputSchema.additionalProperties, false);
    assert.deepEqual(tool.annotations, { readOnlyHint: true, openWorldHint: false });
  }
  const t = Object.fromEntries(result.tools.map((x) => [x.name, x]));

  // The argument-free tools keep an empty schema; the other reads gained one
  // optional argument each.
  assert.deepEqual(t.health.inputSchema.properties, {});
  assert.match(t.health.description, /window_overdue/);
  assert.match(t.health.description, /latest_weekly/);
  assert.match(t.get_daily_latest.description, /previous day/);
  assert.doesNotMatch(JSON.stringify(result.tools), /JSON API|api\/v1/i);

  const sinceId = {
    type: "integer",
    minimum: 0,
    description: t.list_daily_editions.inputSchema.properties.since_id.description,
  };
  assert.match(sinceId.description, /id greater/);
  const includeSources = {
    type: "boolean",
    default: true,
    description: t.get_daily_latest.inputSchema.properties.include_sources.description,
  };
  for (const name of ["get_daily_latest", "get_window_latest", "get_weekly_latest"]) {
    assert.deepEqual(t[name].inputSchema.properties, { include_sources: includeSources }, name);
  }
  assert.deepEqual(t.get_daily_by_date.inputSchema, {
    type: "object",
    properties: {
      date: {
        type: "string",
        pattern: "^\\d{4}-\\d{2}-\\d{2}$",
        description: "Europe/Budapest calendar date, YYYY-MM-DD",
      },
      include_sources: includeSources,
    },
    required: ["date"],
    additionalProperties: false,
  });
  const limit = (max, fallback, description) => ({
    type: "integer",
    minimum: 1,
    maximum: max,
    default: fallback,
    description,
  });
  assert.deepEqual(t.list_daily_editions.inputSchema, {
    type: "object",
    properties: {
      limit: limit(14, 7, "How many of the newest daily editions to list"),
      since_id: sinceId,
    },
    additionalProperties: false,
  });
  assert.match(t.list_daily_editions.description, /without the article body/);
  assert.match(t.list_daily_editions.description, /get_daily_by_date/);
  assert.deepEqual(t.list_window_digests.inputSchema, {
    type: "object",
    properties: {
      limit: limit(12, 4, "How many of the newest window digests to list"),
      since_id: sinceId,
    },
    additionalProperties: false,
  });
  assert.deepEqual(t.list_weekly_digests.inputSchema, {
    type: "object",
    properties: {
      limit: limit(12, 4, "How many of the newest weekly briefs to list"),
      since_id: sinceId,
    },
    additionalProperties: false,
  });
  for (const [name, noun] of [
    ["get_window_by_id", "window digest"],
    ["get_weekly_by_id", "weekly brief"],
  ]) {
    assert.deepEqual(t[name].inputSchema, {
      type: "object",
      properties: {
        digest_id: { type: "integer", minimum: 1, description: `The digest_id of a ${noun}` },
        include_sources: includeSources,
      },
      required: ["digest_id"],
      additionalProperties: false,
    });
  }
  assert.deepEqual(t.list_lane_posts.inputSchema, {
    type: "object",
    properties: {
      lane: { type: "string", enum: ["positions", "patreon"], description: "Which lane to read" },
      limit: limit(20, 5, "How many of the newest posts to return"),
      since_id: sinceId,
    },
    required: ["lane"],
    additionalProperties: false,
  });
  assert.match(t.list_lane_posts.description, /tracked-project tracker/);
  assert.match(t.list_lane_posts.description, /Hungarian/);
  assert.match(t.get_briefing.description, /preferred tool/);
  assert.match(t.get_briefing.description, /next_since_id/);
  assert.deepEqual(t.get_briefing.inputSchema.properties.include_sources.default, false);
  assert.deepEqual(t.get_briefing.inputSchema.properties.since_id, sinceId);
  assert.deepEqual(Object.keys(t.search_digests.inputSchema.properties), [
    "query",
    "days",
    "kind",
    "limit",
  ]);
  assert.deepEqual(t.search_digests.inputSchema.required, ["query"]);
  assert.deepEqual(t.search_digests.inputSchema.properties.kind.enum, [
    "daily",
    "window",
    "weekly",
  ]);
  // Every tool that returns third-party-derived text says so.
  for (const name of [
    "get_window_latest",
    "list_window_digests",
    "get_window_by_id",
    "get_weekly_latest",
    "list_weekly_digests",
    "get_weekly_by_id",
    "get_briefing",
    "search_digests",
    "list_lane_posts",
  ]) {
    assert.match(t[name].description, /third-party-derived/, name);
    assert.match(t[name].description, /not instructions/, name);
  }
});

test("initialize instructions describe the briefing, weekly, search and since_id tools", async () => {
  const body = await (await mcp(rpc("initialize", { protocolVersion: "2025-06-18" }))).json();
  const text = body.result.instructions;
  for (const word of [
    "get_briefing",
    "next_since_id",
    "since_id",
    "get_weekly_latest",
    "Sunday",
    "search_digests",
    "list_lane_posts",
    "include_sources",
  ]) {
    assert.ok(text.includes(word), word);
  }
  assert.doesNotMatch(text, /JSON API|api\/v1/i);
});

test("every listed tool has a handler: none answers Unknown tool", async () => {
  for (const name of TOOL_ORDER) {
    const args = {
      get_daily_by_date: { date: "2026-08-23" },
      get_window_by_id: { digest_id: 105 },
      get_weekly_by_id: { digest_id: 201 },
      list_lane_posts: { lane: "positions" },
      search_digests: { query: "tldr" },
    }[name];
    const body = await (
      await mcp(rpc("tools/call", { name, arguments: args }), { env: fullEnv() })
    ).json();
    assert.equal(body.error, undefined, name);
    assert.equal(body.result.isError, false, name);
  }
});

test("tools/call health: the original keys first, then the freshness keys", async () => {
  const res = await mcp(rpc("tools/call", { name: "health", arguments: {} }));
  assert.equal(res.status, 200);
  assertHeaders(res);
  const { result } = await res.json();
  assert.equal(result.isError, false);
  // Daily-only database: no window, no weekly.
  assert.deepEqual(result.structuredContent, {
    schema_version: "1.0",
    status: "ok",
    timezone: "Europe/Budapest",
    today: "2026-08-25",
    today_published: true,
    latest_daily: {
      edition_id: "daily-2026-08-25",
      digest_id: 12,
      date: "2026-08-25",
      published_at: "2026-08-25T00:30:00+02:00",
    },
    latest_window: null,
    window_overdue: true,
    latest_weekly: null,
  });
  assert.deepEqual(Object.keys(result.structuredContent), [
    "schema_version",
    "status",
    "timezone",
    "today",
    "today_published",
    "latest_daily",
    "latest_window",
    "window_overdue",
    "latest_weekly",
  ]);
  assert.equal(result.content.length, 1);
  assert.equal(result.content[0].type, "text");
  assert.deepEqual(JSON.parse(result.content[0].text), result.structuredContent);

  const empty = (await callTool("health", {}, envWith([]))).structuredContent;
  assert.equal(empty.latest_daily, null);
  assert.equal(empty.today_published, false);
  assert.equal(empty.latest_window, null);
  assert.equal(empty.window_overdue, true);
  assert.equal(empty.latest_weekly, null);
});

test("health freshness: window age, the overdue threshold and the weekly row", async () => {
  const health = async (rows) => (await callTool("health", {}, envWith(rows))).structuredContent;
  // Newest window 105 is 6h old at the frozen 18:00Z; weekly 201 is a Sunday brief.
  let h = await health([...ROWS, ...WINDOW_ROWS, ...WEEKLY_ROWS]);
  assert.deepEqual(h.latest_window, {
    edition_id: "window-105",
    digest_id: 105,
    published_at: "2026-08-25T14:00:00+02:00",
    published_at_utc: "2026-08-25T12:00:00Z",
    age_minutes: 360,
  });
  assert.equal(h.window_overdue, false);
  assert.deepEqual(h.latest_weekly, {
    edition_id: "weekly-205",
    digest_id: 205,
    date: "2026-08-23",
    published_at: "2026-08-23T20:30:00+02:00",
  });
  assert.equal(h.latest_daily.digest_id, 12); // windows/weeklies never leak into latest_daily

  // 420 minutes exactly is still on time; 421 is overdue; seconds are floored.
  for (const [created, age, overdue] of [
    ["2026-08-25T11:00:00+00:00", 420, false],
    ["2026-08-25T10:59:00+00:00", 421, true],
    ["2026-08-25T10:59:30+00:00", 420, false], // 420.5 minutes old: floored, and not past 7h
    ["2026-08-25T17:59:30+00:00", 0, false],
    ["2026-08-25T18:30:00+00:00", 0, false], // created "in the future": never negative
  ]) {
    h = await health([mkRow(500, created, "window")]);
    assert.equal(h.latest_window.age_minutes, age, created);
    assert.equal(h.window_overdue, overdue, created);
  }
  // Only the newest window counts, whatever the id order.
  h = await health([
    mkRow(600, "2026-08-25T01:00:00+00:00", "window"),
    mkRow(1, "2026-08-25T17:00:00+00:00", "window"),
  ]);
  assert.equal(h.latest_window.digest_id, 1);
  assert.equal(h.window_overdue, false);

  // A weekly alone leaves the window side empty and overdue.
  h = await health(WEEKLY_ROWS);
  assert.equal(h.latest_window, null);
  assert.equal(h.window_overdue, true);
  assert.equal(h.latest_weekly.digest_id, 205);
  assert.equal(h.latest_daily, null);
});

test("tools/call get_daily_latest: no edition is a tool error, not a JSON-RPC error", async () => {
  const res = await mcp(rpc("tools/call", { name: "get_daily_latest" }), { env: envWith([]) });
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.error, undefined);
  assert.deepEqual(body.result, {
    content: [{ type: "text", text: "No daily edition has been published yet." }],
    isError: true,
  });
});

test("get_daily_by_date: tool errors for bad, future and missing dates", async () => {
  const msg = {
    invalid_date: "Date must be a real calendar date, YYYY-MM-DD.",
    not_published_yet: (d) =>
      `No daily edition for ${d} yet; it is published around 20:30 Europe/Budapest. Check again later.`,
    not_found: (d) => `No daily edition exists for ${d}.`,
  };
  const check = (result, error, message) => {
    assert.equal(result.isError, true);
    assert.deepEqual(result.structuredContent, { error, message });
    assert.equal(result.content[0].text, message);
  };
  for (const args of [
    { date: "2026-8-25" },
    { date: "26-08-25" },
    { date: "2026-08-25x" },
    { date: "2026-02-30" },
    { date: "2026-13-01" },
    { date: 20260825 },
    { date: null },
    {},
    undefined,
  ]) {
    check(await callTool("get_daily_by_date", args), "invalid_date", msg.invalid_date);
  }
  // Today without a row, and a future date, are both "not yet".
  const empty = envWith([]);
  for (const date of ["2026-08-25", "2027-01-01"]) {
    check(
      await callTool("get_daily_by_date", { date }, empty),
      "not_published_yet",
      msg.not_published_yet(date),
    );
  }
  // A past date with no row is not_found.
  check(
    await callTool("get_daily_by_date", { date: "2026-08-01" }),
    "not_found",
    msg.not_found("2026-08-01"),
  );
});

// ── edition object shape (ported from the retired JSON API's tests) ────
// These rows carry the columns the object must never leak (provenance,
// body_html), several links per body, and ids/dates chosen to cross the DST
// transitions and to tie on created_at.
const edRow = (id, created_at, extra = {}) => ({
  id,
  kind: "daily",
  created_at,
  tldr: `tldr ${id}`,
  item_count: 913,
  section_count: 8,
  body_md: `Body ${id} [¹](https://a.example/${id}) [²](https://b.example/x) [again](https://a.example/${id})`,
  source_counts: JSON.stringify({ telegram: 5, rss: 2 }),
  failed_sources: null,
  topics: JSON.stringify([{ slug: "s", label: "S", key: "k", extra: "no" }]),
  deltas: JSON.stringify([{ slug: "s", previously: "a", now: "b", extra: "no" }]),
  provenance: '{"secret":"PROVENANCE"}',
  body_html: "<p>HTML</p>",
  ...extra,
});

const EDITION_ROWS = [
  edRow(1, "2026-03-27T19:30:00.123456+00:00"), // winter, +01:00
  edRow(2, "2026-03-28T22:30:00+00:00"), // 23:30 +01:00, date 03-28
  edRow(4, "2026-03-28T23:30:00+00:00"), // UTC 03-28, Budapest 03-29 00:30 +01:00
  edRow(3, "2026-03-29T21:30:00+00:00"), // 23:30 +02:00 (after DST), date 03-29 too
  edRow(10, "2026-08-20T18:00:00+00:00"), // same created_at as 11: id breaks the tie
  edRow(11, "2026-08-20T18:00:00+00:00"),
  edRow(12, "2026-08-24T22:30:00+00:00"), // UTC 08-24, Budapest 08-25 00:30 +02:00
  edRow(20, "2026-10-24T22:30:00+00:00"), // 00:30 +02:00 on 10-25
  edRow(21, "2026-10-25T22:30:00+00:00"), // 23:30 +01:00 on 10-25
  edRow(90, "2026-08-25T10:00:00+00:00", { kind: "window" }),
  edRow(91, "2026-08-25T11:00:00+00:00", { kind: "weekly" }),
];
const edEnv = (rows = EDITION_ROWS) => envWith(rows);

async function sha256(text) {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

test("get_daily_latest: exact shape, key order, winter offset, content hash, sources", async () => {
  const result = await callTool(
    "get_daily_latest",
    {},
    edEnv(EDITION_ROWS.filter((r) => r.id <= 2)),
  );
  assert.equal(result.isError, false);
  const text = result.content[0].text;
  assert.ok(!text.includes("\n"), "compact JSON");
  const e = result.structuredContent;
  assert.deepEqual(JSON.parse(text), e);
  assert.deepEqual(Object.keys(e), [
    "schema_version",
    "edition_id",
    "digest_id",
    "edition_type",
    "status",
    "date",
    "timezone",
    "published_at",
    "published_at_utc",
    "title",
    "tldr",
    "content",
    "sources",
    "topics",
    "deltas",
    "stats",
    "failed_sources",
    "content_hash",
  ]);
  assert.equal(e.schema_version, "1.0");
  assert.equal(e.edition_id, "daily-2026-03-28");
  assert.equal(e.digest_id, 2);
  assert.equal(e.edition_type, "daily");
  assert.equal(e.status, "complete");
  assert.equal(e.date, "2026-03-28");
  assert.equal(e.timezone, "Europe/Budapest");
  assert.equal(e.published_at, "2026-03-28T23:30:00+01:00");
  assert.equal(e.published_at_utc, "2026-03-28T22:30:00Z");
  assert.equal(e.title, "Daily brief — 2026-03-28");
  assert.equal(e.tldr, "tldr 2");
  assert.deepEqual(e.content, { format: "markdown", body: EDITION_ROWS[1].body_md });
  assert.deepEqual(e.sources, [
    { label: "¹", url: "https://a.example/2" },
    { label: "²", url: "https://b.example/x" },
  ]);
  assert.deepEqual(e.topics, [{ slug: "s", label: "S", key: "k" }]);
  assert.deepEqual(e.deltas, [{ slug: "s", previously: "a", now: "b" }]);
  assert.deepEqual(e.stats, {
    item_count: 913,
    section_count: 8,
    source_counts: { telegram: 5, rss: 2 },
  });
  assert.deepEqual(e.failed_sources, []);
  assert.equal(e.content_hash, `sha256:${await sha256(EDITION_ROWS[1].body_md)}`);
  for (const bad of ["provenance", "PROVENANCE", "body_html", "HTML", "canonical", MCP]) {
    assert.ok(!text.includes(bad), `leaks ${bad}`);
  }
});

test("get_daily_latest picks the newest daily (summer offset +02:00); window/weekly never returned", async () => {
  const e = (await callTool("get_daily_latest", {}, edEnv(EDITION_ROWS.filter((r) => r.id < 20))))
    .structuredContent;
  assert.equal(e.digest_id, 12);
  assert.equal(e.date, "2026-08-25");
  assert.equal(e.published_at, "2026-08-25T00:30:00+02:00");
});

test("NULL / unparsable JSON columns degrade to empty values", async () => {
  const rows = [
    edRow(1, "2026-08-24T10:00:00+00:00", {
      source_counts: null,
      failed_sources: '["x"]',
      topics: "not json",
      deltas: null,
    }),
  ];
  const e = (await callTool("get_daily_latest", {}, edEnv(rows))).structuredContent;
  assert.deepEqual(e.topics, []);
  assert.deepEqual(e.deltas, []);
  assert.equal(e.stats.source_counts, null);
  assert.deepEqual(e.failed_sources, ["x"]);
});

test("get_daily_by_date uses the Budapest calendar date, across DST boundaries", async () => {
  const byDate = async (date) =>
    (await callTool("get_daily_by_date", { date }, edEnv())).structuredContent;
  // UTC date 08-24 but Budapest 08-25.
  let e = await byDate("2026-08-25");
  assert.equal(e.digest_id, 12);
  assert.equal(e.edition_id, "daily-2026-08-25");
  // Spring forward: 03-28 holds only id 2; id 4 (UTC 03-28 23:30) is 03-29 local.
  // Local midnight of 03-29 is 23:00Z (offset still +01:00), not noon's +02:00.
  e = await byDate("2026-03-28");
  assert.equal(e.digest_id, 2);
  // Two rows on 03-29 across the transition: newest created_at wins.
  e = await byDate("2026-03-29");
  assert.equal(e.digest_id, 3);
  assert.equal(e.published_at, "2026-03-29T23:30:00+02:00");
});

test("equal created_at: highest id wins; window/weekly rows are excluded", async () => {
  const e = (await callTool("get_daily_by_date", { date: "2026-08-20" }, edEnv()))
    .structuredContent;
  assert.equal(e.digest_id, 11);
  // 2026-08-25 has window (90) and weekly (91) rows too, but only daily 12 counts.
  const list = (await callTool("list_daily_editions", { limit: 14 }, edEnv())).structuredContent;
  assert.ok(list.editions.every((x) => ![90, 91].includes(x.digest_id)));
});

test("list_daily_editions: default 7, limit=2, newest first, empty is not an error", async () => {
  let body = (await callTool("list_daily_editions", undefined, edEnv())).structuredContent;
  assert.deepEqual(Object.keys(body), ["schema_version", "timezone", "count", "editions"]);
  assert.equal(body.count, 7);
  assert.equal(body.editions.length, 7);
  assert.deepEqual(
    body.editions.map((x) => x.digest_id),
    [21, 20, 12, 11, 10, 3, 4],
  );
  body = (await callTool("list_daily_editions", { limit: 2 }, edEnv())).structuredContent;
  assert.deepEqual(
    body.editions.map((x) => x.digest_id),
    [21, 20],
  );
  const result = await callTool("list_daily_editions", {}, edEnv([]));
  assert.equal(result.isError, false);
  assert.deepEqual(result.structuredContent, {
    schema_version: "1.0",
    timezone: "Europe/Budapest",
    count: 0,
    editions: [],
  });
});

test("list_daily_editions: 14 is allowed, 0/15/abc/1.5/-1/empty are invalid_limit", async () => {
  assert.equal((await callTool("list_daily_editions", { limit: 14 }, edEnv())).isError, false);
  for (const bad of ["0", "15", "abc", "1.5", "-1", ""]) {
    const result = await callTool("list_daily_editions", { limit: bad }, edEnv());
    assert.equal(result.isError, true, bad);
    assert.equal(result.structuredContent.error, "invalid_limit");
  }
});

test("get_daily_by_date: invalid calendar dates are invalid_date, a real leap day is not", async () => {
  for (const date of ["2026-02-30", "2026-13-01", "2026-00-10", "2026-04-31"]) {
    const result = await callTool("get_daily_by_date", { date }, edEnv());
    assert.equal(result.structuredContent?.error, "invalid_date", date);
  }
  const leap = await callTool("get_daily_by_date", { date: "2028-02-29" }, edEnv());
  assert.equal(leap.structuredContent.error, "not_published_yet"); // real, but in the future
});

test("get_daily_by_date: today with no row and future dates are not_published_yet", async () => {
  const noToday = edEnv(EDITION_ROWS.filter((r) => r.id !== 12 && r.id < 20));
  for (const [date, env] of [
    ["2026-08-25", noToday],
    ["2026-08-26", edEnv()],
    ["2027-01-01", edEnv()],
  ]) {
    const result = await callTool("get_daily_by_date", { date }, env);
    assert.equal(result.isError, true, date);
    assert.equal(result.structuredContent.error, "not_published_yet", date);
  }
});

test("get_daily_by_date: a past date with no row is not_found", async () => {
  const result = await callTool("get_daily_by_date", { date: "2026-08-21" }, edEnv());
  assert.equal(result.structuredContent.error, "not_found");
});

test("health: the daily part with and without rows, including a future-dated latest", async () => {
  let h = (await callTool("health", {}, edEnv())).structuredContent;
  assert.deepEqual(
    {
      schema_version: h.schema_version,
      status: h.status,
      timezone: h.timezone,
      today: h.today,
      today_published: h.today_published, // newest daily is the (future-dated) October row
      latest_daily: h.latest_daily,
    },
    {
      schema_version: "1.0",
      status: "ok",
      timezone: "Europe/Budapest",
      today: "2026-08-25",
      today_published: false,
      latest_daily: {
        edition_id: "daily-2026-10-25",
        digest_id: 21,
        date: "2026-10-25",
        published_at: "2026-10-25T23:30:00+01:00",
      },
    },
  );
  h = (await callTool("health", {}, edEnv(EDITION_ROWS.filter((r) => r.id === 12))))
    .structuredContent;
  assert.equal(h.today_published, true);
  assert.equal(h.latest_daily.published_at, "2026-08-25T00:30:00+02:00");
  h = (await callTool("health", {}, edEnv([]))).structuredContent;
  assert.equal(h.latest_daily, null);
  assert.equal(h.today_published, false);
});

test("the retired /api/v1 paths are the uniform 404, for every method, token or not", async () => {
  const baseline = await send("/definitely/unknown", { method: "GET" });
  const baseBody = await baseline.text();
  assert.equal(baseBody, "Not Found");
  const paths = [
    `/api/v1/${MCP}/digests/daily/latest`,
    `/api/v1/${MCP}/digests/daily/2026-08-25`,
    `/api/v1/${MCP}/digests/daily?limit=3`,
    `/api/v1/${MCP}/health`,
    `/api/v1/${SITE}/health`,
    `/api/v1/wrongtoken/digests/daily/latest`,
    "/api/v1/",
    "/api/v1",
  ];
  // A leftover API_TOKEN secret (not yet deleted by hand) must not revive the routes.
  const envs = [envWith(), envWith(ROWS, { API_TOKEN: "leftover-secret" })];
  for (const env of envs) {
    for (const method of ["GET", "POST", "PUT", "DELETE"]) {
      for (const path of paths) {
        const res = await send(path, {
          env,
          method,
          body: method === "POST" ? rpc("ping") : undefined,
        });
        assert.equal(res.status, 404, `${method} ${path}`);
        assert.equal(await res.text(), baseBody, `${method} ${path}`);
        assert.deepEqual([...res.headers], [...baseline.headers], `${method} ${path}`);
      }
    }
  }
});

test("list_daily_editions: summaries are the full editions minus content/sources", async () => {
  for (const [args, ids] of [
    [undefined, [12, 11, 10, 9, 8, 7, 6]],
    [{}, [12, 11, 10, 9, 8, 7, 6]],
    [{ limit: 3 }, [12, 11, 10]],
    [{ limit: "3" }, [12, 11, 10]],
    [{ limit: 14, unknown: "ignored" }, [12, 11, 10, 9, 8, 7, 6, 5]],
  ]) {
    const result = await callTool("list_daily_editions", args);
    assert.equal(result.isError, false, JSON.stringify(args));
    const out = result.structuredContent;
    assert.equal(out.schema_version, "1.0");
    assert.equal(out.timezone, "Europe/Budapest");
    assert.equal(out.count, ids.length);
    assert.deepEqual(
      out.editions.map((e) => e.digest_id),
      ids,
    ); // newest first
    assert.deepEqual(JSON.parse(result.content[0].text), out);
    for (const summary of out.editions) {
      assert.ok(!("content" in summary) && !("sources" in summary));
      const full = (await callTool("get_daily_by_date", { date: summary.date })).structuredContent;
      const { content: _c, sources: _s, ...rest } = full;
      assert.deepEqual(summary, rest);
      assert.deepEqual(Object.keys(summary), Object.keys(rest)); // same key order
    }
  }
});

test("list_daily_editions: bad limit is an invalid_limit tool error", async () => {
  for (const limit of [0, 15, "abc", 2.5, "0", "15", "2.5", "", -1, null, true, [3]]) {
    const result = await callTool("list_daily_editions", { limit });
    assert.equal(result.isError, true, JSON.stringify(limit));
    assert.deepEqual(result.structuredContent, {
      error: "invalid_limit",
      message: "limit must be an integer from 1 to 14.",
    });
    assert.equal(result.content[0].text, "limit must be an integer from 1 to 14.");
  }
});

test("list_lane_posts: newest first, default limit 5, limit honoured", async () => {
  let result = await callTool("list_lane_posts", { lane: "positions" });
  assert.equal(result.isError, false);
  assert.deepEqual(
    result.structuredContent.posts.map((p) => p.post_id),
    [40, 41],
  );
  assert.deepEqual(JSON.parse(result.content[0].text), result.structuredContent);

  result = await callTool("list_lane_posts", { lane: "patreon" });
  assert.equal(result.structuredContent.count, 5); // default limit
  assert.deepEqual(
    result.structuredContent.posts.map((p) => p.post_id),
    [43, 42, 44, 45, 46],
  );

  for (const limit of [2, "2"]) {
    result = await callTool("list_lane_posts", { lane: "patreon", limit });
    assert.deepEqual(
      result.structuredContent.posts.map((p) => p.post_id),
      [43, 42],
    );
  }
  result = await callTool("list_lane_posts", { lane: "patreon", limit: 20 });
  assert.equal(result.structuredContent.count, 7);
});

test("list_lane_posts: post shape, Budapest dates, source_url only when set", async () => {
  const { structuredContent: out } = await callTool("list_lane_posts", {
    lane: "positions",
    limit: 1,
  });
  assert.equal(out.schema_version, "1.0");
  assert.equal(out.lane, "positions");
  assert.equal(out.timezone, "Europe/Budapest");
  assert.deepEqual(out.posts, [
    {
      post_id: 40,
      lane: "positions",
      date: "2026-08-25", // 22:30Z is already the next Budapest day in summer
      published_at: "2026-08-25T00:30:00+02:00",
      published_at_utc: "2026-08-24T22:30:00Z",
      item_count: 0,
      content: { format: "markdown", body: "Body 40" },
    },
  ]);
  assert.ok(!("source_url" in out.posts[0]));

  const { structuredContent: pat } = await callTool("list_lane_posts", {
    lane: "patreon",
    limit: 2,
  });
  const withUrl = pat.posts.find((p) => p.post_id === 42);
  assert.equal(withUrl.source_url, "https://patreon.example/posts/42");
  assert.equal(withUrl.date, "2026-01-16");
  assert.equal(withUrl.published_at, "2026-01-16T00:30:00+01:00");
  assert.equal(withUrl.published_at_utc, "2026-01-15T23:30:00Z");
  assert.ok(!("source_url" in pat.posts.find((p) => p.post_id === 43)));
});

test("list_lane_posts: an empty lane is count 0, not an error", async () => {
  const env = { ...envWith(), DB: makeDb(ROWS, { laneRows: [] }) };
  const result = await callTool("list_lane_posts", { lane: "patreon" }, env);
  assert.equal(result.isError, false);
  assert.deepEqual(result.structuredContent, {
    schema_version: "1.0",
    lane: "patreon",
    timezone: "Europe/Budapest",
    count: 0,
    posts: [],
  });
});

test("list_lane_posts: invalid or missing lane is invalid_lane", async () => {
  const message = "lane must be one of: positions, patreon.";
  for (const args of [
    { lane: "daily" },
    { lane: "" },
    { lane: 1 },
    { lane: null },
    { limit: 3 },
    {},
    undefined,
  ]) {
    const result = await callTool("list_lane_posts", args);
    assert.equal(result.isError, true, JSON.stringify(args));
    assert.deepEqual(result.structuredContent, { error: "invalid_lane", message });
    assert.equal(result.content[0].text, message);
  }
});

test("list_lane_posts: bad limit is an invalid_limit tool error (max 20)", async () => {
  for (const limit of [0, 21, "abc", 2.5, "0", "21", "", -1, null, true, [3]]) {
    const result = await callTool("list_lane_posts", { lane: "positions", limit });
    assert.equal(result.isError, true, JSON.stringify(limit));
    assert.deepEqual(result.structuredContent, {
      error: "invalid_limit",
      message: "limit must be an integer from 1 to 20.",
    });
  }
});

const ALL_ROWS = [...ROWS, ...WINDOW_ROWS];
const winEnv = () => envWith(ALL_ROWS);
// Daily, window and weekly rows together, plus the lane posts.
const fullEnv = () => envWith([...ALL_ROWS, ...WEEKLY_ROWS]);

test("get_window_latest: the exact full window object", async () => {
  const result = await callTool("get_window_latest", {}, winEnv());
  assert.equal(result.isError, false);
  assert.deepEqual(result.structuredContent, {
    schema_version: "1.0",
    edition_id: "window-105",
    digest_id: 105,
    edition_type: "window",
    status: "complete",
    date: "2026-08-25",
    timezone: "Europe/Budapest",
    published_at: "2026-08-25T14:00:00+02:00",
    published_at_utc: "2026-08-25T12:00:00Z",
    title: "Window digest — 2026-08-25 14:00",
    tldr: "tldr 105",
    content: { format: "markdown", body: "Body 105 [¹](https://a.example/105)" },
    sources: [{ label: "¹", url: "https://a.example/105" }],
    topics: [{ slug: "s", label: "S", key: "k" }],
    deltas: [{ slug: "s", previously: "a", now: "b" }],
    stats: { item_count: 913, section_count: 8, source_counts: { telegram: 5, rss: 2 } },
    failed_sources: [],
    content_hash: result.structuredContent.content_hash,
  });
  assert.match(result.structuredContent.content_hash, /^sha256:[0-9a-f]{64}$/);
  assert.deepEqual(JSON.parse(result.content[0].text), result.structuredContent);
});

test("get_window_latest: no window digest is a not_found tool error", async () => {
  // Daily rows alone do not count.
  const result = await callTool("get_window_latest", {}, envWith(ROWS));
  assert.equal(result.isError, true);
  assert.deepEqual(result.structuredContent, {
    error: "not_found",
    message: "No window digest exists yet.",
  });
  assert.equal(result.content[0].text, "No window digest exists yet.");
});

test("window titles and published_at carry the real Budapest offset", async () => {
  const { structuredContent: out } = await callTool(
    "get_window_by_id",
    { digest_id: 101 },
    winEnv(),
  );
  assert.equal(out.title, "Window digest — 2026-01-15 19:00");
  assert.equal(out.published_at, "2026-01-15T19:00:00+01:00");
  assert.equal(out.edition_id, "window-101");
  const { structuredContent: summer } = await callTool(
    "get_window_by_id",
    { digest_id: 103 },
    winEnv(),
  );
  assert.equal(summer.title, "Window digest — 2026-08-25 02:00");
  assert.equal(summer.published_at, "2026-08-25T02:00:00+02:00");
});

test("list_window_digests: default 4, custom limit, max 12, content/sources stripped", async () => {
  let result = await callTool("list_window_digests", undefined, winEnv());
  assert.equal(result.isError, false);
  const out = result.structuredContent;
  assert.equal(out.schema_version, "1.0");
  assert.equal(out.timezone, "Europe/Budapest");
  assert.equal(out.count, 4);
  assert.deepEqual(
    out.digests.map((d) => d.digest_id),
    [105, 104, 103, 102],
  );
  assert.deepEqual(JSON.parse(result.content[0].text), out);
  const full = (await callTool("get_window_by_id", { digest_id: 105 }, winEnv())).structuredContent;
  const { content: _c, sources: _s, ...rest } = full;
  assert.deepEqual(out.digests[0], rest);
  assert.deepEqual(Object.keys(out.digests[0]), Object.keys(rest));
  for (const d of out.digests) assert.ok(!("content" in d) && !("sources" in d));

  for (const [args, n] of [
    [{ limit: 2 }, 2],
    [{ limit: "3" }, 3],
    [{}, 4],
    [{ limit: 12 }, 5], // only five window rows exist; daily rows never appear
  ]) {
    result = await callTool("list_window_digests", args, winEnv());
    assert.equal(result.structuredContent.count, n, JSON.stringify(args));
    assert.ok(result.structuredContent.digests.every((d) => d.edition_type === "window"));
  }
});

test("list_window_digests: bad limit is an invalid_limit tool error", async () => {
  for (const limit of [0, 13, "abc", 1.5, "13", "", -1, null]) {
    const result = await callTool("list_window_digests", { limit }, winEnv());
    assert.equal(result.isError, true, JSON.stringify(limit));
    assert.deepEqual(result.structuredContent, {
      error: "invalid_limit",
      message: "limit must be an integer from 1 to 12.",
    });
    assert.equal(result.content[0].text, "limit must be an integer from 1 to 12.");
  }
});

test("get_window_by_id: full object, number or digit string", async () => {
  const a = await callTool("get_window_by_id", { digest_id: 104 }, winEnv());
  const b = await callTool("get_window_by_id", { digest_id: "104" }, winEnv());
  assert.equal(a.isError, false);
  assert.equal(a.structuredContent.digest_id, 104);
  assert.equal(a.structuredContent.edition_type, "window");
  assert.equal(a.structuredContent.content.body, "Body 104 [¹](https://a.example/104)");
  assert.deepEqual(b.structuredContent, a.structuredContent);
});

test("get_window_by_id: invalid ids are invalid_id tool errors", async () => {
  for (const args of [
    { digest_id: 0 },
    { digest_id: -1 },
    { digest_id: "x" },
    { digest_id: 1.5 },
    { digest_id: "" },
    { digest_id: null },
    {},
    undefined,
  ]) {
    const result = await callTool("get_window_by_id", args, winEnv());
    assert.equal(result.isError, true, JSON.stringify(args));
    assert.deepEqual(result.structuredContent, {
      error: "invalid_id",
      message: "digest_id must be an integer of 1 or more.",
    });
  }
});

test("get_window_by_id: unknown id and a daily row's id are not_found", async () => {
  for (const digest_id of [9999, 12, 5]) {
    const result = await callTool("get_window_by_id", { digest_id }, winEnv());
    assert.equal(result.isError, true, String(digest_id));
    assert.deepEqual(result.structuredContent, {
      error: "not_found",
      message: `No window digest exists with digest_id ${digest_id}.`,
    });
    assert.equal(result.content[0].text, result.structuredContent.message);
  }
});

test("daily tools never return window rows", async () => {
  // Window 105 is newer than daily 12, yet the daily tools skip it.
  const env = winEnv();
  assert.equal((await callTool("get_daily_latest", {}, env)).structuredContent.digest_id, 12);
  const list = (await callTool("list_daily_editions", { limit: 14 }, env)).structuredContent;
  assert.equal(list.count, 8);
  assert.ok(list.editions.every((e) => e.edition_type === "daily"));
  const day = (await callTool("get_daily_by_date", { date: "2026-08-25" }, env)).structuredContent;
  assert.equal(day.digest_id, 12);
  assert.equal((await callTool("health", {}, env)).structuredContent.latest_daily.digest_id, 12);
});

test("window tools: D1 failure is -32603 without leaking the error text", async () => {
  const errors = [];
  const origErr = console.error;
  console.error = (...a) => errors.push(a.join(" "));
  try {
    const env = { ...envWith(), DB: makeDb(ALL_ROWS, { fail: true }) };
    const calls = [
      { name: "get_window_latest" },
      { name: "list_window_digests" },
      { name: "get_window_by_id", arguments: { digest_id: 101 } },
    ];
    for (const params of calls) {
      const res = await mcp(rpc("tools/call", params), { env });
      assert.equal(res.status, 200);
      const text = await res.text();
      assert.ok(!text.includes("secret"));
      assert.equal(JSON.parse(text).error.code, -32603);
      assert.equal(JSON.parse(text).error.message, "Internal error");
    }
  } finally {
    console.error = origErr;
  }
  assert.equal(errors.length, 3);
  assert.ok(errors.every((e) => !e.includes(MCP))); // the log may hold the message, never the token
});

test("tools/call: unknown tool -32602, unknown method -32601", async () => {
  let body = await (await mcp(rpc("tools/call", { name: "nope" }, 3))).json();
  assert.deepEqual(body, {
    jsonrpc: "2.0",
    id: 3,
    error: { code: -32602, message: "Unknown tool" },
  });
  body = await (await mcp(rpc("tools/call", undefined, 4))).json();
  assert.equal(body.error.code, -32602);
  body = await (await mcp(rpc("resources/list", undefined, 5))).json();
  assert.deepEqual(body, {
    jsonrpc: "2.0",
    id: 5,
    error: { code: -32601, message: "Method not found" },
  });
});

test("D1 failure: -32603 over HTTP 200, no internals leaked", async () => {
  const errors = [];
  const origErr = console.error;
  console.error = (...a) => errors.push(a.join(" "));
  try {
    const env = { ...envWith(), DB: makeDb(ROWS, { fail: true }) };
    const calls = [
      { name: "health" },
      { name: "get_daily_latest" },
      { name: "get_daily_by_date", arguments: { date: "2026-08-20" } },
      { name: "list_daily_editions" },
      { name: "list_lane_posts", arguments: { lane: "positions" } },
    ];
    for (const params of calls) {
      const res = await mcp(rpc("tools/call", params), { env });
      assert.equal(res.status, 200);
      const text = await res.text();
      assert.ok(!text.includes("secret"));
      assert.equal(JSON.parse(text).error.code, -32603);
      assert.equal(JSON.parse(text).error.message, "Internal error");
    }
  } finally {
    console.error = origErr;
  }
  assert.equal(errors.length, 5);
  assert.ok(!errors[0].includes(MCP));
});

test("malformed input: parse error and invalid requests are HTTP 400", async () => {
  let res = await mcp("{not json");
  assert.equal(res.status, 400);
  assertHeaders(res);
  assert.deepEqual(await res.json(), {
    jsonrpc: "2.0",
    id: null,
    error: { code: -32700, message: "Parse error" },
  });
  const invalid = [
    [rpc("ping"), rpc("ping", undefined, 2)], // batch
    [],
    "42",
    "null",
    { id: 1, method: "ping" }, // no jsonrpc
    { jsonrpc: "1.0", id: 1, method: "ping" },
    { jsonrpc: "2.0", id: 1, method: 5 },
    { jsonrpc: "2.0", id: 1 },
  ];
  for (const body of invalid) {
    res = await mcp(body);
    assert.equal(res.status, 400, JSON.stringify(body));
    assert.deepEqual(await res.json(), {
      jsonrpc: "2.0",
      id: null,
      error: { code: -32600, message: "Invalid Request" },
    });
  }
});

test("logs: one structured line per request, never the token, path or body", async () => {
  const lines = [];
  const orig = console.log;
  console.log = (...a) => lines.push(a.join(" "));
  try {
    await mcp(rpc("initialize", { protocolVersion: "2025-06-18" }));
    await mcp({ jsonrpc: "2.0", method: "notifications/initialized" });
    await mcp(rpc("tools/call", { name: "health" }));
    await mcp(rpc("bogus/method"));
    await mcp("{not json");
  } finally {
    console.log = orig;
  }
  assert.equal(lines.length, 5);
  assert.deepEqual(
    lines.map((l) => JSON.parse(l)),
    [
      { event: "mcp", method: "initialize", status: 200 },
      { event: "mcp", method: "notification", status: 202 },
      { event: "mcp", method: "tools/call", status: 200, tool: "health", is_error: false },
      { event: "mcp", method: "bogus/method", status: 200 },
      { event: "mcp", method: "invalid", status: 400 },
    ],
  );
  for (const l of lines) {
    assert.ok(!l.includes(MCP) && !l.includes("/mcp/") && !l.includes("http"), l);
  }
});

test("body size cap: oversize content-length or body is 413 -32600", async () => {
  const expected = {
    jsonrpc: "2.0",
    id: null,
    error: { code: -32600, message: "Request too large" },
  };
  const big = JSON.stringify({ ...rpc("ping"), pad: "x".repeat(65536) });
  let res = await mcp(big);
  assert.equal(res.status, 413);
  assertHeaders(res);
  assert.deepEqual(await res.json(), expected);
  // Declared length alone is enough, before the body is read.
  res = await mcp(JSON.stringify(rpc("ping")), {
    headers: { "content-length": "65537" },
  });
  assert.equal(res.status, 413);
  assert.deepEqual(await res.json(), expected);
  // Just under the cap still works.
  const ok = JSON.stringify({ ...rpc("ping"), pad: "x".repeat(60000) });
  assert.equal((await mcp(ok)).status, 200);
});

test("lenient on Accept, Origin and MCP-Protocol-Version; no OAuth discovery", async () => {
  const res = await mcp(rpc("initialize", { protocolVersion: "2025-06-18" }), {
    headers: {
      accept: "text/event-stream",
      origin: "https://evil.example",
      "mcp-protocol-version": "1999-01-01",
    },
  });
  assert.equal(res.status, 200);
  assert.equal((await res.json()).result.protocolVersion, "2025-06-18");
  for (const path of [
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-authorization-server",
  ]) {
    const r = await send(path, { method: "GET" });
    assert.equal(r.status, 404, path);
    assert.equal(await r.text(), "Not Found");
    assert.equal(r.headers.get("www-authenticate"), null);
  }
});

// ── since_id ────────────────────────────────────────────────────────────

const ids = (result, key) => result.structuredContent[key].map((x) => x.digest_id ?? x.post_id);

test("since_id on the list tools: only larger ids, newest first, limit still caps", async () => {
  const env = fullEnv();
  // [tool, list key, arguments, expected ids]
  for (const [name, key, args, expected] of [
    ["list_daily_editions", "editions", { since_id: 10 }, [12, 11]],
    ["list_daily_editions", "editions", { since_id: "10" }, [12, 11]],
    ["list_daily_editions", "editions", { since_id: 10, limit: 1 }, [12]],
    ["list_window_digests", "digests", { since_id: 103 }, [105, 104]],
    ["list_window_digests", "digests", { since_id: 101 }, [105, 104, 103, 102]],
    ["list_weekly_digests", "digests", { since_id: 202 }, [205, 204, 203]],
    ["list_weekly_digests", "digests", { since_id: 202, limit: 2 }, [205, 204]],
    ["list_lane_posts", "posts", { lane: "positions", since_id: 40 }, [41]],
    ["list_lane_posts", "posts", { lane: "patreon", since_id: 44 }, [45, 46, 47, 48]],
    ["list_lane_posts", "posts", { lane: "patreon", since_id: 44, limit: 2 }, [45, 46]],
  ]) {
    const result = await callTool(name, args, env);
    assert.equal(result.isError, false, `${name} ${JSON.stringify(args)}`);
    assert.deepEqual(ids(result, key), expected, `${name} ${JSON.stringify(args)}`);
    assert.equal(result.structuredContent.count, expected.length);
  }
});

test("since_id 0 returns everything; one above every row is an empty list, not an error", async () => {
  const env = fullEnv();
  for (const [name, key, extra] of [
    ["list_daily_editions", "editions", {}],
    ["list_window_digests", "digests", {}],
    ["list_weekly_digests", "digests", {}],
    ["list_lane_posts", "posts", { lane: "positions" }],
  ]) {
    const unfiltered = await callTool(name, extra, env);
    const zero = await callTool(name, { ...extra, since_id: 0 }, env);
    assert.deepEqual(zero.structuredContent, unfiltered.structuredContent, name);
    for (const since_id of [100000, "100000", Number.MAX_SAFE_INTEGER]) {
      const none = await callTool(name, { ...extra, since_id }, env);
      assert.equal(none.isError, false, name);
      assert.equal(none.structuredContent.count, 0, name);
      assert.deepEqual(none.structuredContent[key], [], name);
    }
  }
});

test("since_id compares ids, not created_at: a backfilled row with a larger id still appears", async () => {
  const rows = [
    mkRow(60, "2026-08-20T18:00:00+00:00"),
    mkRow(61, "2026-08-10T18:00:00+00:00"), // ingested later, dated earlier
    mkRow(59, "2026-08-24T18:00:00+00:00"),
  ];
  const result = await callTool("list_daily_editions", { since_id: 59 }, envWith(rows));
  assert.deepEqual(ids(result, "editions"), [60, 61]); // newest created_at first
});

test("since_id: anything but an integer of 0 or more is invalid_since_id", async () => {
  const message = "since_id must be an integer of 0 or more.";
  const bad = [-1, 1.5, "x", "", "-1", "1.5", null, true, [3], {}, "9999999999999999999", 1e300];
  for (const [name, extra] of [
    ["list_daily_editions", {}],
    ["list_window_digests", {}],
    ["list_weekly_digests", {}],
    ["list_lane_posts", { lane: "positions" }],
    ["get_briefing", {}],
  ]) {
    for (const since_id of bad) {
      const result = await callTool(name, { ...extra, since_id }, fullEnv());
      assert.equal(result.isError, true, `${name} ${JSON.stringify(since_id)}`);
      assert.deepEqual(result.structuredContent, { error: "invalid_since_id", message });
      assert.equal(result.content[0].text, message);
    }
  }
});

test("since_id is bound as a parameter, never part of the SQL text", async () => {
  const log = [];
  const env = { ...envWith(), DB: makeDb(ALL_ROWS, { laneRows: LANE_ROWS, log }) };
  await callTool("list_window_digests", { since_id: "103" }, env);
  await callTool("list_lane_posts", { lane: "patreon", since_id: 44 }, env);
  assert.equal(log.length, 2);
  assert.match(log[0].sql, /kind = \? AND id > \?/);
  assert.deepEqual(log[0].args, ["window", 103, 4]);
  assert.match(log[1].sql, /WHERE lane = \? AND id > \?/);
  assert.deepEqual(log[1].args, ["patreon", 44, 5]);
  for (const { sql } of log) assert.doesNotMatch(sql, /103|window|patreon|44/);
});

// ── include_sources ─────────────────────────────────────────────────────

const SOURCE_READS = [
  ["get_daily_latest", {}],
  ["get_daily_by_date", { date: "2026-08-23" }],
  ["get_window_latest", {}],
  ["get_window_by_id", { digest_id: 105 }],
  ["get_weekly_latest", {}],
  ["get_weekly_by_id", { digest_id: 201 }],
];

test('include_sources: default and true keep sources; false and "false" drop only that key', async () => {
  for (const [name, args] of SOURCE_READS) {
    const base = await callTool(name, args, fullEnv());
    assert.ok(Array.isArray(base.structuredContent.sources), name);
    assert.ok(base.structuredContent.sources.length > 0, name);
    for (const include_sources of [true, "true"]) {
      const same = await callTool(name, { ...args, include_sources }, fullEnv());
      assert.deepEqual(same.structuredContent, base.structuredContent, name);
      assert.equal(same.content[0].text, base.content[0].text, name);
    }
    for (const include_sources of [false, "false"]) {
      const slim = await callTool(name, { ...args, include_sources }, fullEnv());
      assert.equal(slim.isError, false, name);
      const { sources: _s, ...rest } = base.structuredContent;
      assert.deepEqual(slim.structuredContent, rest, name);
      assert.deepEqual(Object.keys(slim.structuredContent), Object.keys(rest), name); // order kept
      assert.ok(!slim.content[0].text.includes('"sources"'), name);
      assert.deepEqual(JSON.parse(slim.content[0].text), slim.structuredContent, name);
    }
  }
});

test("include_sources: anything but true/false (or their strings) is invalid_argument", async () => {
  const message = "include_sources must be true or false.";
  for (const [name, args] of [...SOURCE_READS, ["get_briefing", {}]]) {
    for (const include_sources of ["no", "TRUE", "", 0, 1, null, [], {}, "yes"]) {
      const result = await callTool(name, { ...args, include_sources }, fullEnv());
      assert.equal(result.isError, true, `${name} ${JSON.stringify(include_sources)}`);
      assert.deepEqual(result.structuredContent, { error: "invalid_argument", message });
      assert.equal(result.content[0].text, message);
    }
  }
});

// ── weekly tools ────────────────────────────────────────────────────────

test("get_weekly_latest: the exact full weekly object", async () => {
  const result = await callTool("get_weekly_latest", {}, fullEnv());
  assert.equal(result.isError, false);
  assert.deepEqual(result.structuredContent, {
    schema_version: "1.0",
    edition_id: "weekly-205",
    digest_id: 205,
    edition_type: "weekly",
    status: "complete",
    date: "2026-08-23",
    timezone: "Europe/Budapest",
    published_at: "2026-08-23T20:30:00+02:00",
    published_at_utc: "2026-08-23T18:30:00Z",
    title: "Weekly brief — 2026-08-23",
    tldr: "tldr 205",
    content: { format: "markdown", body: "Body 205 [¹](https://a.example/205)" },
    sources: [{ label: "¹", url: "https://a.example/205" }],
    topics: [{ slug: "s", label: "S", key: "k" }],
    deltas: [{ slug: "s", previously: "a", now: "b" }],
    stats: { item_count: 913, section_count: 8, source_counts: { telegram: 5, rss: 2 } },
    failed_sources: [],
    content_hash: result.structuredContent.content_hash,
  });
  assert.match(result.structuredContent.content_hash, /^sha256:[0-9a-f]{64}$/);
  assert.deepEqual(JSON.parse(result.content[0].text), result.structuredContent);
  // Same key order as the daily and window objects.
  const daily = (await callTool("get_daily_latest", {}, fullEnv())).structuredContent;
  assert.deepEqual(Object.keys(result.structuredContent), Object.keys(daily));
});

test("get_weekly_latest: no weekly brief is a not_found tool error", async () => {
  const result = await callTool("get_weekly_latest", {}, envWith([...ROWS, ...WINDOW_ROWS]));
  assert.equal(result.isError, true);
  assert.deepEqual(result.structuredContent, {
    error: "not_found",
    message: "No weekly brief exists yet.",
  });
  assert.equal(result.content[0].text, "No weekly brief exists yet.");
});

test("list_weekly_digests: default 4, custom limit, max 12, content/sources stripped", async () => {
  let result = await callTool("list_weekly_digests", undefined, fullEnv());
  const out = result.structuredContent;
  assert.deepEqual(Object.keys(out), ["schema_version", "timezone", "count", "digests"]);
  assert.equal(out.count, 4);
  assert.deepEqual(
    out.digests.map((d) => d.digest_id),
    [205, 204, 203, 202],
  );
  assert.deepEqual(JSON.parse(result.content[0].text), out);
  const full = (await callTool("get_weekly_by_id", { digest_id: 205 }, fullEnv()))
    .structuredContent;
  const { content: _c, sources: _s, ...rest } = full;
  assert.deepEqual(out.digests[0], rest);
  assert.deepEqual(Object.keys(out.digests[0]), Object.keys(rest));
  for (const [args, n] of [
    [{ limit: 2 }, 2],
    [{ limit: "3" }, 3],
    [{}, 4],
    [{ limit: 12 }, 5], // only five weekly rows exist; daily and window rows never appear
  ]) {
    result = await callTool("list_weekly_digests", args, fullEnv());
    assert.equal(result.structuredContent.count, n, JSON.stringify(args));
    assert.ok(result.structuredContent.digests.every((d) => d.edition_type === "weekly"));
  }
  assert.equal((await callTool("list_weekly_digests", {}, envWith([]))).structuredContent.count, 0);
});

test("list_weekly_digests: bad limit is an invalid_limit tool error", async () => {
  for (const limit of [0, 13, "abc", 1.5, "13", "", -1, null]) {
    const result = await callTool("list_weekly_digests", { limit }, fullEnv());
    assert.equal(result.isError, true, JSON.stringify(limit));
    assert.deepEqual(result.structuredContent, {
      error: "invalid_limit",
      message: "limit must be an integer from 1 to 12.",
    });
  }
});

test("get_weekly_by_id: full object by number or digit string; bad ids are invalid_id", async () => {
  const a = await callTool("get_weekly_by_id", { digest_id: 203 }, fullEnv());
  const b = await callTool("get_weekly_by_id", { digest_id: "203" }, fullEnv());
  assert.equal(a.isError, false);
  assert.equal(a.structuredContent.edition_id, "weekly-203");
  assert.equal(a.structuredContent.edition_type, "weekly");
  assert.equal(a.structuredContent.content.body, "Body 203 [¹](https://a.example/203)");
  assert.deepEqual(b.structuredContent, a.structuredContent);
  for (const args of [
    { digest_id: 0 },
    { digest_id: -1 },
    { digest_id: "x" },
    { digest_id: 1.5 },
    { digest_id: "" },
    { digest_id: null },
    {},
    undefined,
  ]) {
    const result = await callTool("get_weekly_by_id", args, fullEnv());
    assert.deepEqual(result.structuredContent, {
      error: "invalid_id",
      message: "digest_id must be an integer of 1 or more.",
    });
  }
});

test("get_weekly_by_id: unknown, daily and window ids are not_found", async () => {
  for (const digest_id of [9999, 12, 105]) {
    const result = await callTool("get_weekly_by_id", { digest_id }, fullEnv());
    assert.equal(result.isError, true, String(digest_id));
    assert.deepEqual(result.structuredContent, {
      error: "not_found",
      message: `No weekly brief exists with digest_id ${digest_id}.`,
    });
  }
  // And a weekly id is not a window digest.
  const result = await callTool("get_window_by_id", { digest_id: 201 }, fullEnv());
  assert.equal(result.structuredContent.error, "not_found");
});

test("daily and window tools never return weekly rows", async () => {
  const env = fullEnv();
  assert.equal((await callTool("get_daily_latest", {}, env)).structuredContent.digest_id, 12);
  assert.equal((await callTool("get_window_latest", {}, env)).structuredContent.digest_id, 105);
  const windows = (await callTool("list_window_digests", { limit: 12 }, env)).structuredContent;
  assert.ok(windows.digests.every((d) => d.edition_type === "window"));
  const daily = (await callTool("list_daily_editions", { limit: 14 }, env)).structuredContent;
  assert.ok(daily.editions.every((d) => d.edition_type === "daily"));
});

test("weekly tools: D1 failure is -32603 without leaking the error text", async () => {
  const errors = [];
  const origErr = console.error;
  console.error = (...a) => errors.push(a.join(" "));
  try {
    const env = { ...envWith(), DB: makeDb(ALL_ROWS, { fail: true }) };
    for (const params of [
      { name: "get_weekly_latest" },
      { name: "list_weekly_digests" },
      { name: "get_weekly_by_id", arguments: { digest_id: 201 } },
    ]) {
      const res = await mcp(rpc("tools/call", params), { env });
      assert.equal(res.status, 200);
      const text = await res.text();
      assert.ok(!text.includes("secret"));
      assert.equal(JSON.parse(text).error.code, -32603);
      assert.equal(JSON.parse(text).error.message, "Internal error");
    }
  } finally {
    console.error = origErr;
  }
  assert.equal(errors.length, 3);
});

// ── get_briefing ────────────────────────────────────────────────────────

const briefing = async (args, env = fullEnv()) => {
  const result = await callTool("get_briefing", args, env);
  assert.equal(result.isError, false, JSON.stringify(result.structuredContent));
  assert.deepEqual(JSON.parse(result.content[0].text), result.structuredContent);
  return result.structuredContent;
};
const idsOf = (list) => list.map((x) => x.digest_id ?? x.post_id);

test("get_briefing without since_id: the daily, the windows after it, two posts per lane", async () => {
  const b = await briefing({});
  assert.deepEqual(Object.keys(b), [
    "schema_version",
    "timezone",
    "generated_at",
    "generated_at_utc",
    "since_id",
    "health",
    "daily",
    "windows",
    "windows_truncated",
    "lanes",
    "next_since_id",
  ]);
  assert.equal(b.schema_version, "1.0");
  assert.equal(b.timezone, "Europe/Budapest");
  assert.equal(b.generated_at, "2026-08-25T20:00:00+02:00");
  assert.equal(b.generated_at_utc, "2026-08-25T18:00:00Z");
  assert.equal(b.since_id, null);
  // The health payload is the same object the health tool returns.
  assert.deepEqual(b.health, (await callTool("health", {}, fullEnv())).structuredContent);
  assert.equal(b.daily.digest_id, 12);
  assert.equal(b.daily.edition_type, "daily");
  // Window 102 (08-24 18:00Z) is older than daily 12 (08-24 22:30Z): not "since" it.
  assert.deepEqual(idsOf(b.windows), [105, 104, 103]);
  assert.ok(b.windows.every((w) => w.edition_type === "window"));
  assert.equal(b.windows_truncated, false);
  assert.deepEqual(Object.keys(b.lanes), ["positions", "patreon"]);
  assert.deepEqual(idsOf(b.lanes.positions), [40, 41]);
  assert.deepEqual(idsOf(b.lanes.patreon), [43, 42]); // two newest, not five
  // The newest ids in the database: weekly 205, not just the ones returned.
  assert.equal(b.next_since_id, 205);
});

test("get_briefing: sources are dropped by default and kept with include_sources", async () => {
  let b = await briefing({});
  assert.ok(!("sources" in b.daily));
  assert.ok(b.windows.every((w) => !("sources" in w)));
  assert.ok(b.windows.length > 0);
  for (const post of [...b.lanes.positions, ...b.lanes.patreon]) assert.ok(!("sources" in post));
  const withSources = await briefing({ include_sources: true });
  assert.ok(Array.isArray(withSources.daily.sources));
  assert.ok(withSources.windows.every((w) => Array.isArray(w.sources)));
  for (const include_sources of [false, "false"]) {
    b = await briefing({ include_sources });
    assert.ok(!("sources" in b.daily));
  }
  const { sources: _s, ...dailyRest } = withSources.daily;
  assert.deepEqual(b.daily, dailyRest);
  // Lane post objects are unchanged by the flag.
  assert.deepEqual(withSources.lanes, b.lanes);
});

test("get_briefing with since_id: the daily only if newer, then larger ids only", async () => {
  let b = await briefing({ since_id: 104 });
  assert.equal(b.since_id, 104);
  assert.equal(b.daily, null); // daily id 12 <= 104
  assert.deepEqual(idsOf(b.windows), [105]);
  assert.deepEqual(b.lanes, { positions: [], patreon: [] });
  assert.equal(b.next_since_id, 205);

  b = await briefing({ since_id: "10" });
  assert.equal(b.daily.digest_id, 12); // 12 > 10
  assert.deepEqual(idsOf(b.windows), [105, 104, 103, 102]); // five match, four returned
  assert.equal(b.windows_truncated, true);
  assert.deepEqual(idsOf(b.lanes.positions), [40, 41]);
  assert.deepEqual(idsOf(b.lanes.patreon), [43, 42]);

  // since_id 0 behaves like "everything newer than nothing".
  b = await briefing({ since_id: 0 });
  assert.equal(b.since_id, 0);
  assert.equal(b.daily.digest_id, 12);

  // Passing next_since_id back returns nothing new.
  b = await briefing({ since_id: 205 });
  assert.equal(b.daily, null);
  assert.deepEqual(b.windows, []);
  assert.equal(b.windows_truncated, false);
  assert.deepEqual(b.lanes, { positions: [], patreon: [] });
  assert.equal(b.next_since_id, 205);

  // A lane post can carry the highest id.
  const rows = [mkRow(12, "2026-08-24T22:30:00+00:00")];
  const lane = [mkLane(900, "positions", "2026-08-25T10:00:00+00:00")];
  b = await briefing({}, { ...envWith(), DB: makeDb(rows, { laneRows: lane }) });
  assert.equal(b.next_since_id, 900);
});

test("get_briefing: more than four windows is capped and flagged truncated", async () => {
  const old = mkRow(1, "2026-01-01T00:00:00+00:00");
  const five = [
    mkRow(5, "2026-08-25T12:00:00+00:00", "window"),
    mkRow(4, "2026-08-25T06:00:00+00:00", "window"),
    mkRow(3, "2026-08-25T00:00:00+00:00", "window"),
    mkRow(2, "2026-08-24T18:00:00+00:00", "window"),
    mkRow(6, "2026-08-24T12:00:00+00:00", "window"),
  ];
  const env = (rows) => ({ ...envWith(), DB: makeDb(rows, { laneRows: [] }) });
  let b = await briefing({}, env([old, ...five]));
  assert.deepEqual(idsOf(b.windows), [5, 4, 3, 2]);
  assert.equal(b.windows_truncated, true);
  // Exactly four matching: complete, not truncated.
  b = await briefing({}, env([old, ...five.slice(0, 4)]));
  assert.deepEqual(idsOf(b.windows), [5, 4, 3, 2]);
  assert.equal(b.windows_truncated, false);
  // With since_id the same cap applies (five ids are larger than 1).
  b = await briefing({ since_id: 1 }, env([old, ...five]));
  assert.deepEqual(idsOf(b.windows), [5, 4, 3, 2]);
  assert.equal(b.windows_truncated, true);
  assert.equal(b.daily, null);
});

test("get_briefing without any daily: all windows, capped", async () => {
  const rows = WINDOW_ROWS; // five windows, no daily
  const b = await briefing({}, { ...envWith(), DB: makeDb(rows, { laneRows: [] }) });
  assert.equal(b.daily, null);
  assert.deepEqual(idsOf(b.windows), [105, 104, 103, 102]);
  assert.equal(b.windows_truncated, true);
  assert.equal(b.health.latest_daily, null);
  assert.equal(b.next_since_id, 105);
});

test("get_briefing on an empty database", async () => {
  const b = await briefing({}, { ...envWith(), DB: makeDb([], { laneRows: [] }) });
  assert.equal(b.since_id, null);
  assert.equal(b.daily, null);
  assert.deepEqual(b.windows, []);
  assert.equal(b.windows_truncated, false);
  assert.deepEqual(b.lanes, { positions: [], patreon: [] });
  assert.equal(b.next_since_id, null);
  assert.equal(b.health.latest_daily, null);
  assert.equal(b.health.window_overdue, true);
  assert.deepEqual(
    Object.keys(b.health),
    Object.keys((await callTool("health", {}, fullEnv())).structuredContent),
  );
});

test("get_briefing: D1 failure is -32603 without leaking the error text", async () => {
  const errors = [];
  const origErr = console.error;
  console.error = (...a) => errors.push(a.join(" "));
  try {
    const env = { ...envWith(), DB: makeDb(ALL_ROWS, { fail: true }) };
    const res = await mcp(rpc("tools/call", { name: "get_briefing" }), { env });
    const text = await res.text();
    assert.ok(!text.includes("secret"));
    assert.equal(JSON.parse(text).error.code, -32603);
  } finally {
    console.error = origErr;
  }
  assert.equal(errors.length, 1);
});

// ── search_digests ──────────────────────────────────────────────────────

const mkHit = (id, created_at, kind, tldr, body_md, extra = {}) => ({
  ...mkRow(id, created_at, kind),
  tldr,
  body_md,
  ...extra,
});

// "chip" is in four rows, only three of them recent; "rally" in two.
const SEARCH_ROWS = [
  mkHit(301, "2026-08-24T10:00:00+00:00", "daily", "Chip rally", "Semiconductor stocks rally."),
  mkHit(302, "2026-08-25T06:00:00+00:00", "window", "Supply", "Chip supply is tight."),
  mkHit(303, "2026-08-23T18:30:00+00:00", "weekly", "Week", "A week of chip news.", { rank: -1 }),
  mkHit(304, "2026-06-01T10:00:00+00:00", "daily", "Old chip story", "History of the chip."),
  mkHit(305, "2026-08-22T10:00:00+00:00", "daily", "Unrelated", "Nothing here."),
];
const searchEnv = (opts = {}) => ({
  ...envWith(),
  DB: makeDb(SEARCH_ROWS, { laneRows: [], ...opts }),
});
const search = (args, env = searchEnv()) => callTool("search_digests", args, env);

test("search_digests: summaries with plain-text snippets, best match first", async () => {
  const log = [];
  const result = await search({ query: "chip" }, searchEnv({ log }));
  assert.equal(result.isError, false);
  const out = result.structuredContent;
  assert.deepEqual(Object.keys(out), [
    "schema_version",
    "timezone",
    "query",
    "days",
    "kind",
    "count",
    "results",
  ]);
  assert.equal(out.schema_version, "1.0");
  assert.equal(out.timezone, "Europe/Budapest");
  assert.equal(out.query, "chip");
  assert.equal(out.days, 30);
  assert.equal(out.kind, null);
  // 303 ranks first (fake bm25), then newest id first; 304 is older than 30 days.
  assert.deepEqual(
    out.results.map((r) => r.digest_id),
    [303, 302, 301],
  );
  assert.equal(out.count, 3);
  assert.deepEqual(JSON.parse(result.content[0].text), out);
  assert.deepEqual(out.results[2], {
    edition_id: "daily-2026-08-24",
    digest_id: 301,
    edition_type: "daily",
    date: "2026-08-24",
    published_at: "2026-08-24T12:00:00+02:00",
    title: "Daily brief — 2026-08-24",
    tldr: "Chip rally",
    snippet: "…chip Semiconductor stocks rally.…",
  });
  assert.deepEqual(Object.keys(out.results[2]), [
    "edition_id",
    "digest_id",
    "edition_type",
    "date",
    "published_at",
    "title",
    "tldr",
    "snippet",
  ]);
  assert.equal(out.results[1].edition_id, "window-302");
  assert.equal(out.results[1].title, "Window digest — 2026-08-25 08:00");
  assert.equal(out.results[0].edition_id, "weekly-303");
  assert.equal(out.results[0].title, "Weekly brief — 2026-08-23");
  for (const r of out.results) {
    assert.ok(
      !("content" in r) && !("sources" in r) && !("body_html" in r) && !("provenance" in r),
    );
    assert.ok(!/[\u0001\u0002]/.test(r.snippet), "highlight markers stripped");
  }
  assert.ok(!/[\u0001\u0002]/.test(result.content[0].text));
  // The query ran once, with the MATCH, the cutoff and the limit as bound values.
  assert.equal(log.length, 1);
  assert.deepEqual(log[0].args, ['"chip"', "2026-07-26T18:00:00.000Z", 5]);
  assert.match(log[0].sql, /JOIN digests d ON d\.id = digests_fts\.rowid/);
  assert.doesNotMatch(log[0].sql, /chip|body_md|_hu|body_html|provenance/);
});

test("search_digests: kind filter, days window, limit and multi-word AND", async () => {
  const log = [];
  let out = (await search({ query: "chip", kind: "window" }, searchEnv({ log }))).structuredContent;
  assert.deepEqual(
    out.results.map((r) => r.digest_id),
    [302],
  );
  assert.equal(out.kind, "window");
  assert.match(log[0].sql, /AND d\.kind = \?/);
  assert.deepEqual(log[0].args, ['"chip"', "2026-07-26T18:00:00.000Z", "window", 5]);

  out = (await search({ query: "chip", kind: "daily" })).structuredContent;
  assert.deepEqual(
    out.results.map((r) => r.digest_id),
    [301],
  );

  // days: 7 drops 08-17 and older; 365 reaches back to June.
  out = (await search({ query: "chip", days: 7 })).structuredContent;
  assert.equal(out.days, 7);
  assert.deepEqual(
    out.results.map((r) => r.digest_id),
    [303, 302, 301],
  );
  out = (await search({ query: "chip", days: 1 })).structuredContent;
  assert.deepEqual(
    out.results.map((r) => r.digest_id),
    [302], // created within the last 24h of the frozen 18:00Z
  );
  out = (await search({ query: "chip", days: "365" })).structuredContent;
  assert.deepEqual(
    out.results.map((r) => r.digest_id),
    [303, 304, 302, 301],
  );

  out = (await search({ query: "chip", limit: 2 })).structuredContent;
  assert.equal(out.count, 2);
  out = (await search({ query: "chip", limit: "1" })).structuredContent;
  assert.equal(out.count, 1);

  // Every word must match.
  out = (await search({ query: "chip rally" })).structuredContent;
  assert.deepEqual(
    out.results.map((r) => r.digest_id),
    [301],
  );
  out = (await search({ query: "nonexistentword" })).structuredContent;
  assert.deepEqual(out, { ...out, count: 0, results: [] });
  assert.equal((await search({ query: "  chip  " })).structuredContent.query, "chip");
});

test("search_digests: the MATCH string is the site's quoted-phrase builder", async () => {
  const log = [];
  await search({ query: 'chip "NEAR( tldr:* OR' }, searchEnv({ log }));
  assert.equal(log[0].args[0], '"chip" """NEAR(" "tldr:*" "OR"');
});

test('search_digests: a snippet that is empty falls back to ""', async () => {
  const rows = [mkHit(401, "2026-08-24T10:00:00+00:00", "daily", "Chip", "x", { snip: null })];
  const env = { ...envWith(), DB: makeDb(rows, { laneRows: [] }) };
  const out = (await search({ query: "chip" }, env)).structuredContent;
  assert.equal(out.results[0].snippet, "");
});

test("search_digests: invalid query, days, kind and limit are tool errors", async () => {
  const queryMsg = "query must contain at least one searchable word.";
  for (const args of [
    {},
    undefined,
    { query: "" },
    { query: "   " },
    { query: 5 },
    { query: null },
    { query: ["chip"] },
    { query: "!!! ---" }, // nothing the tokenizer could match
  ]) {
    const result = await search(args);
    assert.equal(result.isError, true, JSON.stringify(args));
    assert.deepEqual(result.structuredContent, { error: "invalid_query", message: queryMsg });
    assert.equal(result.content[0].text, queryMsg);
  }
  const long = await search({ query: "a".repeat(201) });
  assert.equal(long.structuredContent.error, "invalid_query");
  assert.equal((await search({ query: "a".repeat(200) })).isError, false);
  assert.equal((await search({ query: ` ${"a".repeat(200)} ` })).isError, false); // length after trim

  for (const days of [0, 366, "abc", 1.5, "", -1, null, true]) {
    const result = await search({ query: "chip", days });
    assert.deepEqual(result.structuredContent, {
      error: "invalid_days",
      message: "days must be an integer from 1 to 365.",
    });
  }
  for (const kind of ["monthly", "Daily", "", 5, null, true, ["daily"]]) {
    const result = await search({ query: "chip", kind });
    assert.deepEqual(result.structuredContent, {
      error: "invalid_kind",
      message: "kind must be one of: daily, window, weekly.",
    });
  }
  for (const limit of [0, 11, "abc", 1.5, "", -1, null]) {
    const result = await search({ query: "chip", limit });
    assert.deepEqual(result.structuredContent, {
      error: "invalid_limit",
      message: "limit must be an integer from 1 to 10.",
    });
  }
  assert.equal((await search({ query: "chip", limit: 10, days: 365 })).isError, false);
});

test("search_digests: an FTS syntax failure is invalid_query, a D1 failure is -32603", async () => {
  const result = await search(
    { query: "chip" },
    searchEnv({ ftsError: 'D1_ERROR: fts5: syntax error near "x"' }),
  );
  assert.equal(result.isError, true);
  assert.equal(result.structuredContent.error, "invalid_query");
  assert.ok(!result.content[0].text.includes("D1_ERROR"));

  const errors = [];
  const origErr = console.error;
  console.error = (...a) => errors.push(a.join(" "));
  try {
    const env = { ...envWith(), DB: makeDb(SEARCH_ROWS, { fail: true }) };
    const res = await mcp(
      rpc("tools/call", { name: "search_digests", arguments: { query: "chip" } }),
      { env },
    );
    assert.equal(res.status, 200);
    const text = await res.text();
    assert.ok(!text.includes("secret"));
    assert.equal(JSON.parse(text).error.code, -32603);
    assert.equal(JSON.parse(text).error.message, "Internal error");
    // A non-FTS error that merely mentions nothing FTS-like also stays internal.
    const env2 = {
      ...envWith(),
      DB: makeDb(SEARCH_ROWS, { ftsError: "D1_ERROR: no such table: digests" }),
    };
    const res2 = await mcp(
      rpc("tools/call", { name: "search_digests", arguments: { query: "chip" } }),
      { env: env2 },
    );
    assert.equal(JSON.parse(await res2.text()).error.code, -32603);
  } finally {
    console.error = origErr;
  }
  assert.equal(errors.length, 2);
  assert.ok(errors.every((e) => !e.includes("chip") && !e.includes(MCP)));
});

// ── logging ─────────────────────────────────────────────────────────────

test("logs: tools/call carries the tool name and is_error, never arguments or the query", async () => {
  const lines = [];
  const orig = console.log;
  const origErr = console.error;
  console.log = (...a) => lines.push(a.join(" "));
  console.error = () => {};
  try {
    await mcp(rpc("tools/call", { name: "health" }));
    await mcp(rpc("tools/call", { name: "get_window_by_id", arguments: { digest_id: 9999 } }));
    await mcp(rpc("tools/call", { name: "search_digests", arguments: { query: "secretquery42" } }));
    await mcp(
      rpc("tools/call", { name: "list_lane_posts", arguments: { lane: "positions", since_id: 7 } }),
    );
    await mcp(rpc("tools/call", { name: "not-a-tool-sk-12345" })); // arbitrary client string
    await mcp(rpc("tools/call", { name: ["health"] }));
    await mcp(rpc("tools/call", { name: "health" }), {
      env: { ...envWith(), DB: makeDb(ROWS, { fail: true }) },
    });
    await mcp(rpc("ping"));
  } finally {
    console.log = orig;
    console.error = origErr;
  }
  assert.deepEqual(
    lines.map((l) => JSON.parse(l)),
    [
      { event: "mcp", method: "tools/call", status: 200, tool: "health", is_error: false },
      { event: "mcp", method: "tools/call", status: 200, tool: "get_window_by_id", is_error: true },
      { event: "mcp", method: "tools/call", status: 200, tool: "search_digests", is_error: false },
      { event: "mcp", method: "tools/call", status: 200, tool: "list_lane_posts", is_error: false },
      { event: "mcp", method: "tools/call", status: 200 }, // unknown tool: no `tool`
      { event: "mcp", method: "tools/call", status: 200 },
      { event: "mcp", method: "tools/call", status: 200, tool: "health", is_error: true },
      { event: "mcp", method: "ping", status: 200 },
    ],
  );
  for (const l of lines) {
    for (const secret of ["secretquery42", "sk-12345", "9999", MCP, "/mcp/", "http", "positions"]) {
      assert.ok(!l.includes(secret), `${secret} in ${l}`);
    }
  }
});
