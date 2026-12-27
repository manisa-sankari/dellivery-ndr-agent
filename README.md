# Dellivery NDR Rescue Agent

## Setup (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
```

## Run Tests

```powershell
cd backend
pytest -q
cd ..
```

## Run the Evaluator Locally

The evaluator mode is explicit and keeps the existing request/response contract.
TMS keys supplied in evaluator requests are held only in process memory; they
are not persisted, and existing conversations that need a TMS call must be
recreated after a server restart.

```powershell
$env:APP_ENV = "evaluation"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In evaluation mode, `POST /api/eval/conversations` continues to accept
`{"awb": "...", "tms_api_key": "..."}` and returns the same
`{"conversation_id": "...", "messages": [{"text": "..."}]}` shape. Do not use
this unauthenticated mode on a shared or publicly reachable host.
Opening an existing database clears the legacy `tms_api_key` column; rotate
any key previously stored there and handle old database backups/WAL files as
potentially containing that historical credential.

## Offline corpus evaluation

The local gold corpus is evaluated by the deterministic intent/entity
extractor only. It is not ingested into operational tables and does not call
an LLM, TMS, messaging provider, or database. It prints aggregate scores only;
customer text and field values are never included in the report.

```powershell
.\.venv\Scripts\python.exe scripts\evaluate_conversations.py
```

The report includes action-label accuracy, first-turn language detection,
exact date/slot/address/pincode field matches, invalid-pincode rejection, and
per-action/per-language slices. The default 85% action and 90% language gates
do not gate entity extraction; inspect those results separately. These are
corpus-label comparisons, not evidence of successful TMS writes or delivery.

## Production Authentication and TMS Credentials

Production is the default when `APP_ENV` is unset. It fails closed unless
`API_AUTH_SECRET` is configured with at least 32 bytes and server-side TMS
credentials are configured. All `/api/eval/*` routes require an
`Authorization: Bearer <JWT>` access token signed with HS256, with valid
`exp`, `iss`, `aud`, `sub`, and `tenant_id` claims. Tokens must be issued by a
trusted identity service; the application does not provide a token-issuance
endpoint.

Inject `API_AUTH_SECRET` and `TMS_TENANT_CREDENTIALS_JSON` from a secret
manager. The latter is a JSON object mapping authenticated tenant IDs to their
TMS keys. For compatibility with the hackathon evaluator, the existing
`tms_api_key` request field remains accepted, but production ignores its value
and resolves the key from the server-side tenant mapping. Because the legacy
field remains required, send a non-secret placeholder in production; never put
a raw production TMS key in that field.

## Operations Dashboard (M5)

The React/Vite dashboard lives in `frontend/` and consumes only the existing
tenant-scoped NDR intake and operator APIs. It does not issue JWTs or have a
login endpoint. Obtain a token from the trusted identity provider configured
for the backend; operator queue endpoints additionally require the signed
`operator` role. The dashboard keeps the token in tab memory only, so it must
be entered again after a reload or disconnect.

### Local-only dashboard demo

For a local demo without an external identity provider, use the separate
`local_demo` mode and an ephemeral signing secret. This mode requires
`LOCAL_DEMO_ENABLED=true`, refuses `API_AUTH_SECRET`, only serves requests
whose actual bound server address is loopback, and disables background
NDR polling and reminder scheduling. It is not a production authentication
option. The CLI signs a token locally and prints only the token; the backend
does not expose a token-issuance endpoint.

From the repository root, open PowerShell terminal 1. Create a throwaway
secret for this shell session, choose the tenant used by your local case data,
and generate a token:

```powershell
$env:APP_ENV = "local_demo"
$env:LOCAL_DEMO_ENABLED = "true"
$env:LOCAL_DEMO_JWT_SECRET = & .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
$env:LOCAL_DEMO_TENANT_ID = "local-demo"
$env:API_AUTH_ISSUER = "dellivery-local-demo"
$env:API_AUTH_AUDIENCE = "dellivery-ndr-agent-local-demo"
$env:NDR_POLLING_ENABLED = "false"
$env:REMINDER_SCHEDULER_ENABLED = "false"
$env:NDR_DB_PATH = (Join-Path $PWD "data\ndr_local_demo.db")
Remove-Item Env:API_AUTH_SECRET -ErrorAction SilentlyContinue
$token = & .\.venv\Scripts\python.exe scripts\generate_local_demo_token.py --expires-in-seconds 3600
Set-Clipboard -Value $token
```

