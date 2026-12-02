import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { loadWorker, fetchWithCtx, makeEnv, ORIGIN, INGEST_KEY, FROZEN_NOW } from "./env.mjs";
import { VALID_INGEST_PAYLOAD } from "./fixtures.mjs";

assert.ok(FROZEN_NOW);

const VALID_LANE = {
  lane: "positions",
  created_at: "2026-08-25T20:00:00Z",
  item_count: 3,
  body_md: "Body 12",
};

// Records every prepared statement and its bound values; never reads anything.
function laneDb({ fail = false } = {}) {
  const calls = [];
  return {
    calls,
    prepare(sql) {
      let args = [];
      const stmt = {
        bind(...a) {
          args = a;
          return stmt;
        },
        async run() {
          if (fail) throw new Error("D1 secret internals");
          calls.push({ sql, args });
          return { meta: { changes: 1 } };
        },
      };
      return stmt;
    },
  };
}

async function put(path, body, { key = INGEST_KEY, method = "PUT", env } = {}) {
  const worker = await loadWorker();
  const headers = { "content-type": "application/json" };
  if (key !== null) headers["x-ingest-key"] = key;
  const init = { method, headers };
  if (method !== "GET") init.body = typeof body === "string" ? body : JSON.stringify(body);
  return fetchWithCtx(
    worker,
    new Request(`${ORIGIN}${path}`, init),
    env ?? { INGEST_KEY, DB: laneDb() },
  );
}

test("lane ingest: missing, wrong or unconfigured key is 401 and writes nothing", async () => {
  for (const [key, ingestKey] of [
    [null, INGEST_KEY],
    ["", INGEST_KEY],
    ["wrong-key", INGEST_KEY],
    [INGEST_KEY, undefined], // INGEST_KEY secret unset: fail closed
    ["", ""],
  ]) {
    const db = laneDb();
    const res = await put("/ingest/lane/12", VALID_LANE, {
      key,
      env: { INGEST_KEY: ingestKey, DB: db },
    });
    assert.equal(res.status, 401, String(key));
    assert.deepEqual(await res.json(), { error: "unauthorized" });
    assert.equal(db.calls.length, 0);
  }
});

test("lane ingest: non-PUT is the uniform 404", async () => {
  for (const method of ["GET", "POST", "DELETE"]) {
    const res = await put("/ingest/lane/12", VALID_LANE, { method });
    assert.equal(res.status, 404, method);
    assert.equal(await res.text(), "Not Found");
  }
});

test("lane ingest: each validation failure is a 400 and writes nothing", async () => {
  const long = "https://example.com/" + "a".repeat(2040);
  const cases = [
    ["lane missing", { ...VALID_LANE, lane: undefined }],
    ["lane unknown", { ...VALID_LANE, lane: "daily" }],
    ["lane wrong case", { ...VALID_LANE, lane: "Positions" }],
    ["created_at bad", { ...VALID_LANE, created_at: "not-a-date" }],
    ["created_at missing", { ...VALID_LANE, created_at: undefined }],
    ["item_count negative", { ...VALID_LANE, item_count: -1 }],
    ["item_count fractional", { ...VALID_LANE, item_count: 1.5 }],
    ["item_count string", { ...VALID_LANE, item_count: "3" }],
    ["body_md empty", { ...VALID_LANE, body_md: "" }],
    ["body_md missing", { ...VALID_LANE, body_md: undefined }],
    ["body_md too big", { ...VALID_LANE, body_md: "x".repeat(2 * 1024 * 1024 + 1) }],
    ["source_url http", { ...VALID_LANE, source_url: "http://example.com/p" }],
    ["source_url not a string", { ...VALID_LANE, source_url: 5 }],
    ["source_url too long", { ...VALID_LANE, source_url: long }],
    ["source_url empty", { ...VALID_LANE, source_url: "" }],
    ["array body", [VALID_LANE]],
    ["null body", null],
  ];
  for (const [name, payload] of cases) {
    const db = laneDb();
    const res = await put("/ingest/lane/12", payload, { env: { INGEST_KEY, DB: db } });
    assert.equal(res.status, 400, name);
    assert.equal(db.calls.length, 0, name);
  }
  const bad = await put("/ingest/lane/12", "{nope");
  assert.equal(bad.status, 400);
});

