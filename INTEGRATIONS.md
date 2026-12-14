# Integrations — diddifree-auth

> Outside view: how this module talks to the other DiddiFree modules.
> Everything in "Exposes" is a **contract**. Changing it follows the contract-change rule in `coord/PROTOCOL.md`.
> Last checked against code: 2026-12-14 (OTP send cooldown ladder).
> Last checked against code: 2026-12-12 (ticket 572: DiddiComms phone route).
> Last checked against code: 2026-12-10 (ticket 371: DiddiMap zones/heatmap/pressure scopes, new `diddifood` DiddiMap client). Before: 2026-12-02 (ticket 195: events and JWKS verifier moved to `shared_kernel/infra`). Before: 2026-12-01 (`main` 7f51454 plus ticket 083: first-enabled-at correction route). Earlier: 2026-11-25 ticket 029, profile `created_at`, consumer `diddi-rewards`. Mark anything unsure as "not verified".
> Last checked against code: 2026-12-02 (tickets 177 and 195: events and JWKS verifier moved to `shared_kernel/infra`). Before: 2026-12-01 (`main` 7f51454 plus ticket 083: first-enabled-at correction route). Earlier: 2026-11-25 ticket 029, profile `created_at`, consumer `diddi-rewards`. Mark anything unsure as "not verified".

Consumers were checked by reading sibling folders under `D:\DIDDI-DEV` (read-only greps for the JWKS URL, the token endpoint and the API paths). Repos not cloned there (DiddiRadar/Pilotage, DiddiFree Pro) are "not verified". "None found" means the grep found no caller; it is not proof that nobody calls it.

All paths below are under the prefix `/identity/v1` (`API_PREFIX`) unless they start with `/.well-known`, `/internal/v1`, `/health` or `/metrics`.

## 1. Exposes (others depend on this)

