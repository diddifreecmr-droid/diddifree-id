# Architecture — diddifree-auth

> Inside view of this module. Read this before touching code.
> Last checked against code: 2026-12-14 (OTP send cooldown ladder); 2026-12-12 (ticket 572: comms phone route); 2026-12-02 (ticket 195: shared_kernel split); 2026-11-24 (commit 13053f1); 2026-11-25 profile `created_at` added (ticket 029, `application/payloads.py`, `UserProfile`). Anything not checked is marked "not verified".

## 1. Purpose
DiddiFreeID is the central identity service of DiddiFree (GitHub repo `diddifree-id`, local folder `diddifree-auth`). It owns user accounts, OTP login, sessions (refresh tokens), the global profile, role and status, the "Pro" capability projection, and the registry of service clients. It signs every user and service JWT (RS256) and publishes the public keys as JWKS.
It does NOT decide business permissions of other modules (each module checks `aud`/`scope` itself), does NOT store business data (rides, payments, files, loyalty points), and does NOT call any other DiddiFree module.

## 2. Stack
- Language: Python >= 3.11 (`pyproject.toml`).
- Framework: FastAPI + uvicorn, one process, one module (`identity_app/main.py`).
- Database: PostgreSQL 16 (`postgres:16-alpine`, no PostGIS), SQLAlchemy 2 async + asyncpg. psycopg is used by scripts.
- Migrations: Alembic (`alembic/`), run at container start (compose `command`).
- Redis 7: profile cache, OTP rate limits, review-login locks, worker heartbeat, and the event stream `identity.events`.
- JWT: PyJWT with `cryptography` (RS256). Passwords: argon2-cffi (no route uses passwords today, see `README.md`).
- HTTP client: httpx (only for OTP providers).
- Observability: OpenTelemetry OTLP HTTP traces, `prometheus-client` on `/metrics`, JSON logs (`identity_app/core/tracing.py`, `metrics.py`, `logging.py`).
- Tooling: pip/setuptools (`pip install -e ".[dev]"`), ruff, pytest + pytest-asyncio. No lock file and no CI workflow in the repo.

## 3. Layout
| Path | What lives there |
|---|---|
| `identity_app/main.py` | App creation, request-id/metrics middleware, CORS, error handlers, router mounts, `/health*`, `/metrics`. |
| `identity_app/core/` | Settings, DB session, Redis, RSA key ring (`keys.py`), hashing (`security.py`), auth dependencies (`auth_deps.py`), DI wiring (`deps.py`), lifespan, errors, logging, metrics, tracing, worker health. |
| `identity_app/modules/identity/presentation/` | Routers (`auth`, `users`, `pro`, `admin`, `jwks`, `reporting`, `support`) and Pydantic schemas. |
| `identity_app/modules/identity/application/commands/` | Write use cases (register, OTP request/verify, refresh, logout, role, status, KYC, capabilities, service token, account deletion, review account, contact link). |
| `identity_app/modules/identity/application/queries/` | Read use cases (profile, user list, JWKS, capabilities, identity summary, support context). |
| `identity_app/modules/identity/domain/` | Entities and enums (`entities.py`), ports (`interfaces.py`), events (`events/user_events.py`), service client, capabilities, OTP delivery types. |
| `identity_app/modules/identity/infra/` | SQLAlchemy models, read/write repositories, `token_service.py`, profile cache, rate limiter, OTP router and provider adapters (SMTP, WhatsApp, Yellika, Senndo, Telegram, logging). |
| `identity_app/shared_kernel/events/contracts.py` (pure), `shared_kernel/infra/events/publisher.py`, `shared_kernel/infra/events/consumer.py` | Stream name and retention + `EventPublisher` / `NullEventPublisher` (pure); Redis Streams publisher `RedisEventPublisher`; consumer helper meant to be copied by other modules. Standard section 9, rule 15. |
| `identity_app/shared_kernel/contracts/identity_provider.py` (pure), `shared_kernel/infra/identity_provider.py` | Port, errors and `VerifiedIdentity` (pure); reference JWKS verifier `JwksIdentityVerifier` for consumers (httpx + PyJWT). Rule 14: `shared_kernel/` outside `infra/` imports no technology (checked by the architecture test). |
| `alembic/versions/` | 12 migration files (2026-07-29 to 2026-11-02). |
| `scripts/` | Operator tools: `generate_keys.py`, `create_admin.py`, `create_service_client.py`, `provision_diddimap_clients.py`, `issue_service_token.py`, `create_review_account.py`, `purge_deleted_accounts.py`, `worker_healthcheck.py`, `migrate_from_diddigo.py`. |
| `docs/`, root `*.md` | Contracts and runbooks: `SERVICE_TOKEN_CONTRACT.md`, `ADR-0003-S2S-AUTH.md`, `DiddiFreeID_Contrat_API.md`, `docs/DIDDISUPPORT_CONTEXT_CONTRACT.md`, `docs/SERVICE_TOKEN_RUNBOOK.md`, `docs/OBSERVABILITY*.md`. |
| `observability/` | Observability manifest `diddifree-id.observability.v1.yaml` (not read). |
| `tests/` | 24 test files; they need a real Postgres and Redis (`tests/conftest.py`). |
| `keys/` | Local RSA key files. Git-ignored. Never open, print or commit. |
| `Dockerfile`, `docker-compose.yml`, `docker-compose.portainer.yml`, `docker/postgres-init.sql` | Build and deployment. |