Start the backend in that same terminal, bound specifically to loopback:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

Paste the clipboard token into the dashboard. The token expires after one hour;
generate a new one when needed. Keep the secret and token in memory only. In
`local_demo`, the interactive conversation endpoints use an in-memory mock TMS
adapter for reads and simulated writes; no external TMS HTTP client is used, and
client-supplied TMS credentials are rejected. Mock operations are explicitly
reported as simulated and do not update a real shipment.
### Offline local-demo data ingestion

The NDR seed workflow reads `data/ndr_events.jsonl` through the existing
tenant-scoped intake and conversation pipeline, using an in-process read-only
adapter. It makes no TMS network calls, uses no TMS credentials, and blocks TMS
writes. The 300 records in `data/sample_conversations.jsonl` are evaluation
fixtures and are not ingested into operational tables. The workflow does not
create operations cases without a real workflow escalation condition.

Dry-run is the default and does not create or modify a database. The CLI
targets only the separate `data/ndr_local_demo.db` database for the
`local-demo` tenant; it refuses to target `data/ndr_agent.db` or a database
containing rows for another tenant. Repeated apply runs are idempotent.

From the repository root in PowerShell, inspect the proposed load and then
explicitly apply it:

```powershell
.\.venv\Scripts\python.exe scripts\ingest_local_demo.py
.\.venv\Scripts\python.exe scripts\ingest_local_demo.py --apply
```

In PowerShell terminal 1, select that database and start the local-demo backend
on loopback. Keep the token secret in the current shell:

```powershell
$env:APP_ENV = "local_demo"
$env:LOCAL_DEMO_ENABLED = "true"
$env:LOCAL_DEMO_JWT_SECRET = & .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
$env:LOCAL_DEMO_TENANT_ID = "local-demo"
$env:API_AUTH_ISSUER = "dellivery-local-demo"
$env:API_AUTH_AUDIENCE = "dellivery-ndr-agent-local-demo"
$env:NDR_POLLING_ENABLED = "false"
$env:REMINDER_SCHEDULER_ENABLED = "false"
$env:NDR_DB_PATH = (Resolve-Path .\data\ndr_local_demo.db).Path
Remove-Item Env:API_AUTH_SECRET -ErrorAction SilentlyContinue
$token = & .\.venv\Scripts\python.exe scripts\generate_local_demo_token.py --expires-in-seconds 3600
Set-Clipboard -Value $token
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In PowerShell terminal 2, start the frontend from the repository root:

```powershell
cd frontend
if (-not (Test-Path .env.local)) { Copy-Item .env.example .env.local }
npm ci
npm run dev
```

Paste the clipboard token into the dashboard. The token expires after one
hour. Local-demo polling and reminder scheduling stay disabled; recorded
outbound attempts are not treated as delivered. The dashboard displays only
records persisted for the configured tenant.

In PowerShell terminal 1, set `API_AUTH_SECRET` and
`TMS_TENANT_CREDENTIALS_JSON` from your local secret manager, then start the
backend in production mode. NDR polling is optional and disabled by default:

```powershell
$env:APP_ENV = "production"
# Optional: enable read-only NDR polling for configured tenant credentials.
$env:NDR_POLLING_ENABLED = "true"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In PowerShell terminal 2, start the frontend:

```powershell
cd frontend
Copy-Item .env.example .env.local
# For a different backend, update VITE_API_PROXY_TARGET in .env.local
npm install
npm run dev
```

During development, leave `VITE_API_BASE_URL` empty so Vite proxies `/api`
requests to `VITE_API_PROXY_TARGET`; this avoids requiring a permissive backend
CORS configuration. The backend does not currently enable CORS. In deployment,
serve the frontend and API behind the same origin, or configure an approved
CORS policy at the hosting/reverse-proxy boundary before setting
`VITE_API_BASE_URL` to a separate API origin.
The backend NDR poller is disabled by default; enable it with
`NDR_POLLING_ENABLED=true` and configure tenant credentials if the dashboard
should display newly polled events. A disabled poller does not prevent already
persisted intake records from being displayed.
The tenant-scoped `GET /api/ops/metrics` API supplies aggregate intake,
conversation, confirmed-contact, and operator-case counts. A message is a
confirmed contact only when the configured provider reports confirmed
delivery; the local recording-only adapter never does. The dashboard does
not calculate a delivery rescue rate because no verified delivery outcome
source is configured. Operator case detail shows application intake and
conversation activity, not carrier scan history; the TMS timeline response
shape is undocumented and has not been live-verified. The NDR list endpoint
is capped at 500 recent events; its frontend filters and pagination apply
only to that returned page and do not claim to show the full 2,000-event
history. No customer-message sending control is included in the dashboard.

