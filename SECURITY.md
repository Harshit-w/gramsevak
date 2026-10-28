# Security configuration and verification

These controls cover API authentication, upload validation, and HTTPS transport. They do not constitute a complete OWASP security audit or a production deployment.

## Repository and public runtime (2026-10-28)

GitHub Actions in `.github/workflows/security.yml` runs security regression tests, a pattern-based tracked/indexed-file secret guard, and a dependency audit on pushes, pull requests and weekly. Jobs have read-only repository permissions, pinned action commits, no persisted checkout credentials and no deployment/provider secrets. The dependency job installs the runtime in an isolated environment; findings and audit errors fail the job and the JSON report remains downloadable. No advisory is ignored. Dependabot monitors Python dependencies and GitHub Actions weekly. These files take effect after they are committed and pushed.

In GitHub repository settings, enable secret scanning/push protection when available and require **Security regression tests** and **Dependency security gate** in the branch ruleset for `main`. A workflow file alone cannot prevent direct pushes or merging a failed check. No cloud deployment runs in this workflow; choosing a host, configuring the domain/TLS, and validating the live server remain necessary. The regex secret guard is not a complete credential/history scanner.

Production and staging use `SCHEME_STORE_PATH` (default `data/schemes.sqlite3`), a data-only SQLite export loaded with `mode=ro&immutable=1`, with exact NumPy vector retrieval. The public runtime no longer depends on ChromaDB, reconstructs no stored model/embedding functions, and never falls back to opening Chroma in production. Missing knowledge/model resources prevent main-server startup in production. Existing Chroma data remains intact and is used only by optional offline tooling; maintain trusted filesystem access to both the original and exported knowledge. The 2026-10-28 Windows runtime resolution (97 packages) passed the dependency audit with zero known findings; the optional ingestion environment still reports Chroma advisories. Ubuntu CI independently installs and audits its own resolution. This is a point-in-time check, not a permanent safety guarantee.

Create or refresh the export on a trusted operator machine, with ingestion stopped:

```powershell
# Use the existing ingestion environment, or a separate environment for this file.
python -m pip install -r requirements-ingest.txt
python -m scripts.export_scheme_store --output data/schemes-next.sqlite3
```

The exporter works on a private copy of the Chroma directory, refuses existing output paths, validates vector dimensions/counts and compares sampled query distances. Review the export, then deploy it as the `SCHEME_STORE_PATH` artifact. Exports contain public scheme text, metadata and float arrays, without executable serialization. The original knowledge database is not replaced. The included implementation bounds exports to 256 MiB and vector memory to 128 MiB, suitable for this small corpus; evaluate retrieval/memory costs before increasing those limits. Exact search can differ from approximate Chroma search in equal-distance ties or previously missed neighbors. Update the artifact and restart workers together; do not modify an immutable SQLite file in place. Exporting does not automatically index newly uploaded library documents.

Build the eventual public server in a **fresh** environment from `requirements.txt`; never install `requirements-ingest.txt` or copy the development virtual environment to it. `requirements-dev.txt` adds audit/browser tools for developers. Copy `.env.production.example` to an untracked deployment environment file and supply real values. The exported SQLite file is ignored by Git and must be transferred as a separate trusted deployment artifact. Give the service read-only access to that knowledge artifact and application code, and write access only to its application DB, upload, rate-limit and necessary cache directories.

```powershell
python -m scripts.check_production
python -m pip check
python -B -m unittest discover -s tests -v
```

The preflight rejects development mode, unsafe hosts/signing keys, unverified Neo4j TLS, unprotected public registration, missing provider keys/knowledge, and Chroma installed in the runtime. It does not print credentials or open/migrate the application database. Run the dependency audit in the separate audit environment as documented below. Keep public ports closed until the runtime audit, preflight, live HTTPS/proxy checks, operator provisioning and backups pass.

Public registration defaults to **disabled** in staging/production. Administrators can provision accounts. To enable sign-up, explicitly set `REGISTRATION_ENABLED=true`, `CAPTCHA_ENABLED=true` and real Turnstile keys/allowed hostnames; startup refuses unprotected production sign-up. Development registration remains enabled by default. Optional Neo4j connections require certificate-verified `neo4j+s://` or `bolt+s://` in staging/production.

## Local development

Use `APP_ENV=development` and bind the server to loopback:

```powershell
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 9000 --no-proxy-headers --no-access-log --no-server-header
```

Development permits HTTP. Do not expose that development server on a public interface. `.env.example` lists configuration names without credentials. Existing `.env` values are not overwritten by the application.

## Production and staging

Both `APP_ENV=production` and `APP_ENV=staging` require HTTPS and explicit hosts. Configure the environment before starting either the main or standalone admin application:

```dotenv
APP_ENV=production
ALLOWED_HOSTS=gramsevak.example.com
CORS_ORIGINS=https://gramsevak.example.com
SECRET_KEY=<independent-random-secret>
ADMIN_SECRET_KEY=<different-independent-random-secret>
```

Replace the example hostname and secret placeholders. `ALLOWED_HOSTS` contains exact hostnames or IPv4 addresses without schemes, ports, or wildcard entries. `CORS_ORIGINS` contains exact HTTPS origins, including a port when needed. Same-origin browser deployments do not need extra cross-origin access.

Generate each secret independently, for example with Python's `secrets.token_urlsafe(48)`, and store it in deployment secrets or the untracked `.env`. Production and staging refuse missing, weak, or identical signing keys. Development generates temporary keys when configured keys are unusable; those sessions expire when the process restarts. Changing either persistent signing key invalidates its existing sessions.

No administrator is created with a built-in password. Create an administrator or rotate an existing administrator's password using the interactive command, which does not place the password in command-line arguments:

```powershell
.venv/Scripts/python.exe -m app.manage_admin --username admin
```

