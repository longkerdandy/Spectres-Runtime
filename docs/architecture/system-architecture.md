# Spectres System Architecture

> Current implementation contracts and accepted Extension and Edge target designs
> for coding agents. Current behavior and future design are labeled separately.
> Last updated: 2026-12-22.

## 1. System Boundaries

- **Spectres Runtime**: agents, tools, built-in Extensions, deterministic
  Workflows, scheduled work, persistence, and APIs.
- **Spectres Web Client**: a separate static React/Vite SPA for chat and views.
- **Logto**: the sole authority for users, roles, role assignments, and tokens.
- **PostgreSQL**: Runtime, Logto, and future Edge persistence under separate
  ownership boundaries.
- **Edges**: independently deployed vertical services for external clouds,
  software intermediaries, or devices. No Edge service is currently implemented.

The **Target** sections below come from ADRs 0012 and 0013 and are not
implementation claims.

## 2. Current System Context

```text
Web Client ──AG-UI / Bearer JWT / REST──▶ Runtime / AgentOS
Web Client ◀──authorization code + PKCE── Logto
Logto ──Runtime API JWT─────────────────▶ Runtime
Runtime ──LLM / Kimi Web Search or Tavily / FTShare / csindex / Xiaomi APIs
Runtime ──Agno + custom tables──────────▶ PostgreSQL
Logto ──separate database───────────────▶ PostgreSQL
```

Current deployment is local/LAN. CORS is an explicit browser allowlist, not an
authentication boundary. Runtime verifies Logto tokens locally rather than
calling Logto per request.

## 3. Current Runtime

### 3.1 Agent, Conversation, and Tools

- One user-facing **Team Leader Agent** is exposed through AG-UI at `/agui`. It
  is an Agno `Agent`, not a Team or custom orchestration dispatcher.
- OpenAI-compatible and Gemini models are supported through typed configuration.
  PostgreSQL stores sessions/runs; the latest three history runs enter context.
- AG-UI maps `thread_id` to session id, pins the verified owner, and rejects
  cross-user thread writes. `forwarded_props.user_id` is not authoritative.
- A Runtime compatibility patch maps native model reasoning carried by
  `RunContentEvent` to AG-UI `REASONING_*` events and closes each reasoning span
  before a tool call or assistant text begins. Contentless run-content events do
  not open ordinary text messages; Agno's required empty parent remains only for
  tool calls that have no text parent.
- Built-in tools are Calculator, Shell, Website/page reading, and at most one
  optional web-search Toolkit. `WEB_SEARCH_BACKEND` explicitly selects `kimi`
  (the default) or `tavily`. The selected backend requires its own credential;
  an unselected backend is never registered or used as an automatic fallback.
  Tavily retains `basic` search depth.
- Stable tool names support Client renderers. Extension tools share the same
  Team Leader and return structured success/error envelopes.
- The Core Profile Toolkit adds four on-demand operations for searching the
  current owner's preferences, applying explicit statements, deleting explicit
  preferences, and recording bounded inferences. It derives ownership from
  verified `RunContext.user_id` and shares `PreferenceService` with the HTTP API.
- The Core Health Toolkit adds five read-only operations for composed current
  context, daily summaries, body measurements, sleep sessions, and workouts.
  It shares the HTTP query services, caps history pages at 100 items, and never
  calls a Provider or mutates Profile, preference, or health state.

### 3.2 Built-in Extensions

Extensions are trusted in-process capabilities discovered statically at startup.
Each can contribute Toolkits, REST routers, Agno Workflows, and declarative
system Schedules. They are not independent deployments, third-party sandboxes,
or Edges.

Implementation contracts:

- Registration is idempotent; invalid built-in code fails startup.
- `runtime_extension_states` persists global activation. Catalog reads require
  authentication; changes require `agent_os:admin`.
- Activation guards cover REST, Toolkit, Workflow, and scheduled execution
  without rebuilding AgentOS or restarting Runtime.
- Disabling preserves code, domain data, and native Schedule configuration.

See [Runtime Extensions](runtime-extensions.md) for layering and adapter rules.

### 3.3 ETF Grid Extension

ETF Grid is the reference vertical slice:

- Private append-only trade ledgers drive positions, cost basis, and P&L through
  owner-scoped replay.
- Shared forward-adjusted candles and index valuation support private daily grid
  signals and advised limit orders.
- `ETF_GRID_PORTFOLIO` supplies in-memory strategy definitions, not database
  configuration rows.
- REST and Team Leader tools cover status, trade recording/listing, shared sync,
  and current-owner recomputation.
