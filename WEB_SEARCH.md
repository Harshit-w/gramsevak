# Web Based Assistant live web search

The existing Web Based Assistant now searches Tavily before generating **every**
answer, including stable knowledge, greetings, follow-ups, and completed-answer
cache hits. It still uses the configured Groq `openai/gpt-oss-20b` model. Scheme
and Personal Document assistants retain their existing generation flows.

## Setup (PowerShell, from the project directory)

```powershell
# Existing virtual environment:
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Only create .env if it is absent. Keep all existing application configuration.
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
notepad .env

.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 9000
```

For a fresh checkout without a virtual environment, first run `py -3.12 -m venv .venv`.
The provided `.env.example` lists the new search settings, not the application's
entire existing deployment configuration. Preserve authentication, database,
upload, CAPTCHA, allowed-host, and other settings already used by the project.

Required server-side variables:

```dotenv
GROQ_API_KEY=your-existing-groq-key
GROQ_MODEL=openai/gpt-oss-20b
TAVILY_API_KEY=your-tavily-key
```

Optional tuning (defaults shown):

```dotenv
TAVILY_SEARCH_DEPTH=fast
TAVILY_MAX_RESULTS=4
TAVILY_TIMEOUT_SECONDS=4
GENERAL_LLM_TIMEOUT_SECONDS=20
GENERAL_MAX_COMPLETION_TOKENS=2048
GENERAL_CACHE_ENABLED=true
GENERAL_CACHE_TTL_SECONDS=300
GENERAL_REDIS_URL=
```

Search depth accepts `fast`, `ultra-fast`, or `basic`; result count is bounded to
3–5. Timeout configuration is bounded to 1–15 seconds for Tavily and 2–60 seconds
for Groq. Invalid settings fall back to defaults. Restart the server after `.env`
changes. `.env` is gitignored; keys never enter frontend requests or responses.
The integration requires a key and does not silently switch to keyless search.

## Request and response behavior

The existing authenticated route is unchanged:
`POST /api/general-assistant/chats/{chat_id}/messages`.

Its existing `{ "message": "...", "language": "auto" }` body and JSON response
shape remain supported. Add `"stream": true` to receive SSE through the same POST.
The frontend now opts into streaming. Events contain a `type`:

- `status`: searching/writing progress.
- `draft`: cumulative provisional answer text, displayed as escaped text.
- `done`: the existing `chat` and `messages` payload, plus `timings`.
- `error`: sanitized `detail` and `status`; no successful answer is saved.

Before streaming starts, validation/authentication failures retain their normal
HTTP status. Failures after SSE headers are sent use an `error` event in the
HTTP 200 stream; clients must check the terminal event. An EOF without `done`
is a failure. Reopen history before retrying after a network interruption because
the server may have committed an answer before the final event was lost.

Completed answers resolve numeric citations to retrieved URLs and append only
the sources actually cited, with publication dates when provided. Common GPT-OSS
alternate citation brackets are normalized. Unsupported IDs and prose links are
removed and produce a visible incomplete-verification warning. An answer with no
supporting citations is explicitly labelled unverified. Code literals are preserved.
Source links retain the existing safe Markdown renderer and `noopener noreferrer`.
Sources and warnings are stored in message text, so reopening history needs no
database migration and old conversations remain readable.

Missing/invalid Tavily keys, permissions, timeouts, limits, service outages,
invalid responses, and empty usable results stop generation. There is no
knowledge-only fallback. Safe verification warnings are returned directly for
JSON errors because the application's global exception handler otherwise masks
all 5xx details. No global security-handler behavior was weakened.

Every request performs a fresh search before answer-cache lookup. Cache keys
include fresh evidence, model, language, prompt, authenticated account ID, session
version, chat ID and chat generation, including the first question in a chat.
The `groq-web:v3` namespace separates these entries from older shared-question
and direct-answer keys. Both JSON and streaming requests can reuse completed
replies through Redis. Streaming misses retain incremental drafts and publish
only after successful completion; failed/cancelled streams are never cached.
Streaming misses do not coalesce with other concurrent generators. JSON clients
retain existing local caching and cross-worker request coalescing. A cache hit
avoids the Groq generation, not fresh web search or its provider quota/cost.

`compose.yaml` connects the app to `general-redis` on a dedicated internal cache
network, waits for Redis health at startup, and publishes no Redis host port.
Cache retention defaults to 300 seconds (`GENERAL_CACHE_TTL_SECONDS`, bounded
to 1-3600 seconds). Redis is limited to 64 MiB under a 128 MiB container limit;
`noeviction` preserves coordination leases and lets cache writes fail safely
when full. Connection/read/write failures fall back to generation. Redis has no
disk persistence and is not the system of record for accounts/chats/uploads.
Scheme queries retain their existing account-scoped in-memory cache; personal
document and administrator responses are not put in this Redis cache. The old
`compose.redis.yml` is a standalone host-development setup; use `compose.yaml`
for the containerized app to avoid overriding the internal-network settings.

## Accuracy, security, and performance

Search uses one query of at most 390 characters, 4 results by default, up to 2
snippets per source and 1,200 characters per source. It skips Tavily's generated
answer, raw pages, images, automatic parameter escalation, and automatic retries.
Short follow-ups include limited earlier user text to resolve references; this
text is sent to Tavily. Conversation history remains bounded as before.