### HTTP / WebSocket APIs
| Endpoint or group | Auth (user JWT / S2S / none) | Known consumers | Defined in (file) |
|---|---|---|---|
| `GET /.well-known/jwks.json` (root) and `GET /identity/v1/.well-known/jwks.json` | none | Every backend, see the JWKS table below | `identity_app/modules/identity/presentation/jwks_router.py`, mounted twice in `identity_app/main.py` |
| `POST /auth/service/token` (form: `grant_type`, `client_id`, `client_secret`, `audience`, `scope`; header `X-Client-ID`) | client id + secret | `diddi-go-backend`, `diddi-send`, `diddifood-backend`, `diddi-admin`, `diddi-comms`, `diddi-support` (files in the token table below) | `presentation/auth_router.py`, `application/commands/issue_service_token.py` |
| `POST /auth/register`, `/auth/otp/request`, `/auth/otp/verify`, `/auth/refresh`, `/auth/logout` (OTP request waits 60 s, 2 min, 5 min, 1 h, 24 h per identifier; `retry_after_seconds` in the 200, 429 and 502 answers) | none (refresh token in body for refresh/logout) | `diddifree-frontend` (`packages/auth/lib/src/data/datasources/auth_remote_datasource.dart`; refresh in `packages/network/lib/src/api_client.dart`); `diddi-admin` (`backend/app/modules/auth.py`: otp request/verify, refresh; `commands/router.py` and `integrations/identity.py`: register); `diddi-review-worker` (`app/auth/token_provider.py`: otp request/verify) | `presentation/auth_router.py` |
| `GET/PATCH/DELETE /users/me`, `POST /users/me/contact/request`, `/users/me/contact/verify` | user JWT | `diddifree-frontend` (same datasource file); `diddi-go-backend` calls `GET /users/me` with the user's token on authenticated requests (`app_base/core/identity.py`) | `presentation/users_router.py` |
| `GET /users/{user_id}` (answer `UserProfile`, includes `created_at` since ticket 029) | S2S scope `profile:read`, or admin user JWT, or legacy `X-Service-Key` | `diddi-admin` (`backend/app/modules/integrations/identity.py`); `diddi-rewards` (planned, client `diddirewards`, reads `status` + `created_at`, ticket 029/030; its client code is not written yet) | same file, gate `require_service_or_admin` in `identity_app/core/auth_deps.py` |
| `PATCH /users/{user_id}/role` | S2S scope `role:write`, or admin, or legacy key | `diddi-admin` (same file) | same |
| `GET /users/backfill` | S2S scope `users:backfill:read`, or admin, or legacy key | none found | same |
| `GET /pro/me` | user JWT | `diddifree-frontend` (`app_plus/lib/features/capabilities/data/pro_capabilities_datasource.dart`); `diddi-review-worker` (named in `app/observation/pollers.py`; call code not verified) | `presentation/pro_router.py` |
| `POST /pro/capabilities/{service}/{capability_type}/request` | user JWT | none found | same |
| `PATCH /pro/internal/users/{user_id}/capabilities/{service}/{capability_type}/status` (body: `operational_status`, `actions`, `projection_version`, `event_id` required, `first_enabled_at` optional). `validated` sets access `enabled` the first time; `validated` while access is `suspended`/`rejected`/`revoked` → 409 `CAPABILITY_ACCESS_CONFLICT`; `revalidated` re-enables, only from `suspended` | S2S, audience `diddifree-id`, scope `capabilities:write`; the token's `service` claim must equal `{service}` | `diddi-go-backend` (`app_base/modules/ride/infra/identity_capability_client.py`, service `diddigo`, type `driver`); `diddi-send` (`app/modules/capability/infra/diddifreeid_client.py`, service `diddisend`, type `courier`) | same, gate `require_capability_service` |
| `PATCH /pro/internal/users/{user_id}/capabilities/{service}/{capability_type}/access` (body: `access_status` = `enabled`/`suspended`/`rejected`/`revoked`, `reason`, `event_id`, optional past `enabled_at`). Same or old `event_id` → 200, no change. `enabled_at` never replaces an existing `first_enabled_at`. Each decision written to `identity.user_capability_access_history`. Does not change `projection_version` | S2S, audience `diddifree-id`, scope `capabilities:access:write`; the token's `service` claim must equal `{service}` | `diddi-go-backend` (ticket 084, branch `feat/084-driver-validation-to-diddifreeid`, `identity_capability_client.py` `send_driver_access_status`; not deployed); DiddiSend and DiddiFood planned | same file, gate `require_capability_access_service`; command `UpdateCapabilityAccessByService` |
| `GET /users/{user_id}/capabilities` (answer like `/pro/me`, includes `first_enabled_at`) | S2S, service `diddirewards` only, scope `capabilities:read` | `diddi-rewards` (ticket 054; client code not verified) | `presentation/users_router.py`, gate `require_rewards_capability_reader` |
| `GET /admin/users`, `PATCH /admin/users/{id}/status`, `PATCH /admin/users/{id}/kyc` | user JWT, role `admin`, re-checked in DB | `diddi-admin` (`backend/app/modules/integrations/identity.py`, probe in `modules/health/router.py`) | `presentation/admin_router.py` |
| `GET /admin/users/{id}/capabilities`, `PATCH /admin/users/{id}/capabilities/{service}/{type}` | admin user JWT, or S2S from service `backoffice` with scope `capabilities:read` / `capabilities:access:write` | `diddi-admin` (`backend/app/modules/identity/router.py`; the read call was seen, the write upstream call is not verified) | same |
| `POST /admin/users/{id}/capabilities/{service}/{type}/first-enabled-at-correction` (body: `first_enabled_at` past date with timezone, `reason`, `event_id`). Only way to change an existing `first_enabled_at` (ticket 083 point 3). 200 on repeated `event_id`; 404 `CAPABILITY_NOT_FOUND`; 409 `CAPABILITY_NEVER_ENABLED`; 422 `INVALID_ENABLED_AT` (future). One row in `identity.user_capability_access_history` (same status in and out; reason keeps old date, new date, `admin:<id>` or `service:backoffice`, and the reason) | admin user JWT, or S2S from service `backoffice` with scope `capabilities:access:write`; a service token for the owning module is refused (403) | `diddi-admin` (ticket 173; not called yet) | `identity_app/modules/identity/presentation/admin_router.py`, command `CorrectCapabilityFirstEnabledAt` |
| `PATCH /admin/users/{id}/review-account` | admin user JWT, or S2S `backoffice` with scope `review-accounts:write` | none found | same |
| `GET /admin/service-clients`, `PATCH /admin/service-clients/{client_id}`, `POST /admin/service-clients/{client_id}/secret/rotate` | user JWT, role `admin` | none found (used by hand, see `SERVICE_TOKEN_CONTRACT.md`) | same |
| `GET /internal/pilotage/identity-summary?date=` (under the API prefix) | S2S, service `pilotage`, scope `identity:reporting:read` | DiddiRadar — not verified (repo not cloned) | `presentation/reporting_router.py` |
| `GET /internal/v1/support/users/{user_id}/context` (root, no API prefix; protocol `diddi.context.v1`) | S2S, service `diddisupport`, scope `identity:support-context:read` | `diddi-support` has a generic context client (`src/diddi_support/infrastructure/context/http.py`) that builds this path shape; a connector for DiddiFreeID is not verified | `presentation/support_router.py`, `docs/DIDDISUPPORT_CONTEXT_CONTRACT.md` |
| `GET /internal/v1/comms/users/{user_id}/phone` (root, no API prefix; answers `{user_id, phone_e164}`, `null` when no number or account not `active`/`pending_kyc`; `404 USER_NOT_FOUND`; `Cache-Control: no-store`) | S2S, service `diddicomms`, scope `identity:comms-phone:read` | `diddi-comms` (ticket 572; its client code is not verified). No stored phone-verified flag. | `presentation/comms_router.py` |
| `GET /health`, `/health/live`, `/health/ready`, `/health/workers` | none | `diddi-observe` (registry lists `diddifree-id`); test harness `tests/modules/diddifree-id/integration` (not read) | `identity_app/main.py` |
| `GET /metrics` | static bearer token (`METRICS_BEARER_TOKEN`, alias `METRICS_AUTH_TOKEN`) | `diddi-observe` (`config/onboarding/prometheus.yaml`, job `service-diddifree-id`; live scraping not verified) | `identity_app/main.py` |