- Deterministic Workflows separate shared-data sync from private recomputation.
  One unowned system Schedule handles sync; personal recompute Schedules use
  native CRUD and are never seeded.

### 3.4 Core User Profile

Runtime owns typed current basic information and independent preference entries
under `src/spectres/profile/`. `profile_basic` stores one current row per owner;
`profile_preferences` stores one current like/dislike per owner, bounded category,
and normalized subject. Neither table retains revisions or update attribution.

`GET/PATCH /api/v1/profile/basic` reads and partially upserts basic information.
Omitted PATCH fields remain unchanged, explicit null clears nullable fields, and
an empty read does not create a row. `POST/GET/PATCH/DELETE
/api/v1/profile/preferences` manages independent entries with bounded category
reads. `ProfileService` and `PreferenceService` are the sole writers; preference
normalization, explicit correction/reversal/deletion, and bounded inferred
create/note-merge rules live in the domain service rather than HTTP adapters.

Every route derives its owner from verified request identity, rejects internal
service identity, and remains self-scoped for administrators. Responses omit owner
ids and normalization keys; request validation errors do not reflect input values.
The JWT display name synchronized into Agno's User Directory remains identity
roster data, not the authoritative Runtime Profile.

`UserProfileQueryService.health_context()` composes birth date and sex from
`profile_basic`, unified height/goals from Core health, and the latest non-deleted
historical weight. Its typed result excludes provider payloads, source identities,
and synchronization metadata. Agent preference reads are bounded to a declared
category with optional normalized-subject and sentiment filters. Explicit Agent
writes may create, correct, reverse, or delete one owner-matched entry; inferred
writes may only create a missing entry or merge concise same-sentiment context.
The service rejects inferred reversals, and no Agent Tool writes basic
information, health data, arbitrary attributes, or generic learning records.
Automatic extraction, background learning, prompt-context injection, and Profile
or health writes through Agent Tools remain future work.

### 3.5 Mi Health Extension and Core Personal Health

Mi Health is a built-in Extension with owner-scoped China-region Xiaomi account
binding. It provides QR challenges and approval polling, encrypted credential and
transient polling-URL storage, bounded `passToken` renewal, atomic session
rotation, and a signed Profile connectivity check. Every route derives identity
from the verified Runtime user and uses the shared global activation guard.

Core owns provider-neutral personal health contracts, models, ingestion, and
queries under `src/spectres/health/`. Five `health_*` tables store one unified
current context per owner, one canonical daily summary per owner/day, raw sleep
sessions, body measurements, and workout summaries. Basic Profile exclusively
owns birth date and sex; current weight is an owner-wide latest-history query
with stable provider/source tie-breakers rather than a duplicated current field.

Mi Fitness is the first adapter and supplies the server-assigned `mi_fitness`
provider id; Core never imports Xiaomi code. Current fields update independently,
while activity, heart-rate, SpO2, and sleep reports replace their complete metric
group without touching unrelated groups or summing reports. Comparable domain
timestamps and stable provider/source ties make corrections deterministic.
Cross-provider reports without comparable ordering preserve the canonical group,
retain their namespaced provider/raw contribution, and count an unresolved
conflict. History upserts retain deterministic source identities, and ordinary
queries exclude provider tombstones.

`GET /api/v1/health/context` composes Basic Profile demographics, current health
context, and latest non-deleted weight. Four additional Core routes under
`/api/v1/health` read bounded daily-summary, body-measurement, sleep-session, and
workout pages with inclusive filters, stable reverse-chronological ordering,
totals, and limit/offset pagination. `HealthQueryService` converts canonical rows
into allowlisted contracts before either HTTP or Agent adapters receive them;
responses exclude owner ids, Provider/source identities, raw payloads, metadata,
tombstones, and synchronization timestamps. Missing measurements remain null and
genuine zero activity remains zero. These Core reads use only verified ownership,
remain self-scoped for administrators, and are independent of Mi Health binding,
activation, and Provider availability. They perform no mutation or Provider call.

`POST /api/v1/extensions/mi-health/sync` creates a current-process owner-scoped
run snapshot and returns `202` before bounded backfill or overlapping incremental
synchronization continues in a Runtime background task. One per-owner
`asyncio.Lock` is held for the complete execution; a duplicate start or active
unbind returns `409` without queuing, while different owners remain independent.
This coordination explicitly supports exactly one Runtime process and event loop,
not multiple workers or instances. `GET /sync/status` reads the volatile active
and latest terminal snapshots plus durable Extension-owned stream checkpoints
without contacting Xiaomi. Each stream-health item exposes
`last_successful_window_end` as the authoritative end of its last committed
data-coverage window, separately from operation timestamps. Pages complete in
memory before each window; Core health writes and the Mi Health checkpoint commit
atomically. Runtime restart clears active/latest snapshots without fabricating an
`interrupted` or terminal run; committed checkpoints and health records remain
authoritative, and only an explicit new request starts another synchronization.

