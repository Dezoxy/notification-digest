# Klub notification trigger

The receiver is disabled. Resuming requires a new D1 database and mail
subdomain. The Azure job stays manual-only even when other jobs are scheduled.

When configured, an iCloud Mail rule forwards Circle notifications to a dedicated
Cloudflare Email Routing address. This Worker records a wake-up marker in its
own D1 database. The staged Azure client can check the marker without a member login.

## Configuration

1. Create a dedicated D1 database with [EU jurisdiction](https://developers.cloudflare.com/d1/configuration/data-location/).
   This covers the database. Cloudflare may process forwarded email outside the EU.
   From this directory, copy `wrangler.example.toml` to ignored `wrangler.toml`
   and fill in the D1 ID.
2. Run `wrangler d1 migrations apply CLUB_TRIGGER_DB --remote`, then
   `wrangler deploy`. Set `CLUB_TRIGGER_TOKEN` with `wrangler secret put`.
   Use the same random token (32 random bytes, unpadded base64url) in Azure
   Key Vault. The runner identity is shared across jobs. Limit environment
   injection to the Patreon job. Keep addresses, identifiers and secrets
   outside the public repository.
3. Set up Cloudflare Email Routing on a dedicated subdomain. Keep the main
   mailbox MX and any existing routes intact. Set `CLUB_TRIGGER_RECIPIENT`
   to the exact new recipient and `CLUB_FORWARDER_DOMAIN` to the expected
   iCloud envelope sender domain. Redeploy after filling the two settings.
4. In [iCloud Mail Rules](https://support.apple.com/en-mide/guide/icloud/mm6b1a3960/icloud),
   select **is from** and `no-reply@notification.circle.so`, then **Forward to**
   the dedicated recipient. This includes other communities using the same
   sender. Keep the original in iCloud.
5. The Worker ignores Apple verification messages. For initial verification,
   temporarily deliver only that recipient to an approved owner mailbox.
   Restore the exact recipient route to the Worker **before saving the rule**
   to prevent a forwarding loop. Verify the saved sender and destination.

## Verification before activation

Check the first genuine Circle notification forwarded by the iCloud rule. Verify the
exact Circle From address and compare Cloudflare's own authentication verdict
with the actual forwarded envelope domain in a private operator view. Record
only whether the recipient, Circle From, aligned DMARC, forwarded envelope
domain, SPF and Message-ID checks pass. Use the authenticated `GET /pending`
counter to confirm that the delivery created a marker. Keep raw header values,
subjects, article content, redirect links and mailbox addresses out of logs,
fixtures and public notes.

Acceptance requires Cloudflare's first `Authentication-Results` to show a
DMARC pass aligned with `notification.circle.so` and an SPF pass for the
configured forwarded SMTP envelope domain. The RFC From address must be
`no-reply@notification.circle.so`, and the envelope recipient must match
the configured route. The Worker reads the first ordered authentication field
from the bounded raw header section, following [Cloudflare's guidance for mail
received directly by its MX](https://developers.cloudflare.com/email-service/api/route-emails/email-handler/#verify-authentication-results-headers).
SPF checks the MAIL FROM result separately from HELO. Subjects are arbitrary.
The checks authenticate domains and the dedicated recipient. iCloud SPF cannot
establish which iCloud account did the forwarding. A marker only prompts a
normal read of the owner's own Klub feed.

Forwarding can break DKIM and DMARC or change the reported envelope domain.
The Worker ignores a message that fails verification. If the test fails, keep
the job's periodic fallback and investigate the forwarding path before opting
in. The Worker does not inspect the body, follow links, store raw mail or send
outbound email.

## HTTP contract

Both routes use HTTPS and require `Authorization: Bearer <secret>`.

- `GET /pending` returns JSON with `generation` and `acknowledged`, initially
  zero. Work is pending when `generation > acknowledged`.
- `POST /ack` accepts `Content-Type: application/json` with
  `{"generation": 12}` and returns 204. A stale ACK cannot clear newer work.
  An ACK above the current counter has no effect. The runner should acknowledge
  the generation it saw only after successful processing.

Each newly accepted Message-ID increments the counter. Repeat IDs are
represented by SHA-256 fingerprints for up to 14 days while retained within
the newest 4,096 fingerprints. Cleanup runs on the next verified message.
One outstanding marker can represent multiple notifications, so mail volume
does not determine the number of browser runs.

## Offline tests

Run `node --test workers/club-inbound/test/*.test.mjs` from the repository root
with Node 26, the version used by CI. The CI job needs no secrets or dependencies.
The tests use Node's built-in SQLite with the actual migration and synthetic
email headers. They make no network calls.