Alternatively, first-run provisioning can supply `ADMIN_BOOTSTRAP_USERNAME`, `ADMIN_BOOTSTRAP_EMAIL`, and a unique `ADMIN_BOOTSTRAP_PASSWORD` of at least 12 characters. Remove the bootstrap password from the environment after provisioning. Production and staging refuse startup while an administrator still uses the legacy default password; rotate that account before deployment.

Production and staging disable automatic API documentation and debug responses. The shared security configuration forces debug off and removes built-in documentation routes already registered by FastAPI, including custom documentation URLs and the Swagger OAuth redirect. This also protects applications that were constructed with `debug=True` before security configuration. Both application entrypoints explicitly start with debug disabled; their built-in launch commands do not enable reload. Error responses omit raw exception text and reflected validation inputs, including response-validation failures and requests that ask for HTML tracebacks. Scheme endpoints also replace provider diagnostics with fixed error messages before raising an error. APIs, private downloads, login pages, and error responses receive `Cache-Control: no-store`. Explicitly public static assets may be stored and must revalidate before reuse, as described below. Responses also receive `Referrer-Policy: no-referrer` and `X-Content-Type-Options: nosniff`. HTTPS responses in these environments receive HSTS with a one-year lifetime. This HSTS policy does not opt sibling subdomains into HTTPS or request browser preload registration.

### TLS termination with a local reverse proxy

Provision a domain and TLS certificate through a reverse proxy such as Caddy. Keep Uvicorn bound to loopback, with the application port inaccessible from external networks:

```powershell
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 9000 --proxy-headers --forwarded-allow-ips=127.0.0.1 --no-server-header --no-access-log
```

Example Caddyfile, using your real hostname:

```caddyfile
http://gramsevak.example.com {
    respond "HTTPS is required." 400
}

gramsevak.example.com {
    reverse_proxy 127.0.0.1:9000
}
```

The explicit HTTP site rejects insecure requests. The HTTPS site terminates TLS and forwards to the loopback application. Caddy's automatic certificate issuance still requires the domain and its required challenge ports to be configured correctly.

The middleware uses the ASGI request scheme. It never directly trusts `X-Forwarded-Proto` or another browser-supplied proxy header. Uvicorn may update the scheme only for the exact trusted proxy address specified above. If the proxy runs elsewhere, use its actual IP and restrict backend network access to that proxy. Never set `--forwarded-allow-ips=*` for a publicly reachable application. With direct TLS at Uvicorn, use `--no-proxy-headers` and configure its certificate and private-key options instead.

The application rejects every insecure HTTP request in staging and production with HTTP 400, before endpoint execution. It does not redirect a submitted password, token, or upload to HTTPS. Clients must use an HTTPS URL before sending credentials; a server cannot undo disclosure of a credential already sent over HTTP.

## Browser security headers

Both application entrypoints apply the same enforced headers to pages, APIs, static files, private downloads, throttled/denied requests, and error responses. Existing public asset revalidation and private `no-store` behavior remain in place.

| Header | Protection and compatibility |
|---|---|
| `Content-Security-Policy` | Denies unspecified resource types; allows application scripts and the fixed Cloudflare Turnstile origin; blocks inline scripts, inline event attributes, `eval`, embedded objects, base-URL changes, and framing of the application. Forms submit only to the application's origin. |
| `X-Frame-Options: DENY` | Reinforces CSP `frame-ancestors 'none'` for older clients. Both same-origin and cross-origin embedding of app pages are disallowed. |
| `X-Content-Type-Options: nosniff` | Prevents browsers treating responses as a different executable MIME type. |
| `Referrer-Policy: no-referrer` | Suppresses referrer information when navigating/fetching other resources. |
| `Permissions-Policy` | Disables camera, geolocation, payment, and USB access. Microphone access is restricted to the same origin to preserve intentional voice input; browser/user permission is still required. |
| `X-Permitted-Cross-Domain-Policies: none` | Disallows legacy cross-domain policy files. |
| `Strict-Transport-Security` | Retains the one-year HTTPS-only policy in staging/production. CSP also requests insecure-resource upgrades in those environments; local HTTP development is not upgraded. TLS/domain/proxy setup is still required at deployment. |

The policy permits Google Fonts styles/fonts and the existing Unsplash carousel images at their exact HTTPS origins. It permits the Cloudflare challenge script/frame origin, same-origin APIs, and blob URLs needed for document previews. It does not grant arbitrary external script/connect access. CAPTCHA is still independently configured and verified on the backend; allowing its resource origin does not activate it.

Inline **styles** remain allowed because current templates, generated message cards, and layout code use them. Inline **JavaScript** and `javascript:` links were removed from served HTML and generated scheme cards; their controls now use external script listeners. The early loader initializer is also an external file. CSP is an additional protection; server authorization, input validation, and output encoding remain necessary. This source-allowlist policy is not a claim that every possible XSS bypass has been eliminated.

Development-only Swagger/ReDoc/OAuth-redirect documentation gets a fresh cryptographic nonce on its trusted script tags and a nonce-matching CSP header, with the documentation CDN allowed only on those routes. The documentation pages remain `no-store`; normal app pages do not get a CDN/inline-script exception. Production/staging documentation remains disabled. Hosting proxies may add their own CSP; multiple CSP headers are all enforced, so an additional policy must also allow the resources this application needs.

Targeted tests cover errors, production HTTPS, current resource origins, development nonces, inline-free HTML, and headers on both entrypoints. The optional Chromium test uses isolated databases/files, mock AI services and deterministic third-party asset/CAPTCHA stubs. It checks real browser enforcement and working UI flows; it does not verify a live Cloudflare widget, Google Fonts availability, or real TLS deployment.

For this header change, 223 backend tests and 40 frontend tests passed; one symbolic-link test was skipped because Windows denied link-creation permission. Chromium passed user/admin login, registration with CAPTCHA script/frame stubs, uploads, downloads, a plain-text blob preview, both admin dashboards, blocked framing, and blocked inline scripts/handlers/eval.