Explicit unbinding is rejected while a run is active. Otherwise it atomically
deletes only that owner's binding, QR attempts, and Mi Health checkpoints, then
clears that owner's volatile snapshots. Core health history remains intact;
unbinding is disconnection rather than health-data deletion. Disablement also
preserves all data. Run and sync responses expose counts and safe state, never raw
health payloads or owner identifiers.

The Extension contributes one REST router and no Agent tools, Workflows, or
Schedules; the separate Core Health Toolkit only reads Core-owned data. Health
writes and recommendations, trend analysis, dense time series, non-China regions,
password/SMS login, and automated scheduled synchronization remain unimplemented.

### 3.6 Workflows and Scheduled Tasks

AgentOS polls `agno_schedules`, claims due rows with a PostgreSQL lease, and
fires one HTTP request per Schedule inside the Runtime process.

- Component targets run Agents/Teams/Workflows in the background and retain
  linked output. Ordinary HTTP targets succeed on 2xx and are admin-only.
- `agno_schedules`, `agno_schedule_runs`, and `agno_jobs` own framework state;
  domain results remain in Extension tables.
- Leases do not make side effects exactly-once, so scheduled work must be
  idempotent. Retries are per Schedule; downtime recovery fires once rather
  than replaying every missed interval. Cron uses the stored IANA timezone.
- Owned Schedules and runs retain their owner. Unowned rows are system tasks,
  not user-shared Schedules. Only the verified internal scheduler may forward
  an owner; payloads cannot override it.

Native Schedule authorization contracts:

| Operation | Required permission |
|-----------|---------------------|
| List/detail/history reads | `schedules:read` |
| Create | `schedules:write` + target run permission |
| Update, enable, trigger | `schedules:write` + required target run permission |
| Disable | `schedules:write` |
| Delete | `schedules:delete` |

`agent_os:admin` can perform all operations. Cross-user/nonexistent detail
operations return 404, and run detail validates the Schedule/run relationship.
The ordinary role currently has global `workflows:run`, including shared ETF
Grid sync; catalog visibility alone grants no run permission.

System Schedule registration looks up an unowned row by current name. Existing
rows remain unchanged; missing rows are created from `ScheduleSpec`, with
`enabled=False` applied only to a new row when requested. Registration failures
abort startup. Stored configuration survives restarts without legacy-name or
format migration.

A disabled Extension Workflow returns `{status: disabled, extension: <id>}` with
`stop=True` before business work. This deliberate skip is not retried and does
not rewrite Schedule configuration.

For ETF Grid, `etf_grid_data_sync` changes shared data without enumerating
ledger owners; `etf_grid_recompute` requires `RunContext.user_id`. Total source
failure is retryable, partial failure returns an `errors` field, and sync and
recompute have no ordering guarantee.

Do not add a custom scheduler, Action abstraction, dispatch registry, parallel
Schedule API, or cross-Schedule dependency layer.

### 3.7 Authentication, Authorization, and Data Isolation

Logto owns users and `user`/`admin` roles. AgentOS verifies JWT signature,
issuer, audience, and expiry, enforces Agno-native scopes, and provides the JIT
user directory and disabled-user enforcement. `agent_os:admin` is the framework
cross-user break-glass scope. Open no-auth mode is local development only.

Runtime always sets `user_isolation=True`. Framework isolation is route/query
filtering, not PostgreSQL RLS, and does not automatically cover custom services
or Extension tables.

| Framework data | Owner behavior | `user_id IS NULL` |
|----------------|----------------|-------------------|
| Sessions, runs, memories | Owner and framework admins | Hidden from regular users |
| Traces | Caller-filtered | Hidden from regular users |
| Metrics | Per-user buckets; admin aggregate access | Excluded from owned views |
| Knowledge | Private to uploader | Shared under Agno's current schema |
| Schedules and runs | Private to owner | System tasks |

Long-term memory, knowledge/RAG, and tracing are not enabled on Team Leader.
Knowledge's shared-NULL rule is an Agno behavior, not a default to copy into
Extensions.

For custom code:

1. Derive identity from `request.state.user_id` or `RunContext.user_id`; client,
   payload, Schedule, and LLM owner fields are never authoritative. Missing
   required identity fails closed.