## 4. Layers and rules
`presentation/` (routers, schemas) → `application/` (commands and queries) → `domain/` (entities, ports, events) ← `infra/` (repositories, token service, adapters).
- "Light CQRS": commands get write repositories, queries get read repositories and the cache. The wiring in `identity_app/core/deps.py` enforces this by what it hands out. Add new wiring there, not in routers.
- `domain/` must not import anything else. `tests/test_cqrs_boundaries.py` checks the import graph (docstring read; assertions not read).
- Routers never build a repository or a command themselves; they use `Depends` factories from `core/deps.py` and auth dependencies from `core/auth_deps.py`.
- Business errors are `ApiError(status_code, code, message, details)` (`core/errors.py`). The body is always `{"error": {"code", "message", "details"}}`. Validation errors are re-shaped to the same envelope with code `VALIDATION_ERROR` (`main.py`).
- `TokenService` is built once in `core/lifespan.py` and stored on `app.state.tokens`. Redis is on `app.state.redis`.
- **Rules are checked automatically (ticket 154, standard section 9).** `ruff check .` (config in `pyproject.toml`: banned imports `TID251`, `C901` max 15, `E722`, `T20`, `ERA001`, `F401`) and `tests/architecture/test_architecture.py` (domain imports no technology, application does not import infra, settings read only by `core/`, `infra/`, `presentation/`, `main.py`, no file over 800 lines). Both are static and need no Postgres or Redis. Existing violations are frozen in `per-file-ignores` (comment `baseline`) and `tests/architecture_baseline.txt`; a new violation fails, and a fixed one must be removed from the baseline. Use cases never read `settings` (ticket 192): `core/deps.py` builds plain values (`application/policies.py`: `OtpPolicy`, `ReviewOtpPolicy`, or single arguments) and passes them in; the settings baseline is empty. Use cases also reach Redis limiters, the summary repository and the token service only through Protocols in `domain/interfaces.py` (`OtpRateLimiter`, `ReviewOtpRateLimiter`, `IdentitySummaryRepository`, `TokenIssuer`; tickets 193-194); `hash_refresh_token` lives in `core/security.py`. The application→infra and settings baselines are empty; the ruff baseline is empty too (ticket 195).
- Known exceptions to the layering: application commands import `infra/token_service.py` and `infra/rate_limiter.py` directly (`verify_otp.py`, `request_otp.py`, `issue_service_token.py`).
- `core/deps.py` and `core/auth_deps.py` must NOT use `from __future__ import annotations` (FastAPI then mis-reads `Request`; comment in `deps.py`).

