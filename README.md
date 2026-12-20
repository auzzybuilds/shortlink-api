# ShortLink API

[![CI](https://github.com/verkstaddev/shortlink-api/actions/workflows/ci.yml/badge.svg)](https://github.com/verkstaddev/shortlink-api/actions/workflows/ci.yml)

A small URL-shortener backend built with FastAPI, PostgreSQL and psycopg 3. Users register, log in, manage short links, redirect visitors and read click statistics. The service includes hashed passwords, hashed bearer tokens, rate limiting, request validation, cursor pagination, a consistent error format, structured JSON logs and a health check.

## What it does

- Account sign-up and login with Argon2id password hashes.
- Opaque bearer tokens (`slk_...`) with a 30-day lifetime. Only a SHA-256 hash of each token is stored.
- Create, list, read, update and delete short links. Links belong to one user.
- Public `GET /{slug}` redirects (`302`) and records a click with referrer and user agent.
- Per-link stats: total clicks, last click time, clicks per day for the last 30 days, and the 10 most recent clicks.
- Cursor pagination on `GET /api/v1/links`.
- Per-IP limits on auth, API (before authentication) and redirect routes, plus a second per-token limit on API routes after the token is verified.
- Request body size limit enforced for both `Content-Length` and streamed/chunked bodies.
- JSON request logs with request IDs, status, duration and client IP. Passwords, tokens and request bodies are never logged.

## API

| Method | Path | Auth | Result |
| --- | --- | --- | --- |
| `GET` | `/healthz` | No | Liveness check, no database query |
| `GET` | `/readyz` | No | Database readiness check, `503` if unavailable |
| `GET` | `/` | No | Service name, version and links |
| `POST` | `/api/v1/auth/register` | No | Create account, return user and token (`201`) |
| `POST` | `/api/v1/auth/login` | No | Verify password, return user and token |
| `POST` | `/api/v1/auth/logout` | Bearer | Revoke the current token (`204`) |
| `GET` | `/api/v1/me` | Bearer | Current user |
| `POST` | `/api/v1/links` | Bearer | Create link (`201`, `Location` header) |
| `GET` | `/api/v1/links?limit=20&cursor=...` | Bearer | Own links, newest first, cursor paginated |
| `GET` | `/api/v1/links/{id}` | Bearer | One own link |
| `PATCH` | `/api/v1/links/{id}` | Bearer | Change `long_url`, `is_active` or `expires_at` |
| `DELETE` | `/api/v1/links/{id}` | Bearer | Delete link and its clicks (`204`) |
| `GET` | `/api/v1/links/{id}/stats` | Bearer | Click totals, daily counts and recent clicks |
| `GET` | `/{slug}` | No | `302` redirect; records click |

Errors use one shape:

```json
{
  "error": {
    "code": "validation_error",
    "message": "Request validation failed.",
    "details": [{"field": "password", "message": "String should have at least 12 characters", "type": "string_too_short"}]
  },
  "request_id": "39d96f5b17fb4a8a"
}
```

Example:

```bash
curl -sS -X POST http://localhost:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"avery@example.com","password":"correct-horse-battery"}'

curl -sS -X POST http://localhost:8000/api/v1/links \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer slk_...' \
  -d '{"long_url":"https://example.com/page","slug":"launch-2026"}'

curl -i http://localhost:8000/launch-2026
```

Interactive OpenAPI docs are at `/docs` while the service is running.

## Architecture in plain words

FastAPI handles HTTP routing, Pydantic validates request bodies and response models. A small middleware wraps every request: it adds a request ID, checks `Content-Length` against the body limit, applies the IP rate limit, catches unexpected errors, adds response headers and writes one JSON log line. An ASGI wrapper counts bytes actually read from the request stream, so chunked bodies that skip `Content-Length` also stop with `413` once they pass the limit.

PostgreSQL stores users, API tokens, links and click rows. `psycopg` uses an async connection pool. SQL migrations are plain `.sql` files in `migrations/`. On startup (or with `python3 -m app.migrate`), the service takes a PostgreSQL advisory lock, checks applied migration checksums and applies any new files in order.

A protected route depends on `get_current_auth`: it reads the bearer token, hashes it and looks for a non-revoked, non-expired row in `api_tokens`. A token only works while its row exists, so logout is an immediate server-side revoke.

A redirect looks up the slug, checks active state and expiry with the database clock, inserts a click row, then returns `302`. Click recording is synchronous, so stats are correct as soon as the redirect returns.

Pagination uses keyset pagination on `(created_at, id)` instead of `OFFSET`. The cursor is base64url JSON containing the last item's timestamp and ID. This stays fast on later pages because the index walks the ordered rows.

Rate limiting uses a sliding window log in process memory. Each auth route has a per-IP bucket, each redirect has a per-IP bucket, and every `/api/` request first passes a per-IP bucket. After a bearer token is verified, `get_current_auth` also checks a bucket keyed by the token hash and returns its headers, so one client cannot use random invalid tokens to get fresh buckets and bypass the limit. Buckets return `RateLimit-Limit`, `RateLimit-Remaining`, `RateLimit-Reset` and, on `429`, `Retry-After`.

## Run locally

### Docker Compose

```bash
cp .env.example .env   # optional; the compose file has defaults
docker compose up --build
```

Open <http://localhost:8000/healthz> or <http://localhost:8000/docs>. Compose starts PostgreSQL 16 and the API, waits for the database health check, then starts the API. Migrations run during API startup.

To stop: `docker compose down`. Add `-v` to remove the database volume.

### Python without Docker

Requires Python 3.12+ and a reachable PostgreSQL database.

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
export DATABASE_URL='postgresql://shortlink:shortlink@localhost:5432/shortlink'
python3 -m app.migrate
uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Configuration comes from environment variables or `.env`:

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql://shortlink:shortlink@localhost:5432/shortlink` | PostgreSQL connection string |
| `PUBLIC_BASE_URL` | `http://localhost:8000` | Prefix for `short_url` in responses |
| `ENVIRONMENT` | `development` | Label logged at startup |
| `LOG_LEVEL` | `INFO` | Application log level |
| `TOKEN_TTL_DAYS` | `30` | Bearer token lifetime (`1`-`365`) |
| `RATE_LIMIT_REQUESTS` | `120` | API requests per verified token per window |
| `API_IP_RATE_LIMIT_REQUESTS` | `600` | API requests per IP per window, checked before authentication |
| `AUTH_RATE_LIMIT_REQUESTS` | `10` | Register/login requests per IP per window |
| `REDIRECT_RATE_LIMIT_REQUESTS` | `600` | Redirects per IP per window |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | Window length in seconds |
| `MAX_BODY_BYTES` | `65536` | Maximum request body bytes, enforced from `Content-Length` and while reading streamed/chunked bodies |
| `TRUST_PROXY_HEADERS` | `false` | Use the rightmost `X-Forwarded-For` address as the client IP. Enable only behind one trusted reverse proxy that appends the observed address |
| `DB_POOL_MIN_SIZE` / `DB_POOL_MAX_SIZE` | `1` / `10` | psycopg pool bounds |

## Tests

The test suite runs against a real PostgreSQL database:

```bash
createdb shortlink_test
TEST_DATABASE_URL='postgresql://postgres:postgres@localhost:5432/shortlink_test' pytest -q
```

Local result on December 17, 2026 (Python 3.12.3, PostgreSQL 16.2): **41 passed in 4.32 s**.

The tests cover:

- Registration, Argon2id hashes in the database, hashed token storage, duplicate email handling, and a concurrency check that `/healthz` stays responsive while a password hash is running in a worker thread.
- Login success and failure, token expiry, logout revocation, missing and malformed auth, and an upgrade of an outdated Argon2id hash after a successful login.
- Validation errors without echoing passwords, malformed JSON, reserved and invalid slugs, bad URLs.
- Cursor pagination across pages, private-route ownership checks, update and delete.
- Redirects, click recording, stats aggregation, disabled, expired, deleted and unknown links.
- Auth, API-IP, verified-token and redirect rate limits, rate-limit headers and sliding-window unit behavior, including regression tests that random unverified bearer tokens cannot bypass the API IP limit, active buckets survive eviction pressure, and `X-Forwarded-For` is ignored unless `TRUST_PROXY_HEADERS` is enabled.
- `404`/`405`/`413` error envelopes, including oversized chunked bodies and a small chunked body that succeeds, readiness `503`, CSP/Permissions-Policy headers, production HSTS, Swagger docs exemption and JSON log formatting.
- Migration idempotency and checksum tracking.

GitHub Actions runs the tests against a PostgreSQL 16 service, runs `python3 -m app.migrate`, and builds the Docker image with `docker build`. It also checks `docker compose config`.

## Load test

`scripts/load_test.py` is an async HTTP load test. It registers a user, creates a link and 25 setup links, runs three scenarios, then checks that the database recorded every link and every redirect click.

```bash
# Server must allow the test volume.
RATE_LIMIT_REQUESTS=1000000 API_IP_RATE_LIMIT_REQUESTS=1000000 \
AUTH_RATE_LIMIT_REQUESTS=1000 REDIRECT_RATE_LIMIT_REQUESTS=1000000 \
LOG_LEVEL=INFO uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log

.venv/bin/python scripts/load_test.py \
  --redirects 2000 --reads 1000 --writes 300 --concurrency 40
```

Measured on December 17, 2026. Both the API and the load client ran on the same shared VM: Linux, 2 vCPU (AMD Ryzen 7 3800X), 4 GB RAM, Python 3.12.3, local PostgreSQL 16.2, loopback HTTP. Rate limits were raised for the test; structured request logging stayed on at `INFO`.

| Scenario | Requests | Concurrency | Failures | Throughput | p50 | p95 | p99 | Max |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Redirect + click insert | 2,000 | 40 | 0 | 292.3 req/s | 88.54 ms | 384.58 ms | 593.11 ms | 1,357.04 ms |
| List links (20 per page) | 1,000 | 40 | 0 | 246.7 req/s | 111.67 ms | 447.46 ms | 684.98 ms | 824.38 ms |
| Create link | 300 | 40 | 0 | 307.5 req/s | 82.49 ms | 344.21 ms | 469.30 ms | 626.84 ms |

Correctness check after the run: expected 326 links, found 326; expected 2,000 clicks, found 2,000.

These are loopback numbers on a small shared two-core VM. The load generator competes with the server for CPU, and latency rises under 40 concurrent clients. Treat these numbers as a reproducible baseline, not a capacity claim.

## Design and security choices

- Passwords use Argon2id at the OWASP minimum settings: 19 MiB memory, 2 iterations, 1 lane. Hashing and verification run in a worker thread (`run_in_threadpool`) so an expensive login or registration does not block the async event loop. Login for an unknown email still runs a dummy hash so it does not return much faster than a wrong password. A successful login also rehashes the stored password when the stored Argon2 parameters are older than the current settings.
- The redirect query uses `SELECT ... FOR KEY SHARE` inside its transaction, so a link cannot be deleted between the lookup and the click insert; the delete waits for the redirect transaction to finish.
- Bearer tokens use 256 bits of randomness from `secrets.token_urlsafe`. The raw token is returned once; the database stores only its SHA-256 hash and never logs it.
- All SQL uses bound parameters. The dynamic `PATCH` statement only inserts column names from a fixed whitelist.
- Login and registration return the same error for wrong password and unknown email.
- Auth and `/me` responses send `Cache-Control: no-store`.
- A uniqueness constraint on `links.slug` is the final guard against a duplicate slug race. Generated slugs retry up to 5 times.
- Migration files are checksummed. Changing an applied migration stops startup; add a new migration instead.
- Responses include `X-Request-ID`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy: camera=(), geolocation=(), microphone=()` and `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'` (except the Swagger UI and ReDoc pages, which load their own assets). `ENVIRONMENT=production` adds `Strict-Transport-Security: max-age=31536000; includeSubDomains`.
- The Docker image runs as an unprivileged user.

## Limits

- **No live URL.** The available deployment accounts and tools did not allow creating a new public service, so this repository is not deployed. Local Docker Compose and local Python run are supported. GitHub Actions builds the Docker image but does not push or deploy it.
- **Docker was not run in the authoring workspace.** The Dockerfile is built in CI; local verification used Python and PostgreSQL directly.
- **Rate limits are per process and in memory.** Restarting clears them, and multiple replicas do not share counters. Each bucket keeps at most 10,000 keys and evicts the least recently used key when full, so under extreme distinct-IP or distinct-token pressure an active bucket can still be dropped. Use a shared store such as Redis before horizontal scaling.
- **Client IP is `request.client.host` by default.** Set `TRUST_PROXY_HEADERS=true` only behind one trusted reverse proxy that appends the address it observed to `X-Forwarded-For`; the rightmost address is used. The service does not parse a chain of several proxies.
- **Token rows are not pruned.** Logout sets `revoked_at` and expired tokens are ignored by auth, but old rows stay in `api_tokens`; there is no cleanup job. Click rows are also kept forever; there is no retention job or rollup, so the `link_clicks` table grows with every redirect.
- **Dev defaults in Compose.** `docker-compose.yml` uses `shortlink`/`shortlink` as the local PostgreSQL credentials and publishes port 5432 for convenience. Change them and remove the host database port for any shared or public host.
- **Click writes are synchronous.** Each redirect waits for a database insert. This keeps stats exact but adds write load and latency to redirects.
- **Stats are simple.** Total clicks are all-time. `clicks_by_day` covers only the last 30 days, and `recent_clicks` returns at most 10 rows. There are no unique-visitor counts, geography, devices or export.
- **No account recovery.** There is no email verification, password reset, email change or account deletion. There is no refresh-token rotation; a login creates another bearer token.
- **Slugs are immutable.** A link's slug cannot be changed after creation, and deleted links and clicks cannot be restored.
- **Link checks are per request.** Expired or inactive links return `410 Gone`; there is no background cleanup job to delete them.
- **No email sending, teams or sharing.** Links are private to one user.
- **The benchmark is one loopback run on a 2-vCPU shared VM** with rate limits raised and the load client on the same machine. It is not a production capacity test.
- **Test warning.** The local pytest run prints one Starlette deprecation warning about `httpx` and `httpx2` from `TestClient`; tests still pass.

## License

MIT. See [LICENSE](LICENSE).