2. Administrator scope does not automatically make Extension routes cross-user;
   ETF Grid self-scopes administrators too.
3. Classify every Extension data set as shared or private. Scope every private
   read, write, count, replay, and upsert; do not add accidental owner filters
   to shared data.
4. Keep mutable run state in owner-scoped persistence, not process-local user
   state.

Preserve `tests/test_user_isolation.py`, Schedule API ownership tests, and
relevant Extension isolation tests when changing these boundaries. See
[Authentication and Authorization](authentication-and-authorization.md) for token
and scope details.

### 3.8 Persistence and Custom Tables

- Agno owns `ai.agno_*` tables; access them only through Agno APIs. Logto owns a
  separate database and must not be queried as Runtime application storage.
- Runtime/Extension tables use `public`; Extension names use `<extension>_` and
  must not access another Extension's tables. Core health tables are provider-
  neutral and have no channel-table foreign keys.
- `get_postgres_db()` shares one engine/connection pool, not table ownership. It
  runs Core Alembic migrations before any Extension loads. Registration runs each
  Extension's local migrations through the schema-agnostic shared utility.
- `runtime_schema_version`, `etf_grid_schema_version`, and
  `mi_health_schema_version` are independent histories protected by distinct
  PostgreSQL advisory locks. Startup never autogenerates, downgrades, or repairs
  data; Agno and Logto schemas stay outside Runtime migrations.
- SQLAlchemy models describe current ORM shape. Reviewed module-local Alembic
  revisions are the authoritative schema history. Core 0005 is an explicit
  development-only exception to row preservation: it drops/recreates only
  `health_profiles` and `health_daily_summaries` without copying old rows. The
  supported development upgrade is the interactive full Runtime database reset,
  which also clears Mi Health checkpoints before fresh bounded backfill; an
  in-place 0005 upgrade with surviving checkpoints is unsupported.

| Table | Ownership | Purpose and write contract |
|-------|-----------|----------------------------|
| `runtime_extension_states` | Global | One row per discovered Extension keyed by `name`; additive startup reconciliation preserves admin choices |
| `etf_grid_trades` | Private | Append-only ledger; replay `(symbol, trade_date, id)` per owner and correct mistakes with reversal rows |
| `etf_grid_candles` | Shared | Forward-adjusted candles keyed by `(symbol, trade_date)`; sync upserts refreshed history |
| `etf_grid_valuation` | Shared | Index 930914 history keyed by `trade_date`; sync upserts revisions |
| `etf_grid_signals` | Private | Latest advice keyed by `(user_id, symbol, trade_date)`; recompute upserts only the owner's row |
| `mi_health_bindings` | Private | One encrypted Xiaomi session per owner; revision-checked atomic rotation and explicit deletion |
| `mi_health_qr_attempts` | Private | Active QR attempt with encrypted `lp`; terminal/cancelled/superseded attempts are deleted |
| `mi_health_sync_checkpoints` | Private Extension | Safe per-stream checkpoints with revisions and no provider page cursors; deleted on confirmed unbind |
| `profile_basic` | Private Core | One current manually written basic row per owner; partial updates preserve omitted fields |
| `profile_preferences` | Private Core | Independent current likes/dislikes keyed by owner/category/normalized subject through `PreferenceService` |
| `health_profiles` | Private Core | One unified current height/goals context per `user_id`; no demographic or current-weight duplication |
| `health_daily_summaries` | Private Core | One canonical row per `(user_id, day)` with atomic metric-group corrections and no cross-report summation |
| `health_sleep_sessions` | Private Core | Raw sleep events keyed by deterministic provider identity; tombstoned history |
| `health_body_measurements` | Private Core | Weight/composition history with explicit availability and Numeric values |
| `health_workouts` | Private Core | Workout summaries without tracks or unverified canonical activity mappings |

Runtime state models live in `src/spectres/extensions/state.py`; Core Profile
models live in `src/spectres/profile/models.py`; Core health models live in
`src/spectres/health/models.py`; Extension domain models live in each Extension's
`models.py`. Preserve ETF Grid ledger replay order and composite upsert keys, and
do not create a second canonical position, session, profile, health metric, or
Schedule store.

### 3.9 Configuration and Observability

Typed pydantic-settings uses explicit environment variables and separate
development/test base files with untracked local overrides. Structured logs go
to stdout and daily JSONL files with trace correlation. Log failures and
sensitive-operation audits without credentials, tokens, profile values, or health
data.

## 4. Runtime Assembly and Execution Paths