### Optional tenant-scoped brand policy

`NDR_TENANT_BRAND_CONFIG_JSON` accepts non-secret communication settings
keyed by tenant ID and case-insensitive brand key. It can override the
displayed brand name and tone, restrict supported languages, and restrict
business actions. Missing configuration preserves the current supported
behavior. Opt-out handling remains available regardless of configuration;
disallowed actions are escalated instead of written.

```powershell
$env:NDR_TENANT_BRAND_CONFIG_JSON = '{"local-demo":{"boAt":{"brand_name":"Aster","tone":"formal","allowed_actions":["reattempt"],"supported_languages":["en","hi"],"default_language":"en"}}}'
```

Keep this setting free of secrets. Configuration is resolved by both tenant
ID and brand key; one tenant's policy is never used for another tenant.

Frontend checks:

```powershell
cd frontend
npm run typecheck
npm test
npm run build
```

## TMS Retry, Rate Limit, and Recovery

The client uses bounded exponential backoff with jitter for transient reads,
honors `Retry-After` up to `TMS_MAX_RETRY_AFTER_SECONDS`, and defaults to three
retries (`TMS_MAX_RETRIES`, configurable from 0 to 10). `TMS_BACKOFF_JITTER`
defaults to `0.2` and accepts values from 0 to 1. Only explicit 429 rejections
may retry a write with its original idempotency key. A write timeout or 5xx
response is treated as uncertain and is not resubmitted automatically.

All TMS client instances in one process share a sliding-window limiter set to
28 requests per minute, below the sandbox's 30-request limit. This is
process-local, not distributed: multiple workers or application replicas do
not share a limit. For multi-worker deployment, use a single worker or add a
shared limiter before scaling. Uncertain writes remain in the SQLite outbox;
automatic reconciliation is not enabled because the TMS documentation does
not define how an applied write appears in shipment reads. They require a
verified read-based recovery path or operator review before any retry.

## Automated NDR Intake

The background poller uses only the documented `GET /v1/ndr` endpoint with
`status=open`, and follows its paginated `next_page` values. It is disabled by
default; set `NDR_POLLING_ENABLED=true` to start it during application
lifespan. `NDR_POLLING_INTERVAL_SECONDS` defaults to 60. Configure
`TMS_TENANT_CREDENTIALS_JSON` for each tenant to be polled. Polling is
single-process; deploy one polling worker per database unless distributed
coordination is added.

Each tenant is fully scanned from page 1 on every cycle because the TMS API
does not document a delta cursor. A tenant checkpoint advances only after the
complete page scan. Discovered events and processing states are stored in the
same SQLite database as conversations. Intake is idempotent by tenant and NDR
ID, and conversation creation is independently idempotent by tenant and NDR
ID to recover a crash after conversation creation but before intake completion.
Expired processing leases are requeued (default five minutes). Failed events
are retried on later polls; incomplete or unsupported records are retained as
`invalid` and do not create conversations.

`GET /api/ops/ndr-intake` exposes tenant-scoped checkpoint and event status
in production and explicitly enabled `local_demo` mode, and requires a
verified tenant JWT. It is not available in unauthenticated evaluation or
development modes. It does not expose customer messages or credentials.

## Durable Reminders and Human Operations

The SQLite-backed reminder worker starts with the FastAPI lifespan unless
`REMINDER_SCHEDULER_ENABLED=false`. Development defaults are a 60-second
initial wait, a 120-second response window after confirmed reminder delivery,
a 5-second scheduler interval, and a 300-second delivery lease. Override these
with `REMINDER_INITIAL_WAIT_SECONDS`,
`REMINDER_RESPONSE_TIMEOUT_SECONDS`,
`REMINDER_SCHEDULER_INTERVAL_SECONDS`, and
`REMINDER_DELIVERY_LEASE_SECONDS`. All persisted scheduler timestamps are UTC.

The worker schedules one reminder per persisted waiting generation. A customer
reply advances that generation and cancels the old pending reminder/escalation.
SQLite transactions claim due jobs and recheck the conversation state,
generation, customer messages, and human ownership immediately before delivery.
A confirmed delivery starts the response timeout; no response creates one
idempotent `no_response` operations case. Explicit failure, uncertain delivery,
TMS failure, customer-requested handoff, and AI uncertainty use distinct queue
reasons. An uncertain delivery is not retried automatically.