```powershell
py -3.12 -m venv .venv-browser
.venv-browser/Scripts/python.exe -m pip install -r requirements-browser-test.txt
.venv-browser/Scripts/python.exe -m playwright install chromium --only-shell
.venv/Scripts/python.exe tests/browser_security_smoke.py --playwright-site-packages .venv-browser/Lib/site-packages
```

These controls follow [OWASP CSP guidance](https://cheatsheetseries.owasp.org/cheatsheets/Content_Security_Policy_Cheat_Sheet.html), [OWASP clickjacking guidance](https://cheatsheetseries.owasp.org/cheatsheets/Clickjacking_Defense_Cheat_Sheet.html), and [Cloudflare's CSP integration requirements](https://developers.cloudflare.com/turnstile/reference/content-security-policy/).

## Authentication and access checks

All application data APIs, including scheme queries and library downloads, require a valid bearer token in `Authorization: Bearer <token>`. Admin operations additionally require an active administrator account. Login, registration, username availability, static login pages/assets, and the minimal health check are deliberately public. Development-only documentation is disabled in staging/production. Each private chat, document, history, and download operation enforces ownership using the authenticated user. Password hashes and signing secrets are excluded from response schemas. Both server entrypoints share the same admin routes and upload controls.

The admin page contains a public login shell. Its dashboard and management dialogs start hidden, including when stylesheets fail to load, and the dashboard becomes visible only after server-verified administrator authentication. Returning to the browser tab hides the dashboard and dialogs while `/api/auth/me` rechecks current privileges. Temporary verification failures keep it hidden and retry without discarding a valid session. Logout discards pending login/verification results and closes privileged dialogs; newer identity checks invalidate older verification results. Changing browser HTML/storage cannot grant administrator API access: every protected request still checks the active account and current database role. This follows [OWASP authorization guidance](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html).

New account passwords require 12–1,024 characters. Login permits existing shorter passwords so older users can still authenticate. Password changes and account session invalidation revoke older tokens through the account's authentication version. The authenticated logout operation revokes all active sessions for the account.

JWT verification pins HS256 and requires the account ID, session version, issuer, audience, expiry, issued-at, not-before, unique token ID, and token class. Tokens expire after 30 minutes. Current account activity and administrator permissions come from the database. Random session versions for newly created accounts also prevent a deleted account's token from authenticating a different account if SQLite reuses its numeric ID. Existing tokens issued before this change require a fresh login.

Registration constructs its token response from the exact newly inserted account before committing. It never reloads a potentially reused numeric ID afterward; deleting and recreating an account during registration cannot issue a token for the replacement account. Private API ownership applies to ordinary users and administrators alike: an administrator's token does not bypass another account's private chat/file checks. Administrative activity and account-management routes have their separate explicit administrator authorization, while library documents are intentionally shared with authenticated users. Regression tests cover altered IDs and filenames for lists, downloads, questions, pinning, deletion and uploads, plus registration during account-ID reuse. This follows [OWASP's IDOR guidance](https://cheatsheetseries.owasp.org/cheatsheets/Insecure_Direct_Object_Reference_Prevention_Cheat_Sheet.html).

The browser sends tokens only in authorization headers, including authenticated file fetches. Downloads/previews use short-lived blob URLs rather than credential-bearing URLs. Tokens use tab-scoped `sessionStorage`, and old persistent `localStorage` token entries are discarded. JavaScript can still access tab-scoped tokens; this does not provide HttpOnly-cookie protection against XSS. User-controlled metadata is escaped, executable previews are prevented, and requests reject cross-origin destinations and redirects. Remembered usernames are not authentication credentials.

## Server authority over browser input

The frontend's hidden buttons, disabled controls, selected chat, file picker, and input lengths are usability features. The server independently determines identity from the validated session and reads current roles/activity from the database. Client-supplied `user_id`, role headers, and upload metadata cannot override ownership or configured quotas. JSON request schemas allow only documented writable fields; administrator boolean fields reject string/numeric substitutes.

Resource IDs must be positive and fit the database's signed 64-bit range. JSON chat IDs require actual integers, so `true`, floating-point values and numeric strings cannot silently select a chat. Normal numeric IDs in URL/query strings remain supported. Invalid IDs never create, pin or delete chats, and listing uploads without a filter is read-only. Private document questions must match the document's stored chat; omitting the chat selects its existing association. Unassigned legacy documents can be attached only to an owned chat with available document capacity, checked again inside the write transaction.

Private resource reads check ownership and the original account's active session in the same database query. Writes recheck the original account/session under the database write lock, including administrator operations. Private AI calls release database transactions while waiting on the provider, then recheck the account, session, resource ownership and chat generation before saving or returning an answer. A logout, account deactivation/deletion, deleted document, or deleted/recreated chat cannot cause a stale reply to be written into another record. Server-generated chat generations are backfilled for older databases on initialization, without changing their visible IDs. Rejected personal-document questions do not leave partial question/answer history, and rejected uploads do not create empty implicit chats.

Regression tests send direct API requests with forged roles/owners, invalid IDs, extra/internal fields, invalid languages, oversized questions and bypassed browser upload limits. They also change accounts/chats while a mocked AI response is pending. Normal login, account administration, uploads, downloads, chat actions and caching are tested alongside these denial cases.

This follows OWASP's [authorization guidance](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html), [input validation guidance](https://cheatsheetseries.owasp.org/cheatsheets/Input_Validation_Cheat_Sheet.html), and [mass assignment guidance](https://cheatsheetseries.owasp.org/cheatsheets/Mass_Assignment_Cheat_Sheet.html).

## Provider keys and logs

Keep `GROQ_API_KEY`, JWT signing keys, database passwords, and TLS private keys in deployment secrets or untracked local files. Never put these values in frontend JavaScript, committed configuration, URLs, screenshots, or support logs. The application does not modify or publish the existing `.env`. Use least-privilege provider credentials and rotate them through the provider if they are exposed; signing-key rotation invalidates access tokens immediately. Account password/role/status changes and logout revoke account tokens through the session version.

Groq SDK and LangChain clients use the fixed official `https://api.groq.com` destination, certificate verification, and disabled redirects. Insecure environment overrides cannot redirect the provider key to another destination. Provider errors return generic messages; application error diagnostics omit exception text, query contents, passwords and API keys. Avoid enabling SDK debug logging in production. Uvicorn access logging is disabled by the direct entrypoints; add `--no-access-log` when using the CLI if an upstream system could include credentials in URLs.

## Rate limiting

Both server entrypoints enforce shared request quotas, including failures. IP limits run before body parsing and account limits run after authentication. Successful cached AI answers still count. Scheme query aliases, personal-document questions and Web Based Assistant messages share the AI budget. Dashboard, personal-document and administrator uploads share the upload budget. User/admin login aliases share IP and submitted-username budgets. Changing tokens, logging in again, selecting another chat or using the other server does not reset an account's allowance.

| Operation | Per IP | Per authenticated account |
| --- | --- | --- |
| All API requests | 300/minute | Additional operation limits below |
| Login, including admin login | 20/minute; 100/hour | 30/15 minutes per submitted username, including unknown names |
| Registration | 5/hour; 20/day | Not applicable |
| Username availability | 30/minute | Not applicable |
| AI questions | 60/minute; 600/hour | 10/minute; 100/hour; 500/day |
| Upload attempts | 30/minute; 300/hour | 10/minute; 100/hour |
| Authenticated writes, including chat creation | General API IP limit | 60/minute, in addition to AI/upload limits |

Each counter uses a fixed window beginning with its first accepted request; all applicable windows must permit the request. HTTP 429 responses include an integer `Retry-After` and `Cache-Control: no-store`. Failed requests are not refunded. Bodies that cannot reach authentication still consume the applicable IP quota. Static assets, login pages, health checks and OPTIONS requests are excluded. Logout is excluded from the authenticated-write allowance; the general IP limit still applies. Temporary throttling or server outages do not erase browser session credentials.

Counters use atomic SQLite transactions in a separate local file, defaulting to `<project>/data/rate_limits.sqlite3`. They survive restarts and are shared across workers and both applications that use that file. Configure `RATE_LIMIT_DB_PATH` to the same absolute path for every process. The application creates the file lazily on the first limited request; keep its directory writable by the application and private. No new package or service is required. This backend supports processes on one host; multiple application hosts need a central limiter or enforcement at a shared gateway rather than separate SQLite files.

Expired counters are removed on access. At most `RATE_LIMIT_MAX_BUCKETS` counters (default 100,000) are retained; a full, locked or unavailable store fails closed with a generic HTTP 503 and `Retry-After: 1`. Counter keys contain hashes of identities rather than raw addresses or usernames; no tokens, questions or uploaded contents are stored. Hashes are identifiers, not an anonymity guarantee. Each database operation has a bounded lock wait, and middleware runs SQLite work outside the event loop. All checks within one stage update atomically; an account-stage denial can still consume its preceding IP allowance.

Client IP comes from the ASGI server's client address. The limiter does not parse `X-Forwarded-For`, `X-Real-IP` or similar headers. Retain the exact trusted-proxy configuration described above; otherwise all traffic behind a proxy shares its IP allowance. `.env.example` lists every `RATE_LIMIT_*` setting. Limits must be positive integers; restart after changes and tune them for expected traffic, including users sharing an IP. Application quotas complement upstream connection/traffic limits and provider spending controls, following [OWASP API resource-consumption guidance](https://owasp.org/API-Security/editions/2023/en/0xa4-unrestricted-resource-consumption/).

## Input validation and displayed content

Shared validation applies to login/registration names, administrator account fields, username lookups, scheme questions, personal-document questions and Web Based Assistant messages. Usernames remain 1–255 characters; questions remain 1–8,000 characters; email fields are bounded and parsed as email addresses. Limits apply before trimming, so oversized whitespace cannot bypass them. Library title/category/description limits are 255/100/1,000 characters and are also enforced in the storage service.

Unsafe control characters, lone surrogates and invisible formatting controls such as bidirectional overrides are rejected before trimming. Single-line fields and filenames reject line separators; prose permits newlines and tabs. Hindi, other Unicode text, Indic joiners, emoji, ordinary punctuation and literal markup remain supported. Passwords are opaque strings: existing length limits apply and their contents are never trimmed, normalized or rewritten. Uploaded file contents are validated by type and remain byte-preserved.

The UI displays user, database and AI text using text nodes or encoding for its HTML context. Resource identifiers are passed through inert data attributes and event listeners rather than inserted into executable inline handlers, and URL segments are encoded. Markdown rendering escapes raw HTML and restricts link schemes; supported headings, lists, tables and code formatting remain available. The application does not offer arbitrary user-authored HTML. Literal `<script>` text may be stored as text, but it is never intentionally treated as executable markup. Storage-wide HTML escaping would corrupt data and is not used.

These controls follow OWASP's [input-validation guidance](https://cheatsheetseries.owasp.org/cheatsheets/Input_Validation_Cheat_Sheet.html) and [context-specific XSS prevention guidance](https://cheatsheetseries.owasp.org/cheatsheets/Cross_Site_Scripting_Prevention_Cheat_Sheet.html). Regression tests exercise unsafe controls, oversized input, hostile HTML/attributes/URLs, literal SQL-looking names, Hindi, and normal document/chat interactions.

## CAPTCHA on public authentication forms

Cloudflare Turnstile is integrated but disabled by default so development and existing clients keep working without provider credentials. Create a managed Turnstile widget for your actual frontend hostnames, then set deployment secrets and restart both application processes:

```dotenv
CAPTCHA_ENABLED=true
TURNSTILE_SITE_KEY=<public-widget-site-key>
TURNSTILE_SECRET_KEY=<private-widget-secret-key>
TURNSTILE_ALLOWED_HOSTNAMES=gramsevak.example.com
CAPTCHA_LOGIN_THRESHOLD=3
```

Replace the placeholders locally or in deployment secrets; never paste the secret into frontend files or commit it. Include every hostname used for the user and admin login pages, without schemes, ports, or wildcards, and allow those hostnames in Cloudflare's widget settings too. Enabled CAPTCHA refuses startup with missing keys or an empty/invalid hostname allowlist. Public Cloudflare testing keys are rejected in production and staging. Leaving `CAPTCHA_ENABLED=false` explicitly leaves this optional control inactive.

When enabled, registration requires a fresh token. User, administrator, and legacy administrator logins require a challenge starting at the third attempt in either the submitted-username counter (15 minutes) or source-IP counter (one minute), whichever reaches the threshold first. These counters include successful and failed attempts, are shared across workers/entrypoints, and do not reset when switching login URLs. Existing rate limits continue to apply. CAPTCHA does not appear on chat questions, uploads, private APIs, or ordinary initial logins.

`GET /api/auth/captcha-config` exposes only enabled state and the public site key. The browser lazily loads Cloudflare's fixed HTTPS widget script when a challenge is needed; with CAPTCHA disabled, no Cloudflare script is loaded. It submits the resulting `captcha_token` in the JSON authentication body, never in a URL or browser storage. Registration gets the challenge before credentials are submitted; adaptive logins can receive `captcha_required` and retry once after solving it. Clients making direct API calls must supply the same token when required.

Only the backend sends tokens and the private secret to the fixed HTTPS Siteverify endpoint. TLS verification is enabled, redirects and environment proxy overrides are disabled, calls have a five-second network timeout, and provider responses are bounded. Every submitted token is validated, including exact hostname and action (`register` or `login`); verification results are not cached. Turnstile enforces token expiry and single use. The backend does not forward the visitor IP in Siteverify requests. Invalid/expired/reused tokens are rejected; provider outages and invalid provider configuration fail closed with a generic 503 rather than bypassing the check. Token fields are excluded from model dumps and diagnostic representations.

This follows [Cloudflare's server-verification guidance](https://developers.cloudflare.com/turnstile/get-started/server-side-validation/) and OWASP's recommendation to use [CAPTCHA as a supplementary authentication control](https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html#captcha). The implementation is tested with mocked verification responses; live widget activation still requires your provider keys and hostname setup.

## Administrator audit trail

Administrator routes on both servers record successful account creation, account/role/status/credential changes, account deletion, and library publication/deletion. Only actual changes create events. Saving unchanged values, including the same password, does not create an event or revoke sessions. Reads, listings, downloads, system-health checks, audit refreshes, logins, denied requests, validation errors, and failed operations do not create audit events.

The `admin_audit_events` table is created automatically by normal initialization. Each record includes a server-generated event ID, UTC time, the verified actor ID and username snapshot, action, resource type/ID, outcome, HTTP status, and an allowlist of changed field names. Administrator/status flags include before/after values only when different. Credential changes record only the field name `credentials`; passwords, hashes, tokens, API keys, emails, filenames, request bodies/URLs, document contents, AI prompts/answers, and exception text are never copied into the log. Browser-supplied actor headers are ignored.

Successful account/document mutation records are inserted in the same SQL transaction as the change and deletion of excess history. An audit-write or retention failure rolls back those database changes and returns a generic 503; newly retained upload files are removed. Existing filesystem deletions are not transactional with SQL.

Interactive `python -m app.manage_admin` provisioning/password rotation and explicit startup bootstrap also record actual changes in their transaction, using `system:local-cli` or `system:bootstrap` as the maintenance source. Repeating provisioning with the same password and permissions creates no event and preserves existing sessions. Authorization for maintenance comes from operating-system/deployment access.

Use the **Audit Log** tab, or `GET /api/admin/audit-logs`, to see the latest 20 changes, newest first. API page sizes are restricted to 1-20; smaller pages can use `next_before_id` and `before_id`. Only active authenticated administrators can read the log, and displayed fields are encoded. There are no API endpoints for manually editing/deleting events. Deleting an account does not cascade-delete its retained history.

The database retains at most 20 events across all administrators and both servers. Older events are automatically deleted with each recorded change. Initialization and audit-log retrieval also remove legacy nonchange/failure entries and enforce this limit on existing history. This is a short recent-change history, not a permanent or tamper-proof security trail. Protect database access and backups. New administrator mutations must stage their audit with `record_admin_success` before commit, with accurate changed-field metadata for updates.

## Caching

Successful scheme answers are cached in server memory for five minutes by default. Both `/query` and `/api/query` reuse the same cache. Keys separate account ID, authentication version, exact trimmed question, language, retrieval mode, model and knowledge revision; keys contain a digest instead of raw question text or credentials. Authentication and current account checks run before every lookup. Cached answers are never shared between accounts, and expired/revoked tokens cannot access a warm cache. This scheme cache does not retain authentication data, private documents, personal-document answers, chat responses or admin responses. Web Assistant reply caching is described below. API HTTP responses remain `no-store`, even when their computation is cached on the server.

The scheme cache retains at most 256 answers and 16 MiB of encoded JSON payload, with at most 1 MiB per answer. Memory overhead for keys and bookkeeping is additional. It evicts the least recently used entries, expires old answers, returns independent copies, and avoids caching errors, empty answers and oversized results. Concurrent identical requests within one server process share one computation. Expiration cleanup is performed lazily on cache access. Restarting the server clears its scheme answers; this scheme cache is not written to disk or Redis.

Web Assistant JSON and streaming requests use an optional Redis completed-reply cache. Fresh web retrieval always runs before lookup. Keys use the `groq-web:v3` namespace plus a SHA-256 digest of account ID, authentication version, chat ID/generation, model, prompt, current evidence and language. First-question answers are account/chat scoped too. Cached values contain completed answers and expiry metadata, not bearer tokens, passwords or API keys. Answers may contain user-specific information and therefore require private Redis access. The service authenticates and resolves chat ownership before every request and rechecks authorization before saving a reply. Revoked sessions and deleted/replaced chats cannot reuse old cache entries.

The main Compose setup enables `GENERAL_REDIS_URL=redis://general-redis:6379/0`, runs Redis only on a dedicated internal network shared with the app, and publishes no Redis host port. Redis has no RDB/AOF persistence, a 64 MiB data limit, a 128 MiB container limit and `noeviction`; writes that cannot fit fall back rather than evicting another worker's coordination lease. Individual entries are limited to 128 KiB and expire after `GENERAL_CACHE_TTL_SECONDS` (default 300, bounded to 1-3600). Streaming keeps incremental drafts on misses, writes only a successful completed answer, and skips Groq generation on a matching hit. Streaming misses do not wait/coalesce with other generators; JSON requests retain their existing single-flight behavior. Outages cannot discard a completed answer, and existing application data stays authoritative in SQLite/filesystem storage. Scheme retrieval stays in memory; personal-document and administrator responses are not sent to Redis. The legacy `compose.redis.yml` remains for standalone host development; do not combine it with the main Compose file for public deployment. Remote/cloud Redis would additionally require its own authentication, TLS and network-access configuration.

Each worker has its own bounded cache. A shared SQLite revision counter changes in the same transaction as library uploads/deletions, so subsequent requests in every worker use a new cache key. Local Chroma SQLite/WAL file changes also change the key. Updates made directly to external Neo4j are reflected after the cache TTL; an ingestion/deployment process can identify a new knowledge release through `SCHEME_CACHE_VERSION`. `clear_scheme_cache()` clears a process's entries and prevents older in-flight computations from repopulating them. Changing knowledge during an already running request does not cancel that request.

Configuration in `.env.example`:

| Variable | Default |
| --- | --- |
| `CACHE_ENABLED` | `true`; set `false` to bypass and clear the local cache |
| `CACHE_TTL_SECONDS` | `300` |
| `CACHE_MAX_ENTRIES` | `256` |
| `CACHE_MAX_BYTES` | `16777216` |
| `CACHE_MAX_ENTRY_BYTES` | `1048576` |
| `SCHEME_CACHE_VERSION` | `1` |

Capacity and TTL settings are validated when the application starts; restart after changing them. Internal `scheme_cache.info()` statistics contain counts and byte totals, with no queries, keys or credentials, and are not exposed as a public API.

Public CSS, JavaScript and supported `/assets/` files use `Cache-Control: public, max-age=0, must-revalidate`, following [HTTP cache-control semantics](https://www.rfc-editor.org/rfc/rfc9111.html#name-cache-control). ETag/Last-Modified conditional requests receive bodyless `304 Not Modified` responses when unchanged, reducing repeat transfers while permitting immediate updates to unversioned assets. Authorized requests, attachments, partial responses, errors and files in private upload routes retain `no-store`, including filenames that look like JavaScript or stylesheets.

## Dependency maintenance

The installed Windows/Python 3.12 environment was audited on 2026-10-22 with `pip-audit` 2.10.1 against PyPI advisories. The baseline covered all 147 installed distributions and reported 136 entries (91 distinct advisory IDs) across 28 packages; duplicate upstream entries are retained in the raw report. Audit results are point-in-time checks of published Python package advisories, not a guarantee about all vulnerabilities or the operating system/Python interpreter.

The follow-up scan covered all 150 installed distributions: 5 entries (4 distinct advisories), all in ChromaDB, remain without a published fixed version. No packages were skipped or advisories suppressed. See the [package changes and remaining findings](security/DEPENDENCIES.md), with the complete machine-readable before/after reports.

`requirements-security.txt`, included by `requirements.txt`, sets minimum fixed versions for affected direct/transitive dependencies. `requirements.snapshot.txt` records exact versions in the tested Windows environment, including preexisting auxiliary packages. For the same platform/runtime, install the application with that snapshot as constraints:

```powershell
.venv/Scripts/python.exe -m pip install --upgrade pip
.venv/Scripts/python.exe -m pip install -r requirements.txt -c requirements.snapshot.txt
.venv/Scripts/python.exe -m pip check
```

To recreate the entire audited environment, install `requirements.snapshot.txt` as requirements in addition to `requirements.txt`. This is a version snapshot without artifact hashes; other platforms/extras must be resolved, audited, and tested separately. Never remove the security floors to make an incompatible dependency install. Review and regenerate the snapshot after intentional dependency changes.

JWT signing/verification uses PyJWT instead of `python-jose`, removing the latter and its unpatched `ecdsa` dependency from this environment. Existing properly signed HS256 compact tokens retain the same format, required claims, keys, account/session checks, and expiry policy. Password hashes do not change.

ChromaDB still has advisories without published fixed versions in the audit data ([pre-authentication code injection](https://github.com/advisories/GHSA-f4j7-r4q5-qw2c), [collection-update code injection](https://github.com/advisories/GHSA-36p7-vc44-83pf)). It is now excluded from `requirements.txt` and production retrieval. The optional `requirements-ingest.txt` environment therefore still has findings: do not expose it publicly or use it with untrusted databases. Offline/development collection selection uses `embedding_function=None`, inspects raw configuration/schema without instantiating model code, and rejects custom stored embedding functions. The application-owned SentenceTransformer explicitly uses `trust_remote_code=False`. These restrictions do not patch Chroma itself, and no advisory is hidden. Keep the original ingestion database and model cache operator-controlled.

Repeat the audit in an isolated tools environment so scanner dependencies do not modify the application:

```powershell
py -3.12 -m venv .venv-audit
.venv-audit/Scripts/python.exe -m pip install -r requirements-audit.txt
$applicationSitePackages = (& .venv/Scripts/python.exe -c "import sysconfig; print(sysconfig.get_path('purelib'))").Trim()
.venv-audit/Scripts/python.exe -m pip_audit --path $applicationSitePackages --strict --format json --output security/dependency-audit-current.json
```

An exit code of 1 means findings remain and must be reviewed; collection/network errors must also be resolved before accepting an audit. Run this before deployment, after package changes, and regularly for newly published advisories. Run the backend/frontend verification commands below after upgrades. This workflow follows [OWASP dependency management guidance](https://cheatsheetseries.owasp.org/cheatsheets/Vulnerable_Dependency_Management_Cheat_Sheet.html) and the [PyPA audit tool documentation](https://github.com/pypa/pip-audit).

## Upload rules

Dashboard uploads accept PDF, DOCX, TXT, MD, CSV, JSON, PNG, and JPEG. Administrator library uploads and personal-document questions accept the document formats; images cannot be parsed by the text extractor. Personal Doc Assistant uploads additionally accept binary Word 97–2003 `.doc` files. HTML, XML, executable files, arbitrary ZIP archives, and other unlisted types are rejected. A browser MIME type is not proof of file content.

Files are streamed in bounded chunks and retained only after successful validation. New files receive random UUID filenames independent of user-provided names. Hindi and other Unicode names are preserved as metadata. Private files and library files use separate `private` and `library` subdirectories under `UPLOADS_DIR`. Authenticated reads can still find existing files in the legacy upload directory. Do not expose any upload directory through a static file server or reverse-proxy alias.

Relative `UPLOADS_DIR` values always resolve from the project directory, regardless of the server working directory. Startup rejects storage overlapping the frontend directory or the resolved public `/assets` mount. Reads and writes reject linked `private`/`library` directories (including Windows junctions), and document paths reject symbolic file links. These checks preserve separation without moving existing uploads. Both servers expose only frontend assets as static files; private downloads require their owner, including when the caller is an administrator, while library downloads require authentication. No upload tree is publicly mounted. Deployment must also keep proxy/static-server aliases away from uploads and restrict filesystem access to the service account and authorized operators; application checks cannot configure another web server or Windows ACLs.

Validation checks include:

- PDF signature, parseability, encryption, page count, object complexity, and expanded stream sizes. Scripts, automatic actions, unsafe external actions, embedded files, and unsupported content filters are rejected.
- DOCX package structure, readable XML, archive traversal, duplicate entries, encryption, CRC integrity, entry count, expansion size, and compression ratio. Macros, embedded objects, XML doctypes/entities, and external relationships are rejected. This includes DOCX hyperlinks represented as external relationships.
- Personal DOC uploads validate the OLE container, Word header, selected Table stream, and every text-piece range. Password-protected documents, macro storages, embedded object streams, invalid ranges, and excessive complexity are rejected. Empty ObjectPool storage used by ordinary Word documents is permitted. Text extraction uses `olefile` and Microsoft's MS-DOC piece table without launching Office or fetching external links. It reads bounded body text (including Unicode/Hindi and saved field results); formatting, images/OCR, headers/footers, and text boxes are not extracted. Pre-Word-97 or RTF/HTML files renamed `.doc` must be saved as `.docx` first. Existing private upload limits, ownership, and byte-preserving downloads still apply.
- PNG/JPEG content format, image integrity, single-frame content, and pixel limits.
- Readable UTF-8 for text formats, JSON parsing, and CSV parsing.

These checks reduce common upload risks; they are not a malware scanner. Parsing untrusted documents still requires maintained dependencies and appropriate worker resource limits. Database ownership and quotas are checked before storing uploads; unsuccessful validation removes temporary files.

Default configurable limits:

| Environment variable | Default |
| --- | --- |
| `MAX_UPLOAD_BYTES` | 10 MiB per file |
| `MAX_REQUEST_BYTES` | 64 KiB for other request bodies |
| `MAX_AUTH_REQUEST_BYTES` | 8 KiB for login/registration bodies |
| `MAX_MULTIPART_OVERHEAD_BYTES` | 1 MiB beyond the file limit |
| `MAX_PDF_PAGES` | 300 |
| `MAX_PDF_DECODED_BYTES` | 30 MiB |
| `MAX_DOCX_ENTRIES` | 1,000 |
| `MAX_DOCX_UNCOMPRESSED_BYTES` | 30 MiB |
| `MAX_DOCX_COMPRESSION_RATIO` | 100 |
| `MAX_IMAGE_PIXELS` | 25 million |
| `MAX_CHAT_DOCUMENTS` | 10 |
| `MAX_USER_UPLOAD_FILES` | 100 |
| `MAX_USER_STORAGE_BYTES` | 100 MiB |
| `MAX_LIBRARY_DOCUMENTS` | 500 |
| `MAX_LIBRARY_STORAGE_BYTES` | 500 MiB |

All numeric limits must be positive integers. Request-body limits check both declared length and actual streamed bytes, including requests without `Content-Length`. Set equivalent or lower limits at the reverse proxy to reject oversized traffic before it reaches Python. Storage quotas are application checks rather than a filesystem sandbox; use deployment disk limits as appropriate.

## Reusable production Compose profile

`compose.yaml` has separate `local` and `production` profiles. Existing local
commands such as `docker compose up -d app` and `docker compose stop app` still
work; an explicit service name enables its profile. To start the whole local
stack, use `docker compose --profile local up -d app`. Do not run the two app
services against the same database at the same time.

The production profile is prepared for a Linux Docker server with a public DNS
hostname pointing directly to it. It does not publish or provision a server.
Before using it, configure the server's untracked `.env` using
`.env.production.example`: set `PUBLIC_DOMAIN` to the bare hostname and
`ACME_EMAIL` to your certificate contact address, generate independent signing
keys, and configure the provider credentials and any required graph service.
The production app receives `APP_ENV=production` and `ALLOWED_HOSTS=PUBLIC_DOMAIN`
from Compose. Keep registration disabled unless real CAPTCHA is configured.
Copy the existing database, private uploads and knowledge export to the intended
server paths, with service-account access and backups, before startup. The bind
mounts intentionally refuse to create missing data paths.

After choosing a host/domain, configuring DNS and allowing inbound TCP 80/443:

```powershell
docker compose stop app
docker compose --profile production config -q
docker compose --profile production up -d --build app-production proxy
docker compose --profile production ps
```

These are future deployment commands, not instructions to expose the current
development computer. Stop production with
`docker compose --profile production stop proxy app-production general-redis`.
Never use volume deletion as a troubleshooting step.

Only Caddy publishes ports. The app and Redis have no production host bindings.
Caddy runs as UID 10001 with a read-only root filesystem, dropped capabilities,
bounded resources, no administrative API, and separate persistent certificate
volumes. Its configuration is inline in Compose, so no separate Caddyfile is
required. HTTP requests receive 400 instead of forwarding submitted credentials
through a redirect; automatic certificate challenges remain available. HTTPS
requests have an 11 MiB body limit, with the application's tighter route limits
still applied. Caddy does not serve uploads or mount application secrets.

The dedicated backend subnet is `172.30.41.0/29`; Caddy is `.2` and the app is `.3`.
Uvicorn trusts forwarding headers only from `.2` and container loopback for the
health probe. Caddy replaces incoming forwarded client/protocol headers. If this
subnet conflicts with the future server, change its subnet, both static IPs,
Caddy's fixed upstream and Uvicorn's trusted address together. The fixed upstream
ensures proxy traffic uses the backend network rather than a shared egress IP.
Do not replace the trust list with `*`.
This setup assumes Caddy is the first public proxy. A CDN, managed ingress or
load balancer requires a separate review of peer trust and client-IP forwarding.

Certificates, public DNS, renewals, effective firewall rules, HTTPS response
headers and private-route denial must still be verified on the actual server.
The prepared profile cannot establish these facts before hosting is chosen.

### Container package advisory review (2026-10-28)

An OSV query of all 98 installed Python distributions in the current application
image returned no advisories. A Docker Scout scan of an in-memory package
inventory from the application and Redis images covered 225 package records,
including distro-specific Debian 12 and Alpine 3.21 packages and the installed
Python/Redis versions. This is an inventory-based scan, not a complete binary
analysis of bundled libraries. No scanner report file was retained.

The scan returned 24 distinct advisory records: 6 high, 3 medium and 15 low.
All were reported without a fixed version for the installed distro release.
The six high records were `util-linux` advisories CVE-2026-53613,
CVE-2026-78409, CVE-2026-78410, CVE-2026-78408, CVE-2026-53615 and
CVE-2026-76642. Debian's tracker describes local privileged mount/cgroup or
disk-probing conditions, not an established HTTP exploit in this application.
The application runs without root, capabilities, privilege escalation, block
devices or a Docker socket; its code does not dispatch mount/cgroup/disk tools.
These are relevant containment controls, not upstream patches or a clean scan.
Do not suppress these records. Recheck maintained base images and distro fixes
before release.

The new proxy was also scanned. Its stock binary used Go 1.26.8 and dependencies
with published HTTP/2/TLS fixes. The proxy build now uses Go 1.27.3, x/net 0.62.0,
chi 5.4.0 and go-jose/v4 4.1.6, all verified from the final binary's build info.
Removing unused curl/libcurl and their runtime dependencies removed the curl
findings. The resulting 23 Alpine package records retain one unfixed BusyBox
advisory, CVE-2025-60876. Its 148 Go module records retain two version-level
matches: GHSA-mgcc-cww5-fp2q for legacy go-jose/v3 3.0.5, which has no published
fixed v3 release, and GO-2026-5932 for the deprecated x/crypto/openpgp package.
An offline ELF/Go function-table inspection covered 59,908 functions and found
no linked OpenPGP functions: that module-level match does not affect the current
binary. Legacy JOSE functions are linked; exposure of its JWK parser still needs
an enabled-feature/source review. The selected public routes only reverse-proxy
to the application, and do not enable an ACME server or accept JWKs for Caddy
authentication. These facts are containment, not a patched v3 dependency. Both
scanner matches remain recorded. No public-release clearance is implied.
The custom proxy build downloads pinned upstream Go modules in its build stage;
Go's checksum verification remains enabled, and build tools do not enter the
runtime image. References:
[Debian util-linux tracker](https://security-tracker.debian.org/tracker/source-package/util-linux),
[Docker Scout CLI configuration](https://docs.docker.com/scout/how-tos/configure-cli/),
[OSV query API](https://google.github.io/osv.dev/api/#operation/OSV_QueryBatch),
[Go HTTP/2 advisory](https://pkg.go.dev/vuln/GO-2026-6603),
[legacy JOSE advisory](https://github.com/advisories/GHSA-mgcc-cww5-fp2q).

## Verification

Run the isolated tests without connecting to a production database or AI service:

```powershell
.venv/Scripts/python.exe -m unittest discover -s tests -v
node --test tests/test_frontend_auth.js tests/test_captcha_frontend.js
```

After configuring your actual TLS deployment, confirm that HTTPS succeeds, HTTP requests fail without redirects, unexpected Host headers are rejected, HSTS appears only over HTTPS, unauthenticated private APIs fail, and one user's token cannot download or modify another user's files or chats. Verify that both oversized requests and files with spoofed extensions fail without retaining files or creating database records.

The implementation follows the access-control, credential-transport, safe-error and upload principles in the [OWASP REST Security Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/REST_Security_Cheat_Sheet.html), [FastAPI Security Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/FastAPI_Security_Cheat_Sheet.html), [File Upload Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html), and [JWT Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/JSON_Web_Token_for_Java_Cheat_Sheet.html). Multi-host rate-limit infrastructure, live CAPTCHA provider configuration, external audit retention/immutable export and malware scanning are separate deployment work. Unpatched dependency findings and deployment-specific exposure require continued review; this is not a claim of complete OWASP compliance.