```text
PostgreSQL adapter
→ Core Runtime-state and health migrations
→ static Extension discovery/registration with Extension-local migrations
→ Extension-state reconciliation
→ system-Schedule registration
→ Toolkit and Workflow activation guards
→ Team Leader with built-in + Core Profile/Health + Extension tools
→ AgentOS with AG-UI, JWT/RBAC, isolation, Workflows, and scheduler
→ core and Extension REST routers
```

Business execution uses three paths:

1. **Conversation**: AG-UI → Team Leader → built-in/Extension tool.
2. **Direct API**: authenticated REST router → domain service.
3. **Automation**: scheduler → Workflow or authorized HTTP target → service.

Private operations in every path use the same verified owner and domain services.
Keep REST, tool, and Workflow adapters thin and core code independent of
Extension imports.

## 5. Target: Extensions versus Edges

| Concern | Built-in Extension | Edge |
|---------|--------------------|------|
| Code/deployment | Released with Runtime/Web Client | Independent project and deployment |
| Loading | Static startup/build-time discovery | Independently released UI remote |
| Administration | Runtime global enable/disable | Independent deployment and availability |
| Data | Runtime-owned custom tables | Edge-owned schemas and tables |
| Example | ETF Grid and Mi Health account binding | Future independently deployed services |

Mi Health is a built-in Runtime and Web Client Extension, not an independent
Edge. Runtime account binding uses existing Runtime authentication, per-user
ownership, and global Extension activation without a dedicated API resource,
permission, role, or Module Federation remote. Current health synchronization is
owner-triggered through the built-in Extension; any future automated form would
use native scheduling, and no Mi Health Schedule is currently registered.

A Runtime Extension may expose selected Edge operations as tools or event
handlers. Disabling it affects only Runtime integration, not Edge sync or UI.

## 6. Target: Future Independent Edge Services

### 6.1 Independent Vertical Service

An independent Edge owns external account binding, credential refresh,
device/sync state, manual and scheduled synchronization, domain
schemas/migrations/persistence, and configuration/status/query APIs. Runtime
neither manages its sync lifecycle nor keeps a second canonical domain-data copy.
A shared PostgreSQL deployment does not permit cross-owned table access.

Runtime-to-Edge calls are specific operations implemented by a corresponding
Runtime Extension. Optional Edge-to-Runtime notifications must be authenticated
and idempotent; Runtime correctness must not depend on delivery. No generic
Connector, Edge registry/control plane, ingestion protocol, or custom scheduler
is introduced. Runtime never controls hardware directly.

### 6.2 Browser Identity

The SPA uses Logto authorization-code flow with PKCE and obtains a token for the
service it calls:

```text
Runtime token: sub = user-123, aud = Runtime API resource
Edge token:    sub = user-123, aud = Edge API resource
```

Each service independently verifies signature, issuer, audience, expiry, and
permissions. Verified `sub` is the common `user_id`; Edge must reject
Runtime-audience tokens. No Runtime/Edge BFF session, shared auth cookie, or
service-to-service browser authentication call is introduced.

### 6.3 Edge UI

`@module-federation/vite` loads independently released Edge pages:

- Web Client is the host; a managed catalog supplies manifest/API URLs, approved
  Logto resource, and navigation metadata.
- Pages load lazily with a narrow contract: API base URL, restricted token
  getter, locale, theme, and cancellation support.
- React/React DOM are compatible singletons; Edge libraries remain private.
  Manifest/page failures are isolated from chat and other capabilities.
- Only reviewed first-party remotes from approved origins are allowed. Module
  Federation is code loading, not a security sandbox; iframes and custom loaders
  are excluded.

An Edge outage or disabled Runtime integration must not disable unrelated
Runtime capabilities, and Runtime outage must not inherently stop Edge sync.

## 7. Explicitly Not Implemented

- Team/Slave orchestration or another user-facing Master Agent.
- Long-term memory, knowledge/RAG, per-agent tool ACL, judgment-based automation,
  notifications, and cross-Schedule dependencies.
- Health writes and recommendations, deterministic trend summaries, dense health
  time series, automated health sync, Mi Health binding/synchronization Agent
  tools, Workflows, Schedules, non-China regions, and password/SMS login.
- Runtime-to-Edge proxying, Edge event handling, or a generic Edge control plane.
- Module Federation Edge UI remotes and independent Edge UI releases.
- Cloud Gateway deployment tooling and production public exposure.

Agno framework APIs or tables alone do not make a Spectres product feature
enabled.

## 8. Related Contracts

- [Authentication and Authorization](authentication-and-authorization.md)
- [Runtime Extensions](runtime-extensions.md)
