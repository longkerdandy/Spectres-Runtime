# ADR 0015: Typed User Profile Model with Multi-Source Updates

- **Status**: Proposed
- **Date**: 2026-11-18
- **Updated**: 2026-11-20
- **Deciders**: Project owner + architecture discussion
- **Amends**: ADR 0013 for Core health ownership, Mi Health synchronization state, and unbinding retention

## Context

User Profile is intended to be a core Spectres capability and a point of
differentiation from other AI assistants. It must support more than a small set of
Agent memories or a generic collection of profile key-value pairs.

Profile data has three sources:

- **Manual**: values entered explicitly by the user through a UI.
- **Device**: values measured or collected by physical devices and delivered
  directly or through a provider cloud.
- **Agent**: values extracted, summarized, or inferred by an Agent from
  conversations or other information.

Source is not a useful top-level boundary for the logical profile. A field may
accept contributions from multiple sources according to its update rules. For
example, a weight may come from a manual entry or a scale, while a preference may
come from a manual entry, explicit Agent extraction, or bounded Agent inference.
These entry points do not require persisted update-attribution metadata.

Fields also have different retention requirements. Current personal attributes
and interaction settings need only their latest values. Interest preferences form
an evolving collection of current entries rather than one value or document per
user. Health measurements, daily summaries, sleep, and workouts require history.
Treating all profile data as current key-value pairs loses these collection and
temporal semantics.

Agno 3.1.2 provides `LearningMachine` and `UserProfileStore`. They are useful
potential extraction and Agent-learning primitives, but their default profile is a
generic structured object stored as JSON content in `agno_learnings`. That model
does not provide the field-specific persistence, history, correction, and
validation behavior required here. Agno's authentication User Directory is a
separate, deliberately small identity roster and is not a general profile store.

Runtime already has Core-owned `health_*` tables keyed around provider-separated
current and historical records. Those tables are a starting point, not an
unchangeable boundary. Health data belongs inside the UserProfile logical model,
and the existing schema must be rebuilt to support unified current values and
multi-source updates.

The project is still in active development and has no production data-retention
commitment. The owner has explicitly authorized discarding existing Runtime
profile and health data during this schema alignment. Consequently, the initial
implementation does not need a data-preserving upgrade, legacy archive, or
cross-provider migration-conflict algorithm. Schema changes remain versioned
through Alembic, while the supported development upgrade path is a full database
reset followed by migration from empty and an explicit fresh synchronization.

The project has decided to keep PostgreSQL as the authoritative profile store.
The next step is to define a deliberately typed logical model without introducing
a universal attribute engine, a generic resolver framework, or another database.
How each field is later exposed to Agents through prompt context or Tools is a
separate design topic.

## Decision

### 1. Use PostgreSQL as the sole authoritative profile store

Keep all authoritative Runtime-owned UserProfile data in PostgreSQL. Do not add a
document, graph, time-series, vector, or cache database for this model.

Use ordinary typed relational columns for predefined profile values and PostgreSQL
JSONB only for bounded metadata or genuinely provider-specific details. Continue
using the existing Runtime connection pool, Core Alembic migrations, and explicit
`user_id` ownership predicates.

Logto remains authoritative for account identity, email, roles, and tokens. Agno
continues to own its framework tables, including authentication, sessions, and any
learning records explicitly enabled in the future. Runtime must access Agno tables
only through Agno APIs. Neither system becomes the generic store for the typed
Runtime UserProfile described here.

A future derived semantic index, cache, or high-density time-series store requires
a separate decision and must not silently become another authoritative profile
store.

### 2. Partition the logical model by data type and use, not source

The UserProfile logical model is:

```text
UserProfile
├── Basic Information        Current personal attributes and interaction settings
├── Preferences              Current categorized likes and dislikes
└── Health
    ├── Health Context       Current height and health/activity goals
    ├── Daily Summaries      Historical daily health metrics
    ├── Body Measurements    Historical weight and body-composition records
    ├── Sleep Sessions       Historical sleep events
    └── Workouts             Historical workout summaries
```

Manual, Device, and Agent are update entry points, not source classifications
stored on records. They are not separate profile sections and do not have separate
canonical copies of the same field.

The initial model accepts Agent writes only to `profile_preferences` through
`PreferenceService`. Agent-produced values for `profile_basic` or any health table
remain transient conversation output. Adding a new Agent-writable data type
requires an explicit schema, validation, ownership, and service decision rather
than insertion into a catch-all JSON profile.