There is no WhatsApp/SMS provider configured. The default
`RecordingMessagingAdapter` keeps local attempted messages and returns
`recorded`, never `confirmed`; these attempts are persisted with their delivery
status and are not represented as delivered. A reminder without confirmed
delivery does not start the no-response response window; it creates a
delivery-related human case instead. Initial and operator messages use the same
adapter boundary. Evaluator responses and deterministic conversation behavior
remain unchanged.

Production `/api/ops/cases` endpoints are tenant-scoped and require a verified
JWT whose signed `roles` claim contains `"operator"`. The trusted token issuer
must enforce that role; a tenant claim alone is not operator authorization.
The application does not issue operator identities or roles. Operators claim
cases using their JWT subject. Release without resume leaves AI paused; resuming
must be explicitly requested and creates a new waiting generation so stale
jobs cannot run. Conversation history returned to operators masks known PII;
AWB/NDR references remain visible for operations.

The case queue supports status tabs, AWB/NDR search, and offset pagination.
Operators may claim a pending case for themselves or assign an unclaimed
pending case to another operator identity; active assignments cannot be
silently reassigned. Case detail includes the linked conversation and
tenant-scoped audit events. Internal notes are stored in the audit trail and
never added to customer conversation messages. Resolving a case requires one
of `customer_guidance_provided`, `follow_up_scheduled`, `issue_resolved`,
`no_action_required`, or `duplicate_case`; none represents a confirmed
delivery. Assignment, notes, status changes, and resolution outcomes record
the acting operator and timestamp.

The scheduler and default adapter are designed for one application process
using one SQLite database on local storage. SQLite transactions protect job
claims, but there is no distributed scheduler coordination or external
delivery-provider idempotency contract. A process crash after a send begins but
before confirmation is persisted leaves the job `uncertain` and requires
operator review. No real customer messages are sent by the provided adapter.

For a quick local scheduler smoke test, use short intervals while retaining the
recording-only adapter. Start the server in one PowerShell terminal:

