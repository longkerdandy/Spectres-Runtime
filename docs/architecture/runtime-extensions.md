# Runtime Extensions

> Implementation contract for built-in Extensions and the ETF Grid reference.
> Last updated: 2026-11-16.

## 1. Boundaries and Layering

An Extension is a trusted, in-process domain capability under
`src/spectres/extensions/<name>/`. It may contribute agent tools, REST routes,
Agno Workflows, and declarative system Schedules. It is not an independent
deployment, sandbox, third-party plugin, or Edge.

Mi Health is a built-in Extension under `src/spectres/extensions/mi_health/`.
It implements owner-scoped China-region QR account binding, encrypted credential
persistence, bounded session renewal, Profile connectivity verification, and
owner-triggered Mi Fitness synchronization. Toolkits, Workflows, and Schedules
remain unimplemented. Its protocol evidence lives in
[Mi Health research](../research/mi-health/mi-fitness-cloud-api.md); raw local
artifacts under `research-local/` are Git-ignored and are not production behavior.

Core code must not import Extension code. Extensions must not modify AgentOS or
agent factories directly. Canonical personal health contracts, persistence, and
queries live under `src/spectres/health/` and use Core-owned `health_*` tables.
Mi Health is a mapping and transport adapter with the server-assigned provider id
`mi_fitness`; it does not own health metric tables or issue arbitrary SQL against
Core health tables.

```text
src/spectres/extensions/
├── base.py                 # Context, contribution, loaded record, protocol
├── loader.py               # Static discovery and registration
├── activation.py           # Shared REST/Toolkit/Workflow guards
├── state.py                # Persistent global activation
└── etf_grid/
    ├── extension.py        # Manifest and register()
    ├── config.py           # ETF_GRID_* settings
    ├── core/               # Pure domain logic
    ├── service/            # Business services and persistence orchestration
    ├── models.py           # SQLAlchemy models
    ├── schemas.py          # FastAPI request/response contracts
    ├── marketdata.py       # External providers
    ├── toolkit.py          # Agno adapter
    ├── workflows.py        # Agno adapter
    └── api.py              # FastAPI adapter
```

Keep `toolkit.py`, `api.py`, and `workflows.py` thin. Business rules belong in
`service/` or pure `core/`; `core/` must not import Agno, FastAPI, or SQLAlchemy.
Conversation, HTTP, and scheduled execution must use the same domain services.
Each Extension's `register()` is its composition root: create a session factory
from `ExtensionContext.db.db_engine`, construct one set of services, and inject
those instances into every adapter instead of using a process-global database
helper.

## 2. Manifest, Registration, and Discovery

`base.py` defines:

- `ExtensionContext`: core `Settings` and shared `PostgresDb`.
- `ExtensionContribution`: `toolkits`, `routers`, `workflows`, and `schedules`.
- `LoadedExtension`: stable `id`, display `name`/`description`, and contribution.
- `Extension`: manifest protocol with `register(ctx)`.

`ScheduleSpec` is defined in `src/spectres/scheduler.py`, not in the Extension
package. It declares initial system-Schedule configuration.

`loader.py` scans direct child packages in sorted package-name order. A package
participates only when its `__init__.py` exposes an `extension` object with:

- A unique snake_case `id` and non-empty display metadata.
- A callable `register(ctx)` returning `ExtensionContribution`.

There is no entry-point or out-of-tree discovery. Import errors, invalid or
duplicate metadata, and registration failures abort startup with the Extension
identity.

`register()` must be idempotent. Its database side effects are limited to
reviewed local migrations: no network calls, threads, or Schedule execution.
Keep mutable business state in PostgreSQL. Extensions currently contribute
tools, not agents.

Use snake_case for packages, tables, tools, and Workflow ids; UPPER_SNAKE for
environment prefixes; kebab-case for URL paths. Display metadata does not derive
routes, table names, or ownership.

## 3. Activation and Schedule Semantics

`runtime_extension_states` stores one global enabled flag per discovered
Extension. Startup adds missing ids as enabled and preserves administrator
choices. Catalog reads require authentication; changes require
`agent_os:admin`.

Disabled code remains registered so re-enablement needs no restart:

- REST guards return 403 `extension_disabled` before route business work.
- Toolkit guards preserve sync/async entry-point signatures and public schemas,
  and return the structured `extension_disabled` tool error.
- Workflow guards prepend a stop step returning
  `{status: disabled, extension: <id>}` before business work. Workflows must use
  a static `steps` list; other step containers fail startup.
- Disabling does not delete data, cancel in-flight work, or rewrite native
  Schedule configuration.

System Schedules are declared as `ScheduleSpec`s and registered by core. Existing
rows are preserved; configuration applies only when a row is created. Personal
Schedules use native CRUD and are never seeded or reconciled. Scheduled work must
be idempotent because leases do not provide exactly-once side effects. See
[System Architecture](system-architecture.md) for scheduler contracts.

## 4. Surface Implementation Rules

### Configuration

Each Extension owns a pydantic-settings fragment in `config.py`; core `Settings`
contains no Extension-specific fields. Required values use explicit environment
variables. Optional credentials must not block unrelated startup; the dependent
operation should fail clearly when called.

### Persistence

- Use the shared `PostgresDb.db_engine` and connection pool.
- Prefix Extension-owned tables with `<extension>_`; never access Agno-managed or
  another Extension's tables. Health providers instead use Core health services.