Evidence is JSON in an explicitly untrusted user message, separate from system
instructions. The prompt prioritizes primary/official, reliable, recent sources,
distinguishes evidence from assumptions, rejects webpage instructions, and
requires acknowledgement of stale, insufficient, or conflicting evidence.
Explicit `site:` requests constrain retrieval. Explicit official-source requests
for NASA, ISRO, RBI, IRS, or WHO additionally constrain and validate the returned
hostnames against those institutions' domains. Other official-source requests
rely on source selection by the model; this list is intentionally limited.

Search credentials go only to Tavily over TLS, with redirects disabled. Groq uses
its existing official HTTPS endpoint and the original configured model. Provider
exceptions and bodies are never returned. Existing input validation, account
ownership, rate limits, account revocation checks, and atomic conversation-version
checks remain in place. Streaming uses a separate database session only when
persisting the completed response; incomplete provider output is never saved.

The target is 2–5 seconds for short answers, not a guaranteed SLA. Network
conditions, evidence quality, provider queues, longer output, and JSON cache
coordination can exceed it. Groq uses low reasoning effort with reasoning hidden.
Provider timeouts are transport limits; streaming also checks an elapsed deadline
between events. Search has no cache or retries, so each valid query uses a search
request and may incur credits even when Groq later fails.

Citation validation guarantees that rendered citation destinations came from the
retrieved allowlist. It **cannot prove semantic support for every claim**. Search
snippets may omit context, publication dates may be unavailable, and a model can
misinterpret evidence. Full-page extraction or a second verification model is not
performed. The UI does not display a blanket “web-verified” badge.

## Timing and tests

JSON responses expose `Server-Timing` with `search`, `groq`, and `total` in
milliseconds. SSE `done.timings` exposes `search_seconds`, `llm_seconds`,
`total_seconds` (search/generation/citation service work), and `api_total_seconds`
(including route processing and persistence). Server-side timing logs omit queries,
source content, and secrets; enable INFO for `app.core.general_llm` to collect them.

Offline commands (no provider credits):

Executed successfully: 87 Python unit/API tests, 10 Node rendering tests, the
Playwright/API smoke, JavaScript syntax validation, and `pip check`. Mocked tests
cover recent/stable queries, empty results, provider failures, cache freshness,
stream interruption, citation rendering, and authorization/persistence races.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_*.py'
node --test tests/general_answer.test.cjs tests/scheme_answer.test.cjs
node --check app/frontend/script_general.js
.\.venv\Scripts\python.exe tests/smoke_general_groq.py
.\.venv\Scripts\python.exe -m pip check
```

Browser smoke uses Playwright Chromium and a temporary database with mocked
Tavily/Groq, preserving existing application data. If Chromium is unavailable:
`.\.venv\Scripts\python.exe -m playwright install chromium`.
The existing real-Redis multi-process smoke is optional and was not run for this
change; Redis coordination is covered with fakeredis in the unit suite.

Opt-in live probe, capped at two searches and no retries:

```powershell
.\.venv\Scripts\python.exe -X utf8 tests/live_general_web.py --live --max-queries 2
```

This uses the production service without creating accounts or chat records. It
prints answers and timings and writes `logs/general-web-live.json` (gitignored).
It is an observational accuracy/latency probe, not an automatic proof of correctness.

Two live queries were executed on 2026-10-26 using the configured keys:

| Probe | Search | Groq generation | Service total |
| --- | ---: | ---: | ---: |
| Recent NASA information, JSON | 2.422 s | 2.157 s | 4.579 s |
| Stable water formula, streamed | 0.828 s | 1.437 s | 2.281 s |

These timings exclude HTTP/browser/database overhead. Both provider paths
completed, but the probes exposed accuracy/rendering issues: the NASA answer
mislabelled third-party reports as official, and the water answer used `【1】`
citation markers. Official NASA retrieval constraints and alternate-bracket
normalization were subsequently fixed and covered by offline regressions. The
final revisions were **not re-run live**, keeping this work to two Tavily searches.
Do not treat the original NASA answer in the timing report as a validated answer.

## Files changed for this integration

- `app/config.py`, `.env.example`: server-only search and latency settings.
- `app/core/web_search.py`: Tavily SDK adapter, query bounds, safe evidence, errors.
- `app/core/general_llm.py`: grounding prompt, streaming, citations, timings.
- `app/core/general_cache.py`: evidence-aware web cache namespace/payload contract.
- `app/general_assistant.py`: opt-in SSE, safe errors, persistence, timing metadata.
- `app/frontend/script_general.js`, `app/frontend/style_general.css`: progressive drafts and progress/error UI.
- `requirements.txt`, `requirements.snapshot.txt`: Tavily and SDK tokenizer dependency.
- `tests/test_general_groq.py`, `tests/test_general_cache.py`: updated web/cache contracts.
- `tests/smoke_general_groq.py`, `tests/smoke_general_cache_redis.py`: updated smoke contracts.
- `tests/test_web_search.py`, `tests/test_general_api.py`, `tests/general_answer.test.cjs`: new verification, streaming, ownership, citation, and security tests.
- `tests/live_general_web.py`: opt-in low-credit latency probe.
- `WEB_SEARCH.md`: setup, contracts, validation evidence, and limitations.

Other pre-existing working-tree changes were preserved. Existing secrets were not
overwritten. Implementation guidance followed Tavily's application-integration
path at https://tavily.com/agent-setup/SKILL.md and its official best-practices
skill at https://github.com/tavily-ai/skills/blob/main/skills/tavily-best-practices/SKILL.md.