## 5. Main flows
1. **Register and ask for a code** — `POST /identity/v1/auth/register` → `RegisterUser` (`application/commands/register_user.py`). Then `POST /auth/otp/request` → `RequestOtp` (`request_otp.py`): IP limit, then the identifier is reserved before anything is sent (`application/otp_send_slot.py`, `infra/rate_limiter.py`; waits 60 s, 2 min, 5 min, 1 h, 24 h, reset by a correct code) → 6-digit code, stored as HMAC hash (`core/security.py`) in `identity.otp_codes` → commit → `OtpSenderRouter.send` (`infra/otp_router.py`) picks the adapter. An unknown identifier gets the same `200` answer and no code (anti-enumeration).
2. **Verify the code and log in** — `POST /auth/otp/verify` → `VerifyOtp` (`verify_otp.py`): expiry check → hash compare → attempt counter (code burned after `OTP_MAX_ATTEMPTS`) → consume code → first verification moves the account to `active` (or `pending_kyc`) → new refresh token row → commit → `TokenService.issue_access_token` (`infra/token_service.py`) → publishes `user.registered` only the first time. Review accounts take a separate static-code branch (`_verify_review_code`).
3. **Refresh and logout** — `POST /auth/refresh` → `RefreshAccessToken` (`refresh_token.py`): rotates the opaque refresh token and issues a new access token. Re-use of an already rotated token revokes all sessions of the user (`README.md`; code not read line by line). `POST /auth/logout` → `Logout` (`logout.py`).
4. **Service token (S2S)** — `POST /auth/service/token` (form body, header `X-Client-ID` must equal `client_id`) in `presentation/auth_router.py` → `IssueServiceToken` (`issue_service_token.py`): loads the client from `identity.service_clients` (`infra/service_client_repository.py`), compares the SHA-256 of the secret, checks active/revoked/expired, checks the audience and scopes against the client's allowed lists → `TokenService.issue_service_token`.
5. **JWKS** — `GET /.well-known/jwks.json` and `GET /identity/v1/.well-known/jwks.json` (`presentation/jwks_router.py`, mounted twice in `main.py`) → `GetJwks` → `KeyRing.jwks()` (`core/keys.py`). Response has `Cache-Control: public, max-age=3600`.
6. **Checking a caller** — `core/auth_deps.py`: `get_claims` → `TokenService.decode_access_token` (key picked by `kid`, issuer checked, `aud` not checked) → `get_current_user_id` (user routes), `require_admin` (re-reads the user from the DB), or a service gate (`require_service_or_admin`, `require_capability_service`, `require_pilotage_reporting`, `require_support_context_reader`, `require_backoffice_*`) that calls `decode_service_token` with audience `JWT_ISSUER` and one required scope.
7. **Events and account purge** — commands call `RedisEventPublisher.publish` (`shared_kernel/infra/events/publisher.py`) after their commit; a publish failure is logged and swallowed. The `account-purger` container runs `scripts/purge_deleted_accounts.py` every hour and publishes `user.deleted` (`docker-compose.portainer.yml`).

## 6. Data
- One PostgreSQL database (`diddi_free_id`), owned only by this repo. One schema: `identity` (`alembic/env.py`, `INCLUDE_SCHEMAS`).
- Tables (from `__tablename__` in `infra/models.py`): `users`, `otp_codes`, `contact_link_challenges`, `refresh_tokens`, `user_activity_daily`, `user_role_history`, `user_status_history`, `user_review_account_history`, `service_clients`, `user_capabilities`.
- Migrations: `alembic/versions/`. The DB URL comes from `DATABASE_URL` (settings), not from `alembic.ini`. The first migration creates the schema itself; `docker/postgres-init.sql` is mounted only by the dev compose.
- Secrets at rest: OTP codes as HMAC-SHA256 with the pepper `OTP_HASH_PEPPER`; refresh tokens as SHA-256; service client secrets as SHA-256 (`secret_hash`). Raw values are never stored.
- Redis: profile cache `identity:profile:<user_id>` (TTL 300 s, `infra/cache.py`), OTP limits (`identity:otp:ip:<ip>` and identifier keys in `infra/rate_limiter.py`), review-login failure/lock keys, worker heartbeat (`core/worker_health.py`), stream `identity.events` (capped at about 100 000 entries).
- Signing keys are files, not DB rows: `JWT_PRIVATE_KEY_PATH`, `JWT_PUBLIC_KEY_PATH`, optional `JWT_PREVIOUS_PUBLIC_KEY_PATH` + `JWT_PREVIOUS_KID`. In the Portainer stack they live in the Docker volume `jwtkeys`.
- User ids were kept from DiddiGo by `scripts/migrate_from_diddigo.py` (one-shot script; whether it was run is not verified).

## 7. Run and test
From the repo root. Commands are taken from `README.md`, `docker-compose.yml` and `tests/conftest.py`. They were not executed during this check.

```bash
pip install -e ".[dev]"
docker compose up -d db redis          # Postgres on host port 15438, Redis on 16391
python scripts/generate_keys.py        # dev RSA pair into keys/ (never commit)
cp .env.example .env
alembic upgrade head
uvicorn identity_app.main:app --reload # docs on http://localhost:8000/docs

pytest                                 # needs Postgres on 15438, Redis on 16391, keys in keys/
ruff check .
```
- Tests create a `diddi_free_id_test` database and build it with Alembic, so migrations are tested on each run (`tests/conftest.py`).
- First admin: `python scripts/create_admin.py ...` from the backend console, never over HTTP (`README.md`).
- Local branch is `main`. `ECOSYSTEM_MAP.md` says the GitHub default is `dev` and the Portainer stack `diddi-auth` deploys `main` with `docker-compose.portainer.yml`.