```powershell
$env:APP_ENV = "evaluation"
$env:NDR_DB_PATH = "$PWD\data\m4-smoke.db"
$env:REMINDER_INITIAL_WAIT_SECONDS = "5"
$env:REMINDER_RESPONSE_TIMEOUT_SECONDS = "10"
$env:REMINDER_SCHEDULER_INTERVAL_SECONDS = "1"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

In another terminal, run the suite:

```powershell
.\.venv\Scripts\python.exe -m pytest backend\tests -q
```

The app's default database is under `data/`; set `NDR_DB_PATH` to an isolated
temporary SQLite path when testing persisted jobs. Production operator APIs
still require production JWTs with the explicit operator role.

## External LLM Privacy Boundary

Customer messages are processed by the deterministic local intent extractor
first. Address updates, STOP/opt-out messages, unclear or unstructured messages,
and messages with unsupported reason codes do not trigger an external LLM call.
When an LLM is configured for a supported deterministic result, its user input
is a fixed JSON object containing only an allowlisted reason code, intent and
language enums, a delivery-slot enum, booleans, and allowlisted missing-field
names. The original customer text and extracted address, landmark, pincode,
name, phone, AWB, dates, and other customer values are never included.

The deterministic intent and extracted values remain authoritative: the LLM
can only confirm the same intent and cannot supply address data, slots, dates,
or confirmation signals. If safe structured input cannot be built or the LLM
request or response fails, processing falls back to the deterministic result.
`mask_pii()` is best-effort sanitization for local uses; it is not the security
boundary for outbound LLM requests.

## TMS Sandbox Probe & Pilot Pack Inspection

1. Create a sandbox tenant once (saves response to `.env`, git-ignored):

```powershell
python scripts\probe_tms.py create-tenant <team-name>
```

2. Add your `TMS_API_KEY` to `.env`, load it into your PowerShell session, and run read-only checks:

```powershell
Get-Content .env | ForEach-Object {
    if ($_ -match '^\s*([^#][^=]+)=(.*)$') {
        Set-Item -Path "env:$($matches[1].Trim())" -Value $matches[2].Trim()
    }
}
python scripts\probe_tms.py read
```

3. Inspect a pilot pack ZIP (counts and missingness only, no raw PII):

```powershell
python scripts\inspect_pilot_pack.py data\<pilot-pack>.zip
```

Keep the pilot pack and any local SQLite databases in `data/` or outside the repo (git-ignored).

## Render Deployment (Free Tier, Single Web Service, Mock TMS Mode)

A single Render Free Web Service (`render.yaml`, `plan: free`, zero paid resources) builds the React frontend (`frontend/dist`) and serves both the SPA and FastAPI `/api/*` + `/health` endpoints on `0.0.0.0:$PORT` with same-origin requests (no Vite proxy or CORS needed).

- **Build Command:**
  `pip install -r backend/requirements.txt && npm --prefix frontend ci && npm --prefix frontend run build`
- **Start Command:**
  `uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port $PORT`
- **Health Check Path:** `/health`
- **Ephemeral SQLite Storage (`/tmp/ndr_agent.db`):** Render's Free tier has no persistent disk. The app initializes all SQLite tables on startup at `/tmp/ndr_agent.db`, and data resets whenever the service restarts or spins down after inactivity. Existing local databases in `data/` are never modified or committed.
- **Demo Dataset (`backend/app/fixtures/demo_ndr_events.jsonl`):** The original 2,000-event pilot dataset (`data/ndr_events.jsonl`) remains private and git-ignored. For Render Free, `MOCK_TMS_MODE=true` loads the committed 12-record **synthetic** demo fixture (`backend/app/fixtures/demo_ndr_events.jsonl`, clearly labeled `synthetic_demo: true`, with fictional names, `+9190000000xx` phones, and `SYNTH-AWB-*` IDs) and runs idempotent startup intake (`NDRPollingService.poll_once()`), so restarts never duplicate records.
- **Required Environment Variables:**
  - `APP_ENV=production`
  - `MOCK_TMS_MODE=true` (enforces in-memory `LocalMockTMSAdapter` + `RecordingMessagingAdapter`; zero external TMS writes or real customer messages)
  - `MOCK_TMS_TENANT_ID=local-demo`
  - `PUBLIC_DEMO_ENABLED=true` (enables rate-limited `POST /api/demo/session` issuing short-lived `local-demo` JWTs for hackathon judges; disabled by default)
  - `NDR_DB_PATH=/tmp/ndr_agent.db`
  - `NDR_POLLING_ENABLED=false`
  - `REMINDER_SCHEDULER_ENABLED=false`
  - `API_AUTH_ISSUER=dellivery-ndr-agent`
  - `API_AUTH_AUDIENCE=dellivery-ndr-agent-api`
  - `API_AUTH_SECRET=<32+ byte random secret>` (set in Render Dashboard, never commit)
  - `CORS_ALLOW_ORIGINS=` (leave empty for same-origin; set only if hosting frontend separately)

### Generate a Demo JWT Locally

Generate a short-lived demo operator JWT **locally** (using the same `API_AUTH_SECRET` configured in Render; the backend never exposes a token-issuance endpoint):
```powershell
$env:API_AUTH_SECRET = "<your-render-API_AUTH_SECRET>"
$env:MOCK_TMS_TENANT_ID = "local-demo"
$token = & .\.venv\Scripts\python.exe scripts\generate_demo_token.py --expires-in-seconds 3600
Set-Clipboard -Value $token
```
Paste the token into the deployed dashboard's token input.

### Using the Customer Chat & Operations Dashboard on Render Free

1. Open your deployed Render URL and click **Enter Public Demo** (no manual JWT generation needed when `PUBLIC_DEMO_ENABLED=true`; or paste an operator JWT).
2. **Overview (`/`) & NDR Events (`/ndrs`):** Confirm the 12 synthetic demo shipments (`SYNTH-AWB-001`–`SYNTH-AWB-012`) are seeded.
3. **Customer Chat (`/chat`):**
   - **Customer Unavailable (`SYNTH-AWB-001`):** Click *Start conversation*, reply `Tomorrow evening`, then `Yes` to simulate a re-attempt write.
   - **Address Issue (`SYNTH-AWB-005`):** Click *Start conversation*, reply `Flat 42, Demo Park, near City Library, 560038`, then `Tomorrow morning`, then `Yes` to simulate both address and re-attempt writes.
   - **Wrong Order Escalation (`SYNTH-AWB-009`):** Click *Start conversation*, reply `I never ordered this!` — it escalates to **Operations queue (`/queue`)** without writing RTO.
4. **Operations Queue (`/queue`) & Conversations (`/conversations`):** Claim the escalated case, add an internal note, and resolve it with an explicit outcome.