test("lane ingest: success binds the expected values; source_url optional", async () => {
  let db = laneDb();
  let res = await put("/ingest/lane/12", VALID_LANE, { env: { INGEST_KEY, DB: db } });
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true });
  assert.equal(db.calls.length, 1);
  assert.deepEqual(db.calls[0].args, [12, "positions", "2026-08-25T20:00:00Z", 3, "Body 12", null]);

  db = laneDb();
  const payload = {
    ...VALID_LANE,
    lane: "patreon",
    item_count: 0,
    source_url: "https://patreon.example/posts/1",
  };
  res = await put("/ingest/lane/13", payload, { env: { INGEST_KEY, DB: db } });
  assert.equal(res.status, 200);
  assert.deepEqual(db.calls[0].args, [
    13,
    "patreon",
    "2026-08-25T20:00:00Z",
    0,
    "Body 12",
    "https://patreon.example/posts/1",
  ]);

  // explicit null is the same as absent
  db = laneDb();
  await put(
    "/ingest/lane/14",
    { ...VALID_LANE, source_url: null },
    { env: { INGEST_KEY, DB: db } },
  );
  assert.equal(db.calls[0].args[5], null);
});

test("lane ingest: re-ingest is an upsert of every column, into lane_posts only", async () => {
  const db = laneDb();
  await put("/ingest/lane/12", VALID_LANE, { env: { INGEST_KEY, DB: db } });
  const { sql } = db.calls[0];
  assert.match(sql, /INSERT INTO lane_posts/);
  assert.match(sql, /ON CONFLICT\(id\) DO UPDATE SET/);
  for (const col of ["lane", "created_at", "item_count", "body_md", "source_url"]) {
    assert.match(sql, new RegExp(`${col}\\s+= excluded\\.${col}`));
  }
  assert.ok(!/INTO digests/.test(sql));
});

test("lane ingest: a D1 failure is a generic 500, and no push is attempted", async () => {
  const res = await put("/ingest/lane/12", VALID_LANE, {
    env: { INGEST_KEY, DB: laneDb({ fail: true }) },
  });
  assert.equal(res.status, 500);
  const text = await res.text();
  assert.ok(!text.includes("secret"));
});

test("routes: /ingest/:id still reaches the digest handler; the two cannot shadow", async () => {
  const worker = await loadWorker();
  const writes = [];
  const res = await fetchWithCtx(
    worker,
    new Request(`${ORIGIN}/ingest/300`, {
      method: "PUT",
      headers: { "x-ingest-key": INGEST_KEY, "content-type": "application/json" },
      body: JSON.stringify(VALID_INGEST_PAYLOAD),
    }),
    makeEnv({ writes }),
  );
  assert.equal(res.status, 200);
  assert.equal(writes[0].table, "digests");

  // A lane payload on the digest route fails the DIGEST validator...
  const laneOnDigest = await put("/ingest/300", VALID_LANE, { env: makeEnv() });
  assert.equal(laneOnDigest.status, 400);
  // ...and a digest payload on the lane route fails the LANE validator.
  const digestOnLane = await put("/ingest/lane/300", VALID_INGEST_PAYLOAD);
  assert.equal(digestOnLane.status, 400);
  // Malformed lane ids do not match the lane route at all.
  for (const path of ["/ingest/lane/", "/ingest/lane/abc", "/ingest/lane/1/2"]) {
    assert.equal((await put(path, VALID_LANE)).status, 404, path);
  }
});

test("isolation: only the lane module (and worker.js routing) names lane_posts", () => {
  const root = new URL("../", import.meta.url);
  const files = ["worker.js", ...readdirSync(new URL("src/", root)).map((f) => `src/${f}`)];
  const allowed = new Set(["worker.js", "src/lanes.js"]);
  // The MCP tool is named list_lane_posts; only the bare table name counts.
  const table = /(?<!list_)lane_posts/;
  const offenders = files.filter(
    (f) => !allowed.has(f) && table.test(readFileSync(new URL(f, root), "utf8")),
  );
  assert.deepEqual(offenders, []);
  assert.ok(readFileSync(new URL("src/lanes.js", root), "utf8").includes("lane_posts"));
});
