# Security

Amoeba holds two very different kinds of secret, and the distinction decides
where each one lives.

**Operator secrets** are set once by whoever stands up an instance. They live in
the environment and never in the database.

**Tenant credentials** belong to a business using that instance — its Stripe key,
its Gmail authorisation. They are entered through the UI by the people they
belong to, and stored encrypted.

The rule: *if it is per-business it belongs in the UI, encrypted. If it is
per-deployment it belongs in the environment.*

---

## Operator secrets

Both are required in production. `Settings` refuses to start without them
(`backend/src/amoeba_api/core/config.py`), which is deliberate — a service that
boots without them is a service running with a hole in it.

### `AMOEBA_TOKEN_ENCRYPTION_KEY`

The pgcrypto passphrase protecting every credential Amoeba stores on a user's
behalf. `backend/src/amoeba_api/services/secrets.py` is the only sanctioned path
to it, and it keeps an allowlist of the columns it will decrypt so that adding
one is a deliberate edit there rather than an incidental consequence of writing
a query somewhere else. Today that allowlist is:

| Column | What it opens |
|---|---|
| `gmail_connections.refresh_token_encrypted` | Durable Gmail access — reading *and sending* mail |
| `gmail_connections.access_token_encrypted` | Short-lived Gmail token |
| `stripe_connections.api_key_encrypted` | A Stripe key; a full `sk_` key can move money |

**It cannot be moved into the UI.** It is the key that encrypts the database, so
storing it beside the data it protects would protect nothing. The property it
buys is that a database dump on its own is not a working set of credentials —
the rows are there, and inert. That property is the entire reason the key is
inconvenient, and it is worth the inconvenience.

Any text works; it is passed to `pgp_sym_encrypt(..., 'cipher-algo=aes256')` and
pgcrypto derives the key from it. No length is enforced, so choose your own
floor — a weak passphrase is the difference between a stolen dump being inert
and being crackable offline.

Use the same value everywhere the app runs. Changing it strands existing
ciphertext. To change it deliberately:

```bash
amoeba-api rotate-token-encryption-key --new-key "<new key>"
```

That re-encrypts every column above in one transaction, so a rotation cannot
half-succeed and leave the database needing two different keys to open.

### `AMOEBA_GOOGLE_SCHEDULER_TOKEN`

A shared secret authenticating machine callers — Cloud Scheduler, cron — on the
endpoints no human hits: `/v1/connectors/gmail/scan-all`, `renew-watches`, and
`send-reminders`. It is also the fallback credential for the Gmail Pub/Sub
webhook when `AMOEBA_GOOGLE_PUBSUB_AUDIENCE` is not configured.

Despite the name it is not a Google credential. It is simply the value the
scheduler presents.

When it is unset, those endpoints fail closed with `503` rather than treating an
empty secret as an expected value. That is not defensive styling: an earlier
implementation compared the whole header against `f"Bearer {secret}"`, so with
the secret unset the expected header was the literal `"Bearer "` — which any
caller could send. Production now refuses to boot without a value of at least 32
characters.

Comparison is constant-time (`hmac.compare_digest`).

---

## Tenant credentials

The Stripe connection (`backend/src/amoeba_api/services/stripe_connection.py`)
is the reference implementation. Three properties are worth copying:

**Verified before stored.** The key is checked against Stripe before anything is
written, so a key that does not work is rejected while the person can still fix
it, and a rejected attempt leaves no trace of the credential behind.

**Encrypted at rest, and never returned.** The status projection does not select
the encrypted column at all, so a response model that forgot to exclude a field
could not leak it. Only the last four characters are ever shown.

**What it can do is reported, not assumed.** Stripe's key prefixes state whether
a key is restricted or full and whether it is test or live, and the permissions
of a restricted key are established by actually reading each endpoint. The UI
says plainly whether the connected key can move money.

Disconnecting destroys the stored key rather than flagging the row, because
"disconnected" should mean the secret is gone.

---

## Things that look like bugs and are not

**`core/errors.py` omits `exc_info` when logging unhandled errors.** This is
load-bearing. SQLAlchemy and asyncpg embed statement parameters — and the
database connection string, password included — in their exception text. Adding
`exc_info` would write live credentials into the logs. It has already earned its
keep: a live Stripe secret key hit a SQL error and never reached a log line.

**Writes are refused by permission, not by environment.** `require_permission`
checks membership → role → permission for the business being written to. A role
with no permissions attached grants nothing, so a freshly created business is
not writable until someone provisions it.

---

## Reporting a vulnerability

Open a private security advisory on the repository, or email the maintainer
directly. Please do not open a public issue for anything exploitable.

If you find a credential committed to the repository history, treat it as live
and report it the same way — rotation is the fix, and it needs to happen before
the report becomes public.