Contract source of truth: the code (`presentation/schemas.py` and the routers); FastAPI serves the generated OpenAPI at `/docs` and `/openapi.json`. No OpenAPI file is committed. Hand-written documents: `DiddiFreeID_Contrat_API.md`, `SERVICE_TOKEN_CONTRACT.md`, `ADR-0003-S2S-AUTH.md`, `docs/DIDDISUPPORT_CONTEXT_CONTRACT.md` (they can drift). Error body: `{"error": {"code", "message", "details"}}` from `identity_app/core/errors.py`.

### Events published
| Stream / topic | Event name | Payload defined in | Known consumers |
|---|---|---|---|
| Redis Stream `identity.events` | `user.registered` | `identity_app/modules/identity/domain/events/user_events.py` | none found reading this stream (see Open questions for DiddiPay) |
| same | `user.updated` (profile change, and any status change that is not a suspension) | same | none found |
| same | `user.suspended` | same | none found |
| same | `user.role_changed` | same | none found |
| same | `user.review_account_changed` | same | none found |
| same | `user.deletion_requested`, `user.deletion_cancelled`, `user.deleted` | same (`user.deleted` is sent by `scripts/purge_deleted_accounts.py`) | none found |
| same | `capability.requested`, `capability.status_updated` | same | none found |