### 3. Use closed, predefined table schemas

Each profile table has a known purpose, typed value columns, a retention policy,
and dedicated processing code. Do not create a universal `profile_facts`,
`profile_attributes`, `profile_records`, or `profile_observations` table that
accepts arbitrary keys and values.

Do not introduce a generic attribute-definition registry, source-resolution
framework, or dynamic field-definition control plane. Different data types are
expected to need different validation, normalization, conflict, correction, and
query behavior, and that behavior should remain visible in ordinary domain code.

The initial target table set is:

| Table | Cardinality and retention | Purpose |
|-------|---------------------------|---------|
| `profile_basic` | One current row per user; no revision history initially | Preferred name, birth date, sex, broad textual location, timezone, biography, language, response detail, and measurement units |
| `profile_preferences` | Multiple current rows per user; one row per category and normalized subject; no revision history initially | Interest likes and dislikes for bounded categories, with optional notes |
| `health_profile` | One current row per user | Height and current health/activity goals |
| `health_daily_summaries` | One correctable row per user and local health day | Daily activity, heart-rate, SpO2, and sleep metrics |
| `health_body_measurements` | Historical correctable measurements | Weight, BMI, and body composition with explicit availability |
| `health_sleep_sessions` | Historical correctable events | Sleep intervals, stages, and related metrics |
| `health_workouts` | Historical correctable events | Workout intervals and summary metrics |

The exact constraints and any remaining fields are implementation-contract details
to be refined in the corresponding milestone. The table names describe the logical
target; a migration need not rename existing tables merely for naming consistency.

Singleton interaction settings belong in `profile_basic`, not in
`profile_preferences`. Their fixed fields, defaults, and validation rules differ
from an open-ended collection of interests.

Each `profile_preferences` row represents one independent preference statement:

```text
id                  UUID primary key
user_id             String(128), verified owner
category            String(32), bounded allowlist
subject             String(200), display value
normalized_subject  String(200), internal normalization for deduplication
sentiment           String(16), like or dislike
note                Text, optional preference context or concise inference rationale
created_at          DateTime(timezone=True)
updated_at          DateTime(timezone=True)
```

The initial categories are `food`, `book`, `entertainment`, `game`, `music`,
`movie`, and `tv_show`. There is no `other` category. Adding a category requires
an explicit implementation decision rather than arbitrary Agent input.

`normalized_subject` performs only basic normalization such as trimming and case
folding. A global catalog of works, artists, foods, or other entities is not part
of the initial model. Enforce uniqueness on `(user_id, category,
normalized_subject)` and index `(user_id, category, updated_at)` for bounded
category reads.

`note` preserves concise context or an inference rationale for one subject; it is
not a whole-category biography or a raw conversation transcript.
This preference-specific schema is not a generic fact table because every column
has defined preference semantics and arbitrary keys, values, and categories are
rejected.

`profile_basic` is the sole authoritative owner of birth date and sex.
`health_profile` does not duplicate sex or store a derived birth year. Health use
cases that need demographic context read it through the Profile domain service.

Current weight is queried from body-measurement history rather than duplicated as
an independently editable field in `health_profile`. Ingestion checkpoints and
synchronization run state are operational data, not UserProfile values.

### 4. Do not persist update provenance initially

Keep only `created_at` and `updated_at` as common Runtime row timestamps. Do not
add generic update-attribution fields or per-field source metadata.

Domain services still decide which entry point may update each field, but Runtime
does not record which UI, device, or Agent performed an update.

### 5. Keep domain history separate from row metadata

Historical measurement and event tables store typed business values and the domain
timestamps needed to describe each measurement or event. Those timestamps are part
of the health data itself, not generic update-attribution metadata.

Current-value tables retain only currently accepted typed values. Overwriting or
deleting such a value does not imply that an older value can be restored. A later
resynchronization or new contribution may repopulate it according to that field's
rules.

### 6. Make latest-only versus historical retention an explicit table property

`profile_basic` and `health_profile` represent singleton current state. Their
services update only the supplied fields and preserve unrelated current fields.
They do not retain a revision history unless a later requirement explicitly adds
one.

`profile_preferences` is a current collection, not a singleton settings row.
Services add, update, or delete individual entries without rewriting unrelated
entries or an entire category. Entries have no revision history initially;
deleting an entry removes it rather than retaining an inactive preference.

`health_daily_summaries` retains one correctable row per user and local health day.
A repeated or corrected report updates the existing day rather than creating a
second canonical day. Missing values remain distinct from genuine zero activity.

