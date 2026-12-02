-- Adds the lane_posts table to an EXISTING deployed database (the `positions`
-- and `patreon` lanes, read only through the MCP tool list_lane_posts).
-- Fresh installs don't need this file -- schema.sql already includes this
-- table for a brand-new database.
--
-- Apply to the deployed D1 database with:
--   wrangler d1 execute news-digests --remote --file migrations/0011-lane-posts.sql
--
-- A NEW TABLE, not new `kind` values on `digests` -- every site, search, arc,
-- push and /api/v1 query reads `digests`, so these private lanes are hidden
-- from all of them by construction. See schema.sql's own comment on
-- lane_posts for the full contract.
--
-- digests_fts (0005-fts-search.sql) is untouched here -- lane_posts has no
-- FTS index and no body_html column on purpose.
CREATE TABLE IF NOT EXISTS lane_posts (
  id         INTEGER PRIMARY KEY,   -- the runner's digest id (shared id space with digests.id, never reused)
  lane       TEXT NOT NULL,         -- 'positions' | 'patreon'
  created_at TEXT NOT NULL,         -- UTC ISO-8601 text, same convention as digests.created_at
  item_count INTEGER NOT NULL,
  body_md    TEXT NOT NULL,
  source_url TEXT                   -- optional link to the original post (patreon); NULL otherwise
);
CREATE INDEX IF NOT EXISTS idx_lane_posts_lane_created ON lane_posts(lane, created_at DESC);