- Publisher: `identity_app/shared_kernel/infra/events/publisher.py` (stream name in `shared_kernel/events/contracts.py`). One stream for all events, capped at about 100 000 entries.
- Stream entry fields: `event` (name), `payload` (JSON string), plus trace headers and `request_id` when present.
- Base payload keys: `event`, `user_id`, `phone`, `role`, `at` (UTC, `Z` suffix). Each event adds its own keys (for example `old_role`/`new_role`, `old_status`/`new_status`/`reason`, `changed_fields`, `scheduled_for`, `deleted_at`).
- The stream lives on this service's own Redis (`REDIS_URL`; in the Portainer stack it is the stack's internal `redis` container). It is not on the shared `diddi-general-redis`.
- Delivery is not guaranteed: no outbox, a failed publish is only logged. `GET /users/backfill` is the catch-up path.

### Other (tokens, JWKS, shared files, packages)
| What | Known consumers | Defined in |
|---|---|---|
| **User access token** (RS256, header `kid`; claims `sub` = user UUID, `role`, `status`, `is_review_account`, `iss`, `iat`, `exp`; no `aud`; default life 15 min) | every module that accepts user logins: `diddi-go-backend`, `diddi-send`, `diddifood-backend`, `diddi-pay-backend`, `diddi-comms`, `diddi-admin`, `diddi-review-worker`; `diddi-files` and `abidjanmaps-backend` user-token use not verified | `identity_app/modules/identity/infra/token_service.py` |
| **Service token** (RS256; claims `sub` = `service:<name>`, `role` = `service`, `status` = `active`, `service`, `client_id`, `token_type` = `service`, `aud`, `scope` (space-separated), `jti`, `iss`, `iat`, `exp`; default life 600 s) | every backend that receives S2S calls (list in the JWKS table) | same file; `SERVICE_TOKEN_CONTRACT.md` |
| Issuer value `diddifree-id` (`JWT_ISSUER`) | all verifiers pin it (`IDENTITY_ISSUER`, `DIDDIFREEID_ISSUER`, `DIDDI_REWARDS_S2S_ISSUER`, ...) | `identity_app/core/settings.py` |
| Opaque refresh token (prefix `opaque_`, default life 30 days, rotated on each refresh) | `diddifree-frontend`, `diddi-admin` | same token service file |
| Service client registry: client ids, allowed audiences, allowed scopes (table `identity.service_clients`) | every S2S caller; scope names belong to the target module | `scripts/create_service_client.py`, `scripts/provision_diddimap_clients.py`, admin routes above |
| Role strings (`user`, `driver`, `merchant`, `admin`) and status strings (`pending_verification`, `pending_kyc`, `active`, `suspended`, `deletion_pending`, `deleted`) | all token and profile readers | `identity_app/modules/identity/domain/entities.py` |
| Reference verifier `JwksIdentityVerifier` (copy-paste code, httpx + PyJWT only) | not verified (siblings have their own verifiers) | `identity_app/shared_kernel/contracts/identity_provider.py` (port) + `shared_kernel/infra/identity_provider.py` (verifier) |
| Observability manifest | `diddi-observe` (not verified) | `observability/diddifree-id.observability.v1.yaml` |