Body measurements, sleep sessions, and workouts retain history. They use stable
record identities for idempotent replays and corrections, exclude tombstoned
provider records from ordinary reads, and preserve explicit measurement/event
times separately from synchronization time.

### 7. Handle multi-source updates in dedicated domain services

Every permitted source calls the service that owns the target data type:

```text
Web UI               -> Profile or Health domain service
Device adapter       -> Health domain service
Agent preference Tool -> PreferenceService
```

No source writes another domain's tables directly. An Agent must not issue SQL or
write a parallel generic health/profile object.

The initial `profile_basic` contributor is the Web UI for explicit manual input,
which calls the Profile domain service as the sole database writer. Device
adapters and Agents cannot update `profile_basic`. Agent-produced basic values
may remain transient conversation output but cannot become authoritative profile
values.

Web UI preference operations and Agent preference Tools call the same
`PreferenceService`, which is the sole preference database writer. Before writing,
an Agent searches the owner's existing entries in the relevant category and then
creates, updates, or deletes one or more independent entries subject to the rules
below. It must not replace the owner's whole preference document or issue SQL.
Tool schemas never accept a user id; ownership comes only from verified run
context.

Agents cannot write health tables. Manual measurements and device measurements
enter through their respective health domain services.

Update rules are intentionally specific and may be hard-coded. Examples:

- A preferred-name or birth-date update is accepted only from explicit UI input.
  An Agent may suggest either value in conversation but cannot persist it.
- An explicit user statement of a like or dislike may directly create or update a
  preference entry. A recommendation request or an inference from a single action
  is not sufficient evidence for an inferred preference.
- A supported Agent inference may create a missing preference entry. It may also
  update an existing entry only when retaining the same `sentiment` and merging
  new concise context into `note` without discarding existing context. An
  inference must not change `sentiment` or delete an entry.
- A refinement updates the existing entry for the same category and subject. Only
  explicit user input, through the UI or conversation, may reverse its
  `sentiment`; a reversal does not create a competing row.
- An explicit statement that the user no longer likes a subject deletes that
  preference rather than assuming a dislike. A separate explicit dislike changes
  the sentiment to `dislike`.
- An explicit correction of the subject updates the existing entry rather than
  leaving two contradictory rows. Agent-generated notes may summarize explicitly
  supplied information or record a concise inference rationale, but must not
  store raw conversation transcripts or invent unrelated interests.
- A weight row can represent only a manual measurement or a device measurement.
  Agents cannot persist weight measurements or inferred weight changes.
- Multiple device reports for the same daily metric are not summed automatically.
  The daily-health service defines each metric's update and correction behavior in
  dedicated code.

These examples establish the style of the rules, not a universal precedence
algorithm. The exact UI/device update matrix for non-preference fields remains
part of the implementation contracts. Update rules cannot depend on knowing which
entry point wrote the existing value because that attribution is not persisted.

### 8. Rebuild the existing health schema into UserProfile

The target logical model has one current health context per user and one canonical
daily summary per user and day. This changes the current provider-separated
direction:

- Rebuild `health_profiles` from one current row per `(user_id, provider)` into
  one logical `health_profile` row per `user_id`.
- Rebuild `health_daily_summaries` from one row per `(user_id, provider, day)`
  into one row per `(user_id, day)`, with metric-specific update rules.
- Keep stable external record identities on body measurements, sleep sessions, and
  workouts so historical replays, corrections, tombstones, and duplicate
  investigation remain possible. These integration keys do not record who updated
  a profile field.
- Do not automatically sum or merge overlapping device histories. Any future
  cross-device deduplication requires data-type-specific logic.
- Preserve the existing Mi Fitness adapter boundary: the Extension maps provider
  data and calls Core contracts; Core health/profile services do not import
  Extension code.
- Keep Mi Health synchronization checkpoints in the Extension-owned
  `mi_health_sync_checkpoints` table, keyed by `(user_id, stream)`. Core owns only
  authoritative health data, not channel synchronization progress, failure
  timestamps, or backfill state. The Extension commits each complete provider
  window through the Core health repository and updates its own checkpoint in the
  same database transaction.
- Treat account unbinding as disconnection, not health-data deletion. Unbinding
  deletes the owner's encrypted binding, QR attempts, synchronization checkpoints,
  and volatile run snapshots while preserving every Core-owned health row.
  Deleting health history requires a separate, explicit owner operation and its
  own confirmation contract.