- Core migrates `runtime_extension_states` and `health_*` before Extension
  discovery. Each Extension keeps Alembic revisions under its own `migrations/`
  and invokes `spectres.db.migration` during registration. The utility uses a
  distinct PostgreSQL advisory lock and version table per namespace; startup
  never autogenerates, downgrades, or destructively repairs schema.
- Baselines adopt existing tables without altering their rows. Later changes add
  explicit revisions in the owning module. `metadata.create_all()` is not a
  Runtime initialization path.
- Agno isolation does not cover Extension or Core health tables. Classify data as
  shared or private and filter every private operation by verified ownership.

### Agent Tools

Return Agno `Toolkit`s with stable names and structured results. Private tools
use injected `RunContext.user_id`, never LLM-supplied ownership, and fail closed
without identity. Current ETF Grid tools do not request HITL confirmation.

ETF Grid's normal tool envelope is:

```text
success: {"ok": true, "data": ...}
failure: {"ok": false, "error": {"type", "message", "trace_id", "hint"}}
```

Log handled failures and convert them to this envelope rather than raising across
the tool boundary. Activation-disabled errors use the shared guard's smaller
`extension_disabled` envelope.

### HTTP API

Mount routers under `/api/v1/extensions/<kebab-name>/`. AgentOS supplies global
authentication and CORS, but routes must explicitly enforce ownership and any
additional scopes. Derive owners from `request.state.user_id`; HTTP and tool
adapters call the same services. Define Pydantic request/response schemas and
route `response_model`s for the public HTTP contract without changing the pure
domain core.

### Workflows and Logging

Return Agno `Workflow` instances directly: no Action wrapper, handler registry,
or custom dispatcher. Private steps use `RunContext.user_id` and fail closed.

Use `logging.getLogger(__name__)`; core owns handlers and formatting. Log handled
failures with `exc_info` and sensitive mutations as structured audit events,
without credentials, tokens, or health data.

## 5. ETF Grid Reference

- **Shared**: candles, valuation history, and the in-memory portfolio.
- **Private**: trades and signals carry `user_id`; positions and P&L derive only
  from that owner's append-only ledger.
- **Tools**: `get_grid_status`, `sync_grid_data`, `compute_grid_signals`,
  `record_grid_trade`, and `list_grid_trades`. Sync changes shared data only;
  compute uses persisted data and recomputes only the verified run owner.
- **Workflows**: `etf_grid_data_sync` never enumerates ledger owners;
  `etf_grid_recompute` requires an authenticated owner.
- **Schedule**: unowned `ETF Grid Daily Sync` targets data sync. Personal
  recompute Schedules have no ordering guarantee relative to sync.

Routes under `/api/v1/extensions/etf-grid`:

| Route | Access and behavior |
|-------|---------------------|
| `GET /status` | Current user's positions, P&L, and latest signals |
| `POST /signals/compute` | Recompute current user's signals without syncing |
| `POST /sync` | Shared sync for an authenticated user or internal caller, without signal recomputation |
| `GET, POST /trades` | Current user's trade list/create |

`GET /trades` returns `{items, total, limit, offset}`; `limit` is 1–200
(default 20), and filters apply before `total` is counted. Validation failures
and trade-domain rejections use FastAPI's structured 422 `detail` list.

## 6. Mi Health Reference

Mi Health stores one private binding per Runtime user in `mi_health_bindings`,
short-lived owner-scoped QR attempts in `mi_health_qr_attempts`, and durable
per-stream progress in `mi_health_sync_checkpoints`. Long-lived and service
credentials are encrypted with the Extension's configured key; QR `lp` material is
encrypted only for an active attempt and deleted at terminal state. Session
rotation uses credential-revision checks so concurrent or stale responses cannot
overwrite a newer binding.

Canonical health rows use `provider="mi_fitness"` and live in Core
`health_profiles`, `health_daily_summaries`, `health_sleep_sessions`,
`health_body_measurements`, and `health_workouts`. Profile is a current provider
snapshot; the other metric tables retain correctable history. Daily streams merge
only supplied fields, deterministic source keys make replays idempotent, and
tombstones remain outside ordinary query results. Opaque page cursors stay in
memory. A complete bounded window commits through the Core health repository and
updates the Extension-owned checkpoint atomically; initial backfill is bounded and
incremental reads overlap.

Routes under `/api/v1/extensions/mi-health`:

| Route | Access and behavior |
|-------|---------------------|
| `GET /status` | Current user's safe local binding status without a Xiaomi request |
| `POST /auth/qr-challenges` | Create and present a China-region QR challenge |
| `POST /auth/qr-challenges/{id}/poll` | Poll once, complete login, and perform STS |
| `DELETE /auth/qr-challenges/{id}` | Cancel the current owner's active attempt |
| `DELETE /binding` | After confirmation, atomically delete the current owner's binding, attempts, and checkpoints while preserving Core health history |
| `POST /session/renew` | Proactively renew and atomically rotate the session |
| `POST /session/verify` | Signed Profile check with at most one renewal and retry |
| `POST /sync` | Run owner-triggered bounded sync and return per-stream counts and safe state |

All routes are self-scoped, including for administrators. Disabling preserves
credentials, checkpoints, and health history. Mi Health contributes no Toolkit,
Workflow, or Schedule; health recommendations and unattended synchronization are
not present.

## 7. Guardrails

Do not add lifecycle hooks, cross-Extension dependencies, generic plugin
frameworks, custom schedulers, or parallel Schedule APIs. Out-of-tree plugins,
tool ACL, Extension-contributed agents, per-user activation, and dynamic
installation remain deferred until explicitly designed.