**JWKS consumers found (file, setting):**
| Repo | Verifier code | Setting / env var |
|---|---|---|
| `diddi-go-backend` | `app_base/core/identity.py` | `IDENTITY_BASE_URL`, `IDENTITY_JWKS_URL`, `IDENTITY_ISSUER` |
| `diddi-send` | `app/core/auth_deps.py` | `diddifreeid_jwks_url`, `diddifreeid_issuer`, `diddifreeid_audience` (`app/core/settings.py`) |
| `diddifood-backend` | `app/modules/identity/infra/diddifreeid_client.py`, `app/core/deps.py` | `IDENTITY_BASE_URL`, `identity_jwks_url`, `identity_issuer` |
| `diddi-pay-backend` | `payfund_app/core/security.py` | `diddifreeid_jwks_url`, `diddifreeid_issuer` (`payfund_app/core/config.py`) |
| `diddi-files` | `src/diddi_files/infrastructure/auth/jwks_verifier.py` | `IDENTITY_BASE_URL`, `IDENTITY_JWKS_PATH`, `IDENTITY_ISSUER`, `IDENTITY_AUDIENCE` |
| `diddi-comms` | `app_base/core/security.py` | `identity_jwks_url`, `identity_issuer`, `identity_audience` (`app_base/core/settings.py`) |
| `diddi-support` | `src/diddi_support/core/auth.py` | `IDENTITY_JWKS_URL`, `IDENTITY_ISSUER` |
| `diddi-rewards` | `app/core/s2s.py` | `DIDDI_REWARDS_S2S_JWKS_URL`, `DIDDI_REWARDS_S2S_ISSUER`, `DIDDI_REWARDS_S2S_AUDIENCE` |
| `abidjanmaps-backend` | `backend/app/modules/integrations/presentation/auth.py` | `identity_jwks_url`, `identity_issuer`, `diddimap_service_audience` |
| `diddi-admin` | `backend/app/core/oidc.py` (also proxies JWKS in `modules/integrations/identity.py`) | `BACKOFFICE_OIDC_JWKS_URL` |
| `diddi-review-worker` | `app/auth/jwt.py` | `diddifreeid_jwks_url`, `diddifreeid_issuer`, `diddifreeid_audience` (`app/config/settings.py`) |

**Service-token callers found (file):** `diddi-go-backend` (DiddiPay, DiddiRewards, DiddiFiles and identity-capability clients, see its `INTEGRATIONS.md`); `diddi-send` (`app/modules/capability/infra/diddifreeid_client.py`, `delivery/infra/diddifiles_client.py`, `delivery/infra/diddipay_client.py`, `wallet/payout_client.py`); `diddifood-backend` (`app/shared_kernel/infra/diddifiles_s2s.py`, `diddipay_s2s.py`); `diddi-admin` (`backend/app/core/service_auth.py`, `DIDDIFREEID_SERVICE_URL` / `DIDDIFREEID_SERVICE_TOKEN_URL`); `diddi-comms` (`app_base/modules/context/infra/factory.py`, `modules/support/factory.py`, `identity_service_token_url`); `diddi-support` (`src/diddi_support/infrastructure/context/http.py`, `DIDDIFREEID_SERVICE_TOKEN_URL`). None found in `diddi-pay-backend`, `diddi-files`, `diddi-rewards`, `abidjanmaps-backend`.

## 2. Consumes (this module depends on others)

### Calls to other modules
| Module (repo) | What is called | Why | Client code (file) | Config / env var | If it is down |
|---|---|---|---|---|---|
| none | — | — | — | — | — |

DiddiFreeID calls no other DiddiFree module. httpx is used only for the OTP providers below. `scripts/migrate_from_diddigo.py` reads the DiddiGo database directly (one-shot operator script, not part of the running service).

### Events consumed
| Stream / topic | Event | From (repo) | Handler (file) |
|---|---|---|---|
| none | — | — | — |

`RedisEventConsumer` in `identity_app/shared_kernel/infra/events/consumer.py` is sample code for subscribers. Nothing in this repo reads a stream.