- Keep active and latest run snapshots in the current Runtime process. Do not
  retain the obsolete `mi_health_sync_runs` table or merge execution history into
  per-stream checkpoints; runs and checkpoints have different cardinality and
  lifecycle semantics.

During the current development phase, the Core schema revision may drop and
recreate `health_profiles` and `health_daily_summaries` without copying their
rows. Existing height, goals, daily metrics, `birth_year`, and `sex` in those
tables are disposable. No legacy archive, row transformation, provider-conflict
selection, or birth-year-to-birth-date conversion is required. Users enter
current basic information again through the UI, and the next explicit Mi Fitness
synchronization repopulates health data.

The supported development upgrade path is a full Runtime database reset with
`scripts/reset_db.py`, followed by normal Core and Extension migrations from an
empty database. This also clears Mi Health checkpoints so the next explicit
synchronization performs a fresh bounded backfill. An in-place current/daily
schema rebuild without clearing checkpoints is not a supported upgrade because
incremental synchronization could otherwise skip discarded days. Core migrations
must not clear the Extension-owned checkpoint table directly.

This destructive development policy expires before Runtime data acquires a
production retention guarantee. A future release that must preserve existing
profile or health data requires a separate reviewed migration decision and
implementation plan.

The checkpoint ownership transfer removes Core `health_ingestion_states` and
creates `mi_health_sync_checkpoints`. Because Core migrations run before Extension
migrations, existing checkpoint progress is reset rather than copied across the
two independent migration namespaces. This does not delete health data. The next
explicit synchronization performs a fresh bounded backfill, and stable external
record identities keep the replay idempotent.

### 9. Keep ownership, privacy, and Agent usage explicit

Every profile row remains private to its verified Runtime `user_id`. UI requests,
device synchronization, scheduled runs, and Agent calls derive ownership from
verified request or run context, never from payloads or LLM arguments.

Current-value and historical responses expose typed allowlisted fields. Raw
provider payloads, internal integration identifiers, and credentials are not
exposed by default. Sensitive values must not be logged.

Users can list preferences by category and create, edit, or delete individual
entries through owner-scoped Profile APIs. These operations use the same
`PreferenceService` as Agent Tools so users can inspect and correct Agent-maintained
preferences.

Recommendation flows read a bounded set of entries for the relevant owner and
category, including positive and negative sentiments and their notes. `updated_at`
may provide recency context but does not create a universal newest-preference-wins
rule. Category summaries for prompts are derived from these entries rather than
stored as a second authoritative representation. The initial model requires
neither a vector store nor a dedicated recommendation engine.

The later Agent-usage design may hard-code which small fields enter ordinary prompt
context and which require read-only Tools. It need not introduce a dynamic usage
policy engine. That design, including sensitive-field access, is explicitly
deferred and does not change the storage decisions here.

## Alternatives Considered

- **Use Agno `UserProfileStore` as the complete canonical profile**: minimizes
  initial Runtime code but stores heterogeneous data as generic learning content
  and lacks the required typed history, validation, and correction behavior.
  Rejected as the canonical model; Agno extraction remains reusable.
- **Partition the profile into Manual, Device, and Agent stores**: separates update
  entry points but splits the same semantic field across isolated sections and
  complicates coherent current values. Rejected.
- **Build a universal attribute/record/resolver framework**: supports dynamic
  fields but hides data-type-specific behavior behind abstractions and adds more
  infrastructure than the product currently needs. Rejected.
- **Store the complete profile as one JSON document**: simplifies document reads
  but weakens typed constraints, historical queries, and reviewed migrations.
  Rejected.
- **Store one preference summary or JSON document per user or category**: makes
  Agent rewrites easy but loses independent correction, deletion, deduplication,
  and bounded category-item reads. It also risks dropping unrelated entries when
  Agent output replaces a whole summary. Rejected as authoritative storage;
  derived summaries remain valid.
- **Introduce a document, graph, vector, or dedicated time-series database now**:
  adds operational and consistency costs without a demonstrated requirement.
  Rejected. Future derived indexes require a separate decision.
- **Keep provider-separated current profiles and daily summaries as the final
  model**: preserves the existing schema but leaves multiple current values for
  the same logical user field and keeps provider as a top-level partition. Not
  adopted for the target model; stable external record identity remains on
  historical records for synchronization.
- **Add a generic Agent observation store for all otherwise unmodeled data**:
  provides an easy persistence path but recreates an unbounded catch-all beside
  the typed model. Rejected. New authoritative data types require explicit
  schemas and services.