**Request correlation (ticket 177, standard section 10, P1-P6).** P1 incoming + P2 context: `RequestObservabilityMiddleware` in `main.py` and `core/logging.py` (`new_request_id`, ContextVar). P3 logs: `core/logging.py` (`JsonFormatter`). P4 outgoing: every httpx client is built with `core/http_client.py` `correlated_async_client` (adds `X-Request-ID` on every call, outside providers included; one place for a future allow-list); `traceparent` comes from the httpx instrumentation when tracing is on. P5 events: `shared_kernel/infra/events/publisher.py` writes `request_id` + `traceparent`; `core/tracing.py` `consume_event_trace_context` restores both. P6 tracing: `core/tracing.py`, off unless `OTEL_ENABLED=true`; `configure_tracing(app)` is called from `main.py` **before the app starts** (inside the lifespan the FastAPI instrumentation produced no spans); span URLs are cleaned (`clean_url`: Telegram bot token, query string). Business code (`domain/`, `application/`) never imports any of this (architecture test).

## 8. Critical zones — ask before editing (proposed — human to confirm)
| Path | Why it is critical | What breaks if changed wrongly |
|---|---|---|
| `identity_app/core/keys.py`, `scripts/generate_keys.py`, `keys/` | Loads the RSA private key and builds the JWKS document. | Every token in the ecosystem stops verifying, or key material leaks. |
| `identity_app/modules/identity/infra/token_service.py` | Signs and verifies user and service JWTs; defines claim names (`sub`, `role`, `status`, `is_review_account`, `client_id`, `service`, `token_type`, `aud`, `scope`, `iss`, `kid`). `TokenService` is a god node (46 edges). | All consumers reject tokens, or forged/over-scoped tokens pass. |
| `identity_app/core/auth_deps.py` | All caller checks: user, admin, service scopes, `X-Client-ID` match, legacy `X-Service-Key`. | Unauthorised access to profiles, roles, capabilities; or every S2S caller gets 401/403. |
| `identity_app/modules/identity/application/commands/issue_service_token.py`, `infra/service_client_repository.py`, `scripts/create_service_client.py`, `scripts/provision_diddimap_clients.py` | Client-credentials grant and the registry of clients, audiences and scopes. | No module can call another module; or a client gets scopes it should not have. |
| `identity_app/core/security.py`, `application/commands/request_otp.py`, `verify_otp.py`, `refresh_token.py`, `logout.py`, `infra/rate_limiter.py` | OTP hashing, attempt limits, review static-code login, session creation and rotation. | Nobody can log in, or OTP brute force / session replay becomes possible. |
| `identity_app/main.py`, `identity_app/modules/identity/presentation/jwks_router.py` | Router mounts and prefixes, JWKS double mount, health and metrics endpoints. | JWKS URL or API paths change for every consumer; probes and scraping fail. |
| `identity_app/modules/identity/presentation/schemas.py`, `application/payloads.py`, `identity_app/core/errors.py` | Public request/response shapes and the error envelope. `ApiError` is the top god node (93 edges). | The mobile app, DiddiAdmin and every backend parse these. |
| `identity_app/modules/identity/domain/entities.py` | `User`, `UserRole`, `UserStatus` (god nodes) and the allowed status transitions. Role and status strings travel in JWT claims. | Other modules gate access on these exact strings. |
| `identity_app/modules/identity/domain/events/user_events.py`, `identity_app/shared_kernel/events/contracts.py`, `shared_kernel/infra/events/publisher.py` | Event names, payload fields, stream name `identity.events`. | Subscribers miss or misread events. |
| `alembic/versions/`, `alembic/env.py`, `identity_app/modules/identity/infra/models.py` | Schema history. Migrations run automatically at container start. | A bad migration blocks startup or damages the only user database. |
| `identity_app/core/settings.py` | All env var names and defaults (issuer, kid, lifetimes, OTP, legacy keys). | Renaming a field silently drops a deployed variable; changing `jwt_issuer` breaks `iss` and the expected service audience. |
| `Dockerfile`, `docker-compose.portainer.yml`, `docker-compose.yml` | Build, key generation at first boot, migrations at boot, volume `jwtkeys`, env passthrough. | Staging deployment fails; losing the `jwtkeys` volume invalidates every issued token. |