### External services (not DiddiFree)
| Service | Used for | Config / env var |
|---|---|---|
| SMTP server | OTP by email — `identity_app/modules/identity/infra/smtp_adapter.py` | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`, `SMTP_FROM_NAME`, `SMTP_USE_TLS` |
| Evolution API (WhatsApp) | OTP by WhatsApp — `infra/whatsapp.py` | `EVOLUTION_API_URL`, `EVOLUTION_API_KEY`, `EVOLUTION_INSTANCE`, `EVOLUTION_API_TIMEOUT_SECONDS` |
| Yellika SMS | OTP by SMS — `infra/yellika.py` | `OTP_SMS_PROVIDER=yellika`, `YELLIKA_SMS_BASE_URL`, `YELLIKA_SMS_TOKEN`, `YELLIKA_SMS_SENDER_ID`, `YELLIKA_SMS_TIMEOUT_SECONDS` |
| Senndo SMS | OTP by SMS — `infra/senndo.py` | `OTP_SMS_PROVIDER=senndo`, `SENNDO_SMS_BASE_URL`, `SENNDO_SMS_API_KEY`, `SENNDO_SMS_TIMEOUT_SECONDS` |
| Telegram Bot API | OTP by Telegram — `infra/telegram.py`. **Disabled**: startup refuses `OTP_PROVIDER=telegram` (`identity_app/core/lifespan.py`) | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_POLL_TIMEOUT_SECONDS` |
| OTLP collector (DiddiObserve) | Trace export; JSONL log files on a shared volume | `OTEL_ENABLED`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS`, `OTEL_EXPORTER_OTLP_CERTIFICATE`, `OBSERVABILITY_LOG_FILE`, `OBSERVABILITY_LOG_VOLUME_NAME` |

Channel choice: `OTP_PROVIDER` is the default channel (`logging`, `email`, `sms`, `whatsapp`); the request body may override it with `channel`. `logging` sends nothing.

## 3. Auth between modules
**How DiddiFreeID proves who it is.** It never calls another module, so it holds no service credentials. Its proof is the RS256 signature: private key at `JWT_PRIVATE_KEY_PATH`, public key at `JWT_PUBLIC_KEY_PATH`, key id `JWT_ACTIVE_KID`, optional second published key `JWT_PREVIOUS_PUBLIC_KEY_PATH` + `JWT_PREVIOUS_KID` during a rotation. Issuer: `JWT_ISSUER`.

**How other modules must verify** (`ADR-0003-S2S-AUTH.md`): fetch JWKS, pick the key by `kid`, check signature, `iss`, `exp`; for service tokens also `aud`, `scope`, `token_type=service`, `status=active`, and header `X-Client-ID` equal to claim `client_id`. JWKS is served with a one-hour cache header; refetch on an unknown `kid`.

**How DiddiFreeID checks callers** (`identity_app/core/auth_deps.py`):
- Users: `Authorization: Bearer`; signature, `kid`, issuer and expiry. Claim `status` must be `active` or `pending_kyc` (`SESSION_ALLOWED_STATUSES` in `domain/entities.py`); `suspended` gives `403 USER_SUSPENDED`. Admin routes re-read the user from the database.
- Services: Bearer service token + `X-Client-ID`. Audience must be `diddifree-id` (value of `JWT_ISSUER`). One scope per route: `profile:read`, `role:write`, `users:backfill:read`, `capabilities:write`, `capabilities:read`, `capabilities:access:write`, `review-accounts:write`, `identity:reporting:read`, `identity:support-context:read`, `identity:comms-phone:read`.
- Some routes also pin the `service` claim: `backoffice` (admin capability and review-account routes), `pilotage` (reporting), `diddisupport` (support context), `diddicomms` (phone read), and the path's `{service}` for capability projection.
- Legacy, still accepted on `/users/{id}`, `/users/{id}/role`, `/users/backfill`: header `X-Service-Key` matching `SERVICE_API_KEYS`, and hand-made `role=service` tokens without `token_type` (no scope check).
- Token endpoint: `client_id` + `client_secret` (stored as SHA-256), `X-Client-ID` must match; errors `INVALID_CLIENT` (401), `INVALID_AUDIENCE` (403), `INVALID_SCOPE` (403).
- Metrics: bearer equal to `METRICS_BEARER_TOKEN`.

**Correlation headers (ticket 177).** Accepted: `X-Request-ID` (format `[A-Za-z0-9._-]{1,128}`, else replaced by a new id), `X-Correlation-ID` only when `X-Request-ID` is absent, W3C `traceparent` (CORS allows it). Returned: `X-Request-ID` on every response, including crash 500s. Sent on every outgoing call (Senndo, Yellika, WhatsApp, Telegram, JWKS verifier): `X-Request-ID`, plus `traceparent` when `OTEL_ENABLED=true`. Events on `identity.events` carry `request_id` and `traceparent` as extra stream fields (the `payload` field is unchanged).

## 4. If you change X, tell Y
| If you change... | These repos must know | How they are affected |
|---|---|---|
| The signing key, `JWT_ACTIVE_KID`, or the `jwtkeys` volume (without publishing the old key as "previous") | every repo in the JWKS table, `diddifree-frontend` | All live tokens fail; every user is logged out; all S2S calls fail. |
| JWKS path, JWKS document shape, or the algorithm | every repo in the JWKS table | No token can be verified. |
| `JWT_ISSUER` value | every repo in the JWKS table (they pin the issuer); S2S callers of this service (audience `diddifree-id`) | Tokens rejected everywhere; service tokens for DiddiFreeID get `SERVICE_AUDIENCE_INVALID`. |
| User token claims (`sub`, `role`, `status`, `is_review_account`) or adding `aud` | `diddi-go-backend`, `diddi-send`, `diddifood-backend`, `diddi-pay-backend`, `diddi-comms`, `diddi-admin`, `diddi-review-worker`, `diddifree-frontend` | Login checks, role mapping, review-account isolation. |
| Service token claims (`sub` format, `service`, `client_id`, `token_type`, `scope` format, `aud`) or lifetime | all S2S receivers: `diddi-go-backend`, `diddi-send`, `diddifood-backend`, `diddi-pay-backend`, `diddi-files`, `diddi-comms`, `diddi-support`, `diddi-rewards`, `abidjanmaps-backend` | They check these exact claims; callers cache tokens until near expiry. |
| `POST /auth/service/token` (path, form fields, `X-Client-ID` rule, error codes) | `diddi-go-backend`, `diddi-send`, `diddifood-backend`, `diddi-admin`, `diddi-comms`, `diddi-support` | They cannot get tokens; every dependent S2S call fails. |
| A client's allowed audiences or scopes, a client id, a revocation or a secret rotation | the owner of that client and the target module | Token requests return 401/403. Scope names are defined by the target module. |
| `/auth/register`, `/auth/otp/*`, `/auth/refresh`, `/auth/logout` (bodies, codes, OTP channels) | `diddifree-frontend`, `diddi-admin`, `diddi-review-worker`, `tests` | Nobody can log in; review and E2E journeys break. |
| `/users/me*` response fields (profile shape) | `diddifree-frontend`, `diddi-go-backend` (reads the profile to build its shadow user) | App profile screens; DiddiGo authentication. |
| `/users/{id}`, `/users/{id}/role`, `/admin/users*`, capability admin routes, their scopes | `diddi-admin`; `diddi-rewards` for `GET /users/{id}` (`status`, `created_at`) | Backoffice user screens and commands fail. |
| `/pro/me`, capability fields or status values | `diddifree-frontend` (`app_plus`), `diddi-review-worker` | Pro capability screens; review checks. |
| `/pro/internal/.../capabilities/{service}/{type}/status` (path, body, scope `capabilities:write`, `validated`/`revalidated` rules) | `diddi-go-backend`, `diddi-send` | Their projection workers retry and never succeed. |
| `/pro/internal/.../capabilities/{service}/{type}/access` (path, body, statuses, scope `capabilities:access:write`, 200 on repeated `event_id`) | `diddi-go-backend` (DiddiSend, DiddiFood later) | Driver validation never reaches DiddiFreeID; bonuses based on `first_enabled_at` count nobody. DiddiGo treats any 4xx except 401/403 as final. |
| `GET /users/{id}/capabilities` or `first_enabled_at` meaning | `diddi-rewards` | Professional "newcomer" bonuses use the wrong date. |
| `/internal/pilotage/identity-summary` | DiddiRadar (not cloned — tell the PM) | KPI collection. |
| `/internal/v1/support/users/{id}/context` | `diddi-support` | Support case context. |
| `/internal/v1/comms/users/{id}/phone` | `diddi-comms` | Calls fail with `CALL_TARGET_NUMBER_UNAVAILABLE`. |
| Role or status string values | all token and profile readers above | Access gates keyed on these strings. |
| Error body shape or error codes | all HTTP consumers (which codes each one reads is not verified) | Error handling keyed on `code`. |
| Stream name `identity.events`, entry fields, event names or payloads | no reader found today; tell `diddi-pay-backend` (it expects `user.registered`, `user.updated`, `user.suspended`) and the PM | Future subscribers; wallet creation logic in DiddiPay. |
| Removing `X-Service-Key` or legacy `role=service` tokens | `diddi-go-backend` (sends `X-Service-Key` on the profile call), `diddi-admin` (`backend/app/core/service_auth.py`, `core/upstream.py`), anyone using a hand-made service token | Legacy callers get 401. |
| `/health*`, `/metrics`, log or trace fields | `diddi-observe`, `tests` | Probes, scraping, dashboards. |
| `docker-compose.portainer.yml` env var names, host port `APP_HOST_PORT` | whoever runs the Portainer stack (human), `diddi-observe` (scrape target) | Variables silently ignored; scrape target moves. |

## 5. Open questions
- **DiddiPay listens on a different transport.** `diddi-pay-backend/payfund_app/shared_kernel/events/bus.py` subscribes with Redis **Pub/Sub** on channel `diddifree.events` (its own `redis_url`) for `user.registered`, `user.updated`, `user.suspended`. DiddiFreeID publishes to the Redis **Stream** `identity.events` on its own Redis. No bridge was found. So these events likely never reach DiddiPay.
- **No consumer of `identity.events` found** in any cloned repo. The stream may be unused today.
- **DiddiPay expects a "step-up" proof token** from DiddiFreeID with claims `purpose` and `jti` (`payfund_app/core/security.py`, `decode_step_up_token`). No code in this repo issues such a token.
- **DiddiMap scope names do not match.** `scripts/provision_diddimap_clients.py` grants DiddiGo `diddimap:routing:read`, `diddimap:geocoding:read`, `diddimap:traces:write`. `diddi-go-backend/app_base/modules/ride/infra/routing_client.py` asks for `diddimap:routes:read`, `diddimap:places:read`, `diddimap:map-traces:write`, `diddimap:map-traces:analyze`. The live client record may have been edited through the admin route (not verified).
- **Audience on user tokens.** User tokens carry no `aud`. `diddi-send` (`diddifreeid_audience`) and `diddi-review-worker` (`diddifreeid_audience`, default `diddi-services`; issuer default `https://identity.example.test`) can be configured to require one. Deployed values are not verified.
- **`X-Service-Key` on `GET /users/me`.** DiddiGo sends it with the profile call. This route ignores it (it only reads the bearer token).
- **Unknown caller.** `ECOSYSTEM_MAP.md` §6.1 reports a `POST /auth/service/token` answered `401 INVALID_CLIENT` every 5 s on staging from an unidentified client.
- **DiddiSupport → DiddiFreeID context call**: the route and contract exist here; a configured connector on the DiddiSupport side is not verified.
- **Pilotage/DiddiRadar and DiddiFree Pro** consumers are not verified (repos not available locally).
- **`diddi-files` and `abidjanmaps-backend` user-token checks**, and the live list of registered service clients (it is database content), are not verified.
- **Portainer stack and SMS**: `docker-compose.portainer.yml` passes `OTP_SMS_PROVIDER`, `YELLIKA_*` and `SENNDO_*` since ticket 284. Default is `logging` (no real SMS): the stack env must set `OTP_SMS_PROVIDER=yellika` or `senndo` plus its token. Not verified on staging until redeployed.
- Not read: `.env.example`, `DiddiFreeID_Contrat_API.md` (full text), `docs/SERVICE_TOKEN_RUNBOOK.md`, `docs/OBSERVABILITY*.md`, the observability manifest. Env var names above come from `identity_app/core/settings.py` and the compose files.