- **Delete the unbound Provider's health contribution during account unbinding**:
  couples connection lifecycle to destructive data retention and cannot safely
  remove one Provider's values from future merged current/daily rows without
  retaining rebuildable contributions. Rejected; unbinding preserves Core health
  history and health deletion remains a separate explicit operation.
- **Keep Mi Health checkpoints in Core for possible future Provider reuse**:
  leaves channel-specific backfill, failure, and status state in the Core health
  schema despite Mi Health being its only consumer. Rejected for the current
  model. Extension-owned checkpoints preserve the same atomic window commits and
  can inform a future shared abstraction when another Provider demonstrates the
  need.
- **Merge durable run history into synchronization checkpoints**: combines
  multiple executions with one current row per owner/stream and reintroduces
  restart reconstruction and durable-run orchestration that the product does not
  require. Rejected; obsolete run history is removed and current-process run
  snapshots remain volatile.

## Consequences

- Runtime owns a cohesive UserProfile model while retaining separate, focused
  tables and services for different data types.
- Manual and Agent writers share typed preference entries, while manual and device
  writers share typed health data, without source-specific canonical copies.
- Developers must write explicit validation and update code when adding a profile
  field. This is an intentional cost, not an extensibility failure.
- Interest preferences support independent Agent and user corrections, negative
  preferences, and category-scoped recommendations without whole-document rewrites.
- Preference updates require careful existing-entry lookup and normalization to
  reduce duplicates. Basic string normalization cannot resolve every alias or
  ambiguous subject.
- Agents write only preference entries. Supported inference can create entries and
  refine same-sentiment notes, but only explicit user input can reverse sentiment
  or delete entries.
- Current-value overwrites and preference-entry deletion discard the previous
  current state by design. Fields or entries requiring history must use an
  explicitly historical model instead.
- Runtime cannot report which UI, device, or Agent last changed a value or reliably
  distinguish explicit from inferred preferences after persistence. Adding update
  attribution or preference classification later requires a separate decision and
  schema migration; existing entries cannot be retroactively classified.
- The development health-schema rebuild intentionally discards existing current
  profile and daily-summary rows. Existing development installations require a
  full reset; no legacy archive or data-preserving upgrade is provided.
- Before production data must be preserved, a separate migration decision must
  replace this development-only reset policy.
- Latest body measurements are queries over history rather than a second editable
  current-weight store.
- Mi Health owns its synchronization checkpoints and can clear them on unbinding
  without asking Core to delete Provider contributions. Core health history
  survives unbinding and remains available to its owner.
- The checkpoint ownership migration resets synchronization progress, so the next
  explicit sync performs a fresh bounded backfill. Health records remain intact
  and idempotent replay prevents duplicate canonical history.
- Obsolete durable run history is deleted with `mi_health_sync_runs`; current
  active/latest run presentation remains current-process state.
- The ADR establishes a target model only. It does not itself rebuild health
  tables, enable Agno `LearningMachine`, add Agent Tools, change prompt context,
  or define the final field/update-entry-point matrix.

## Open Questions for Refinement

1. What are the exact initial fields for `profile_basic` and each health table?
2. Which UI or device entry points may update each non-preference field, and what
   confirmation or conflict rule applies to each update?
3. Should broad textual location and home location remain separate fields?
4. How should Agents resolve aliases and ambiguous preference subjects without a
   global entity catalog?
5. What update rules should each daily health metric use when multiple devices
   report the same day?

## References

- ADR 0009: Identity Provider — Logto OSS Self-Hosted
- ADR 0013: Mi Health as Built-in Extensions
- `docs/plan/v0.7.4-personal-health-data.md`
- `docs/plan/v0.7.5-mi-health-sync-runs.md`
- `docs/plan/v0.7.6-mi-health-asyncio-lock-simplification.md`
- `docs/plan/v0.8.0-typed-user-profile-foundation.md`
- `docs/plan/v0.8.1-unified-user-profile-health.md`
- `docs/plan/v0.8.2-agent-preference-tools.md`
- `docs/architecture/system-architecture.md`
- `src/spectres/health/models.py`
- `src/spectres/health/ingestion.py`
- `src/spectres/health/queries.py`
- `src/spectres/extensions/mi_health/models.py`
- `src/spectres/extensions/mi_health/service/checkpoints.py`
- Agno 3.1.2 `agno/learn/schemas.py` and `agno/learn/stores/user_profile.py`