An agent must NOT edit these without `critical_approved: yes` in the ticket (see `coord/PROTOCOL.md`).

## 9. Known debt and traps
- **Legacy service auth is still open.** `require_service_or_admin` accepts `X-Service-Key` (list in `SERVICE_API_KEYS`) and also a `role=service` token without `token_type=service` (made by hand with `scripts/issue_service_token.py`). That second kind skips the scope, audience and `X-Client-ID` checks. This is intentional for the migration window (`ADR-0003-S2S-AUTH.md`), not a bug to "fix" silently.
- **User tokens have no `aud`.** `decode_access_token` runs with `verify_aud: False`. Only service tokens carry `aud`.
- **Audience of this service = issuer.** Service gates expect `aud == settings.jwt_issuer` (`diddifree-id`). `JWT_ISSUER` is used for both.
- **Key ring is cached for the process** (`lru_cache` in `core/keys.py`). Rotation = config change + restart. A half-set rotation (`JWT_PREVIOUS_*`) stops startup.
- **`kid` defaults differ**: `dev-2026-07-01` in settings, `diddifree-initial` in `docker-compose.portainer.yml`.
- **Router prefixes are not uniform.** The support and comms routers are mounted at the root (`/internal/v1/support/...`, `/internal/v1/comms/...`). The reporting router is under the API prefix (`/identity/v1/internal/pilotage/identity-summary`). `API_PREFIX` can change the prefix.
- **Events have no outbox.** If Redis is down after a commit, the event is lost and only logged. `GET /users/backfill` is the recovery path.
- **`UserStatusChanged` has two wire names**: `user.suspended` when the new status is `suspended`, `user.updated` otherwise.
- **Telegram is switched off.** `OTP_PROVIDER=telegram` stops startup (`core/lifespan.py`); the bot start-up code was deleted from the lifespan (ticket 195) but `infra/telegram.py` remains. A request with `channel: "telegram"` raises inside the router and ends as `502 OTP_PROVIDER_UNAVAILABLE`.
- **Portainer compose passes fewer variables than settings has.** `OTP_SMS_PROVIDER` and `YELLIKA_*`/`SENNDO_*` are now passed (ticket 284), default `logging` (no real SMS) until the stack sets `OTP_SMS_PROVIDER`. `CAPABILITY_PROJECTION_STALE_SECONDS` and `IDENTITY_REPORTING_TIMEZONE` are still not in `docker-compose.portainer.yml`, and that file does not load `.env`.
- **OTP codes in logs.** Adapters attach the code to the log record; `core/logging.py` writes it only when `OTP_LOG_PLAINTEXT=true`. The comment in `settings.py` ("OTP values are never logs") is not accurate. Staging tests read the code from logs (`ECOSYSTEM_MAP.md` §6.1).
- **Per-IP OTP limit trusts `X-Forwarded-For`** (`presentation/auth_router.py`). It only holds behind the gateway.
- **`RedisEventConsumer` is not used here.** It is sample code for subscribers. This service consumes no events.
- **Docs drift.** The "Organisation" block of `README.md` says "bus Redis Pub/Sub"; the code uses Streams. The docstring of `token_service.py` lists claims without `is_review_account`. `DiddiFreeID_Contrat_API.md` is hand-written; the live contract is the runtime OpenAPI (`/docs`).
- **Documents with no code behind them**: `DiddiFreeID_Loyalty_Integration.md` (no "loyalty" in `identity_app/`). `DIDDICONNECT_MVP_ARCHITECTURE.md` describes another module (not read).
- **Password login is not exposed.** Argon2 helpers exist in `core/security.py`; no route uses them.
- **SMTP defaults** in `settings.py` point to a real provider host and mailbox name, although the comment says the host should be supplied by the deployment.

## 10. Graph
`graphify-out/GRAPH_REPORT.md` = overview. Ask the graph instead of re-reading files:
`graphify query "<question>"`, `graphify explain "<Symbol>"`, `graphify path "A" "B"`.
The graph was built from commit `13053f16`. God nodes: `ApiError`, `User`, `TokenService`, `UserWriteRepository`, `OtpDeliveryRequest`, `UserStatus`, `SqlAlchemyUserReadRepository`, `SqlAlchemyUserWriteRepository`, `ProfileCache`.
