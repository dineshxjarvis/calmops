# CalmOps Telemetry Processing Design

**Task:** P3.5.1-04
**Status:** P3.5.1-04 design implemented through P3.5.1-05 contracts,
P3.5.1-06 persistence and P3.5.1-07 deterministic algorithm foundations
**Scope:** Architecture, transaction, contract, persistence and pure detection
boundaries. Runtime ingestion, workers and incident lifecycle behavior remain
deferred.

P3.5.1-08-R1 implemented and tested a version-aware readiness contract.
P3.5.1-08 remains blocked by the separate Git baseline gate and permanent
migration approval. The telemetry migration remains unapplied to permanent
databases.

## 1. Decisions and boundaries

- Accept custom JSON for metrics, logs, and deployment/configuration-change
  events. Keep OpenTelemetry resource, scope, timestamp, and attribute
  semantics in the normalized envelope. Defer native OTLP receivers and traces.
- PostgreSQL/TimescaleDB is authoritative. Redis Streams carries a dispatch
  envelope containing a stable application `event_id`, event type, and schema
  version; consumers load the authoritative event from PostgreSQL. Redis entry
  IDs are transport identifiers only.
- Delivery is at least once. A Redis response does not prove durable processing,
  and neither Redis nor this design promises exactly-once delivery or zero loss.
- Keep FastAPI request handlers synchronous, matching existing routers and
  synchronous SQLAlchemy `Session` usage. A dedicated worker process may use an
  asyncio loop for Redis, but each database operation runs in a worker thread
  with a fresh `Session`; never share a `Session` across threads or an `await`.
- Use the existing Router → Service → Repository → Database structure and
  `with db.begin()` service-owned transactions. Existing Phase 3.4 routes and
  behavior remain unchanged.
- Any unique key or primary key on a Timescale hypertable must contain all
  partition dimensions. A separate regular PostgreSQL idempotency ledger
  supplies global producer-key uniqueness.

## 2. Proposed event contract

An authenticated producer submits a bounded batch of typed events. The
principal supplies `service_id`; the JSON body cannot select or override it.
Each event carries:

- A producer `idempotency_key`, stable across retries for that service.
- An aware event timestamp, signal kind (`metric`, `log`, or
  `configuration_change`), resource/scope attributes, and typed data.
- Metric data with name, unit, point kind/value and attributes; log data with
  body, severity, timestamp and attributes; configuration-change data with
  target, action, version/fingerprint and non-secret metadata.

Reject non-finite numbers, unknown fields, unsupported signal kinds, invalid
timestamps, oversized batches/bodies/attributes, and secret material in
configuration-change payloads. Normalize timestamps to UTC while retaining
event time and server receipt time. Canonicalize JSON and compute a payload
digest before opening the ingestion transaction.

Contract v1.0 accepts at most 500 events per batch, 32 scalar attributes per
map, 128-character attribute keys, 256-character attribute strings, 128-
character idempotency keys, and 16,384-character log bodies. The raw request
limit is 1 MiB and must be enforced by the transport before JSON parsing; a
Pydantic model cannot enforce it. Attribute arrays are deferred. Repeated
idempotency keys anywhere in one batch reject the entire batch, whether the
payloads match or differ.
Event timestamps must be aware RFC 3339 values and may be at most 60 seconds
ahead of the injected receipt time. Contract v1 accepts up to six fractional
timestamp digits (microsecond precision) and rejects additional precision
rather than silently truncating it. The metric `http.server.request.duration`
uses unit `s`.

Logs use OpenTelemetry severity numbers: 0 is unspecified, TRACE is 1–4,
DEBUG 5–8, INFO 9–12, WARN/WARNING 13–16, ERROR 17–20, and FATAL 21–24.
Recognized severity text is preserved; when both a nonzero number and
recognized text are supplied, their ranges must agree.

The database assigns an internal UUID `event_id` only on first persistence and
stores it against `(service_id, idempotency_key)`. `NormalizedTelemetryEvent`
does not contain that database identity. Repeating the same key and digest
returns the existing event ID without creating telemetry or outbox rows.
Reusing a key with a different digest is a conflict. The stable ID is then used
for Redis publication, receipts, reconciliation, and client responses.

The future `POST /api/v1/telemetry` response contains contract version,
submitted/accepted/duplicate counts, and one result per input with its
idempotency key, stable event UUID, and accepted/duplicate disposition. Return
HTTP 202 only after the atomic persistence transaction commits. Map errors to
401 for missing/invalid credentials, 403 for an authenticated but unauthorized
producer, 409 for a reused key with a different digest, 413 for raw-body
overflow, 422 for contract validation, 429 for rate limiting, and 503 for
temporary dependency failure or backlog admission limits.

## 3. Components and proposed signatures

These paths document the planned component boundaries. Repository functions
follow the existing function-based style; implementation status is recorded
in the progress tracker and the detection-foundation section below.

| Responsibility | Proposed module/API |
| --- | --- |
| Request/response types and metric/log/config unions | `backend/app/schemas/telemetry.py`: `TelemetryBatch`, `TelemetryEventInput`, `TelemetryIngestResponse` |
| Authentication | `backend/app/services/telemetry_auth.py`: `authenticate_telemetry(authorization: SecretStr, session_factory: sessionmaker[Session]) -> TelemetryPrincipal` |
| Normalization | `backend/app/services/telemetry_normalization.py`: `normalize_event(principal: TelemetryPrincipal, event: TelemetryEventInput, received_at: datetime) -> NormalizedTelemetryEvent`; `canonical_payload_bytes(payload: dict[str, Any]) -> bytes`; `compute_payload_digest(payload: dict[str, Any]) -> str` |
| Ingestion service | `backend/app/services/telemetry.py`: `ingest_batch(db: Session, principal: TelemetryPrincipal, batch: TelemetryBatch) -> TelemetryIngestResult` |
| Telemetry/idempotency repository | `backend/app/repositories/telemetry.py`: `insert_idempotently(db: Session, event: NormalizedTelemetryEvent) -> TelemetryInsertResult`; `get_event_by_id(db: Session, event_id: UUID) -> StoredTelemetryEvent \| None` |
| Outbox repository | `backend/app/repositories/outbox.py`: `enqueue(db: Session, event: StoredTelemetryEvent, destination: str) -> OutboxEvent`; `lease_pending(db: Session, owner: UUID, limit: int, lease_for: timedelta) -> list[LeasedOutboxEvent]`; fenced `record_published(...)` and `record_failure(...)` |
| Outbox publisher | `backend/app/workers/outbox_publisher.py`: `async publish_once(batch_size: int) -> PublishBatchResult`; synchronous DB helpers execute via `asyncio.to_thread` |
| Processing receipt repository | `backend/app/repositories/processing_receipt.py`: `try_insert(db: Session, event_id: UUID, processor: str, version: str, stream_entry_id: str) -> bool` |
| Stream consumer | `backend/app/workers/telemetry_consumer.py`: `async run_once() -> int`; `_process_one(session: Session, entry: StreamEntry) -> ProcessResult` |
| Reconciliation | `backend/app/workers/outbox_reconciler.py`: `reconcile(db: Session, now: datetime, limit: int) -> ReconcileResult` |
| Detection scheduler/engine | `backend/app/workers/detection_scheduler.py`: `run_due_once(limit: int) -> int`; `backend/app/services/detection.py`: `DetectionEngine.evaluate(window: DetectionWindow, inputs: WindowSnapshot) -> DetectionDecision` |
| Incident correlation | `backend/app/services/incident_correlation.py`: `apply_decision(db: Session, decision: DetectionDecision, evidence: EvidenceBundle \| None) -> IncidentCorrelationResult` |
| Evidence collection | `backend/app/services/evidence_collection.py`: `async collect(context: EvidenceContext) -> EvidenceBundle` |
| Evidence retry worker | `backend/app/workers/evidence_retry.py`: `async run_once(limit: int) -> int` |

`TelemetryPrincipal` contains trusted service ID/name, tenant ID, credential
ID, and authenticated environment. `NormalizedTelemetryEvent` contains
trusted identity, event/receipt times, signal kind, normalized payload, and
digest, but no database event ID. The Redis envelope stays small; the consumer
retrieves persisted event content using the database-assigned `event_id`.

Canonicalization v2 hashes a JSON object containing contract version `1.0` and
the validated typed producer event. Serialization includes defaults and nulls,
uses UTC-normalized timestamps and deterministic key ordering, compact
separators, UTF-8, and rejects NaN/Infinity. Metric histogram bounds are finite floating-point values; scalar integer
attributes remain integers, so integer and floating representations are
distinct. Floating-point metric values are finite floats. Exact counter values
are retained as arbitrary-size JSON integers, not converted to floats, and JSON
integer/float forms remain distinct. Cumulative counter values and start times
are preserved verbatim after validation; normalization does not infer or erase
counter resets.
The producer idempotency key and meaningful payload fields are hashed.
Server receipt time, generated IDs, credentials, and server-enriched trusted
identity attributes are excluded. Explicit null and omitted defaulted values
have the same representation because serialization includes defaults and nulls.
The persistence-boundary helper rechecks envelope identity, the trusted
`service.name`, `deployment.environment.name`, and `tenant.id` attributes,
contract/canonicalization versions, event kind/time consistency, and the
producer digest before returning a detached payload copy.

Configuration-change metadata is limited to a documented allowlist and rejects
obvious credential patterns and multiline environment-dump shapes. This is
defense in depth, not a guarantee that every secret can be detected; raw config
files and environment dumps are not contract fields.

### Authentication proposal

There is no telemetry-authentication implementation in the current backend.
Recommended contract: service-scoped, high-entropy bearer credentials with a
non-secret key ID, hashed secret, expiry/revocation metadata, and constant-time
verification. Never accept a body-supplied service ID as authorization and
never log authorization headers. Credential persistence/rotation requires
approval before implementation. Authentication lookup uses a short-lived,
read-only session separate from the request's ingestion session, so it cannot
autobegin the service transaction.
The credential record and active service state must also be revalidated under
the ingestion transaction before accepting writes. A trusted tenant context
does not establish tenant isolation for existing APIs or database queries;
full tenant isolation remains unimplemented.

## 4. Future persistence contract (no schema created here)

1. **`telemetry_event_keys` (regular PostgreSQL table):** primary/unique key
   `(service_id, idempotency_key)`, unique `event_id`, canonical payload digest,
   event time, and receipt time. Retention must cover the supported producer
   retry/replay period.
2. **`telemetry_events` (Timescale hypertable):** event-time partition column,
   `event_id`, `service_id`, kind, resource/scope and JSONB event data. Its
   primary/unique key includes the event-time partition column; global event ID
   uniqueness comes from `telemetry_event_keys`.
3. **`outbox_events` (regular PostgreSQL table):** `event_id`, destination,
   event type/schema version, state, `available_at`, attempt count, lease owner,
   monotonically increasing lease generation, lease expiry, Redis entry ID,
   publication/processing timestamps and sanitized last error. Unique
   `(event_id, destination)` prevents duplicate enqueue.
4. **`outbox_attempts` (append-only audit):** one record per lease generation
   with start/end time, outcome, sanitized error code and Redis entry ID.
5. **`processing_receipts`:** unique
   `(event_id, processor_name, processor_version)`, completion time and stream
   entry ID. Receipt, processing effects and outbox completion commit together.
6. **Quarantine and detection state:** durable poison-message records keyed by
   `(stream, group, stream_entry_id)`; scheduled detection windows with unique
   `(service_id, rule_id, rule_version, window_start, window_end)`, a source
   revision and lease fencing fields; and detection evaluations unique by
   `(window_id, rule_id, rule_version, source_revision)`.
7. **Correlation and evidence work:** a database-enforced incident correlation
   key; immutable evidence records; and durable evidence-collection jobs unique
   by `(incident_id, provider, snapshot_revision)`, with attempts, leases and
   sanitized outcomes.

Do not rely on `incidents.fingerprint` for uniqueness: the current model has a
non-unique index. Enforce a future correlation key in PostgreSQL. Evidence is
append-only by contract; the existing evidence model has no database-level
immutability guarantee, so future schema/role design must enforce it. Any
hypertable primary key/index must include its time partition column.

## 5. Transaction boundaries

### A. Ingestion transaction

Authentication and Pydantic validation/normalization happen before the write
transaction. The transport enforces the raw encoded body limit before parsing.
The authenticated credential and active service are revalidated inside the
write transaction so revocation/deactivation cannot race acceptance.

```text
principal = authenticate_with_separate_read_only_session(request)
events = normalize_and_validate(principal, request.events)

with db.begin():                                  # READ COMMITTED
    revalidate_active_credential_and_service(db, principal, for_share=True)
    for event in sorted(events, key=lambda item: item.idempotency_key):
        existing = telemetry_repository.find_key(
            db, principal.service_id, event.idempotency_key
        )
        if existing:
            require(existing.payload_digest == event.payload_digest)
            result = existing_as_duplicate(existing.event_id)
            continue

        identity = telemetry_repository.insert_key_on_conflict_do_nothing(
            db, principal.service_id, event, generated_event_id()
        )
        if identity.was_conflict:
            identity = telemetry_repository.get_key(
                db, principal.service_id, event.idempotency_key
            )
            require(identity.payload_digest == event.payload_digest)
            result = existing_as_duplicate(identity.event_id)
            continue

        telemetry_repository.insert_event(db, event, identity.event_id)
        outbox_repository.enqueue(
            db, identity.event_id, destination, "telemetry.accepted"
        )
        result = newly_accepted(identity.event_id)
# Leaving the context commits. Only then serialize HTTP 202.
```

`ON CONFLICT` plus the database unique constraint handles concurrent duplicate
submissions; do not use check-then-insert as the uniqueness mechanism. A digest
mismatch returns 409 and rolls back the whole batch. A failure inserting the
event or outbox row rolls back the idempotency mapping too. Duplicate retries
return the previously committed ID and do not enqueue again. Return 202 only
after commit; if commit outcome is ambiguous, return an error and require retry
with the same idempotency key.

### B. Outbox publication

```text
leases = await to_thread(lease_pending_rows)
for lease in leases:
    try:
        result = await redis_streams.publish(
            stream, RedisEvent(str(lease.event_id), lease.envelope)
        )
    except RedisPublicationOutcomeUnknown:
        await to_thread(record_ambiguous_failure_if_lease_still_owned, lease)
    except RedisIntegrationError as error:
        await to_thread(record_failure_and_backoff_if_lease_still_owned, lease, error)
    else:
        await to_thread(record_published_if_lease_still_owned, lease, result.entry_id)
```

`lease_pending_rows` is one short transaction: select eligible `PENDING` rows
with `FOR UPDATE SKIP LOCKED`, set owner/generation/expiry and increment the
attempt, return immutable lease values, then commit. Make no Redis call while
holding database locks. Each publication result is recorded in a separate
transaction with `WHERE state='LEASED' AND lease_owner=:owner AND
lease_generation=:generation`; a stale publisher cannot change a newer lease.
Mark `PUBLISHED` only after an XADD response. Never replace `PROCESSED` or
`QUARANTINED` with `PUBLISHED`.

An XADD timeout is ambiguous: Redis may already contain the entry. Retry using
the same application event ID; duplicates are expected and consumer receipts
make them harmless. A Redis entry ID is recorded for diagnostics, never used as
the event identity.

### C. Consumer processing

```text
entries = await redis_streams.read_group(stream, group, consumer, bounded_count, block_ms)
for entry in entries:
    result = await to_thread(process_one_in_fresh_session, entry)
    if result.durable:
        await redis_streams.acknowledge(entry.stream, group, entry.entry_id)
```

`process_one` opens a fresh `Session` inside the worker thread and owns one
short `READ COMMITTED` transaction:

1. Lock the matching outbox row by event ID, then attempt the unique processing
   receipt insertion exactly once in this transaction using
   `ON CONFLICT DO NOTHING`.
2. If the receipt already exists, treat this as a completed duplicate; do not
   repeat effects.
3. Otherwise load the authoritative telemetry event from PostgreSQL, apply
   deterministic per-event projection updates, and enqueue or mark affected
   event-time detection windows due.
4. Insert the receipt, persist those effects and set the outbox state to
   `PROCESSED` in the same transaction. Commit. `PROCESSED` means the event
   was durably projected and scheduled; it does not mean a scheduled detection
   evaluation has completed.
5. Only after commit, call XACK. If XACK is ambiguous or the process crashes
   after commit, redelivery finds the receipt and becomes a no-op before ACK.

Never ACK on receipt or before commit. A database error leaves the entry pending.
Malformed envelopes are recorded in durable quarantine before ACK; store
stream/group/entry IDs, a payload digest and a sanitized error code, not secret
payloads. If quarantine persistence fails, leave the entry pending.

### D. Reconciliation

The database is the reconciliation source:

- Reclaim expired `LEASED` rows. If a matching durable receipt exists, set
  `PROCESSED`; otherwise return the row to `PENDING` with backoff.
- Requeue stale `PUBLISHED` rows with no receipt. Redis lookup may reduce
  needless duplicates, but stream presence/absence is never proof of completion.
- When XAUTOCLAIM reports deleted pending-entry IDs, map the stream entry ID
  back to its outbox row when a publication result recorded that ID; if no
  receipt exists, make that durable event eligible for republish. If an
  ambiguous XADD left no durable entry-ID mapping, record the missing pending
  ID as an anomaly and rely on the stale published-but-unprocessed outbox scan
  to recover by application event ID. Missing Redis data never deletes the
  PostgreSQL event.
- Never republish `PROCESSED` rows. `QUARANTINED` rows require an audited
  operator redrive that retains the event ID and records the reason.

### E. Scheduled detection and evidence

The consumer transaction above only persists event-level effects and schedules
affected windows. Detection evaluation has a separate durable lifecycle:

1. Claim due windows in a short database transaction using
   `FOR UPDATE SKIP LOCKED`; record owner, generation, expiry, input revision
   and event-time watermark. Commit before evaluating.
2. Load a bounded snapshot at that revision and run the detection engine as a
   deterministic, side-effect-free function. If evidence is warranted, collect
   bounded external snapshots outside any database transaction.
3. In a new transaction, lock the window and verify lease generation and input
   revision. If newer late data invalidated the snapshot, reschedule at the
   new revision instead of committing a stale decision.
4. Insert the unique evaluation receipt, apply the decision through the
   database-enforced incident correlation key, persist available immutable
   evidence, and enqueue durable evidence retry jobs for unavailable providers.
   Mark the window complete and commit these effects atomically.

An evidence retry worker claims jobs with the same bounded lease/fencing
pattern, performs provider I/O outside the transaction, then records evidence
or a sanitized retry/quarantine outcome in a new transaction. Failure to
collect external evidence must not erase the detection decision. Detection
state uses explicit configured hysteresis/cooldown transitions; it must not
bypass existing incident status-transition behavior or silently close an
acknowledged/investigating incident.

### F. Failure behavior

- Use bounded exponential backoff with jitter and a maximum attempt count.
  Persist attempt outcomes and sanitized error codes. Exhaustion moves work to
  `QUARANTINED`; it is not silently discarded.
- Redis outage/OOM after ingestion commit does not undo acceptance. Retry the
  outbox. Admit new requests only below configured backlog count/age/byte
  watermarks; above them return 503 with `Retry-After`, never drop accepted data.
- Enforce a hard admission ceiling under concurrency with a transaction-scoped
  PostgreSQL advisory lock around the backlog check and insert, or explicitly
  choose a soft watermark with bounded overshoot.
- Keep stream retention disabled initially. Later trimming may remove only
  entries whose durable processing receipts exist for every required processor
  and which are not pending in any consumer group. Never trim/delete pending
  messages. PostgreSQL remains the replay source after Redis data loss.

## 6. State, concurrency, and lifecycle

**Outbox:** `PENDING → LEASED → PUBLISHED → PROCESSED`. Expired `LEASED` and
stale unprocessed `PUBLISHED` rows return to `PENDING`; retry exhaustion moves
to `QUARANTINED`; only explicit audited redrive returns quarantine to pending.
`PROCESSED` is terminal for automatic publication and records durable consumer
projection/window scheduling, not completion of the independent
detection-window lifecycle.

Use PostgreSQL `READ COMMITTED`, unique constraints, conditional updates and
row locks rather than global serializable transactions. Standard lock order:
service admission lock → credential/service rows → sorted idempotency keys →
outbox row → processing receipt → detection window/state → correlation
key/incident → evidence. Publisher and reconciler lock outbox rows with
`SKIP LOCKED`; consumer/reconciler must use the same outbox-before-receipt
order. Use database time for lease comparisons.
For a batch, lock/check idempotency keys in sorted key order while preserving
request order only when assembling the response. Authentication and active
service revalidation occur before those key locks within the same transaction.

Multiple publishers claim disjoint rows; lease generations fence late results.
Multiple consumers may receive duplicates or reclaim during slow processing;
the unique receipt serializes durable effects. Set XAUTOCLAIM idle time above
normal processing duration and add lease/claim extension for longer work.
Consumer groups are created idempotently with MKSTREAM and a deliberate
start ID; initial replay should start at `0-0`, not skip existing entries.

Detection evaluation is scheduled separately from per-event ingestion. The
consumer durably schedules affected event-time windows. The scheduler evaluates
bounded-lateness windows, persists evaluation state, and applies hysteresis and
cooldown transitions with a unique window/rule key. Stateful evaluation for a
given service/rule/version must be ordered by event-time window: lease only the
earliest due window and serialize against a durable rule-state version. A
worker may evaluate outside database locks, but it must fence its final write
against the state/window revision and reschedule if stale. Late-data policy and
rule thresholds require contract decisions. Correlation must use a unique
database key, not an in-memory lookup or the current non-unique fingerprint
index. Detection-state transitions must be persisted with event-time/source
revision. A proposed rule-state progression is
`NORMAL → PENDING_BREACH → FIRING → PENDING_RECOVERY → NORMAL`; threshold,
dwell-time and cooldown semantics must be ratified before implementation.
Telemetry-driven incident lifecycle transitions are future implementation
work, not existing Phase 3.4 behavior; this contract layer does not change
incident statuses or existing API semantics.

Evidence adapters do not receive a database session and do no remote I/O inside
a transaction. Collect a bounded, reproducible snapshot first; then persist the
incident/correlation decision and available evidence atomically. If remote
evidence is unavailable, preserve the detection decision and schedule durable
evidence retry rather than blocking or losing the incident.

Run publisher, consumer, reconciler, detection scheduler, and evidence retry
worker as separately supervised processes, not inside API request handlers.
Graceful shutdown stops polling, waits a bounded time for active work, ACKs
only committed work, and lets unfinished leases/pending entries expire for
recovery. API ingestion continues during Redis outages while PostgreSQL is
healthy and backlog remains below its admission limit.

### Implemented pure detection foundation (P3.5.1-07)

This section records implemented library contracts; the proposed API and
runtime components in section 3 remain unimplemented.

`backend/app/detection/` contains immutable typed decisions, UTC half-open
window and coverage logic, exact monotonic counter aggregation, multi-window
availability and histogram burn-rate evaluators, deterministic bounded log
signatures, explicit heartbeat state transitions with idempotent evaluation
intervals and a required recovery cursor, a static-threshold baseline, and
canonical decision receipts. The default watermark delay is 120 seconds and
evaluation cadence is 60 seconds. Availability defaults to a 99.9% SLO,
with critical/high/medium/low burn thresholds 14.4/6/3/1 over 1h+5m, 6h+30m,
24h+2h, and 72h+6h windows. Both windows must meet their threshold. Latency
uses the exact `http.server.request.duration` histogram boundary in seconds;
missing boundaries are unknown, never interpolated.

The library has no scheduler, database query layer, automatic incident
creation, correlation, or resolution behavior. Log bursts are supporting
signals, not proof of an outage. Heartbeat absence means expected telemetry is
missing and remains suppressed when configured pipeline health is degraded.
Detection receipts persist sufficient aggregates and state only when supplied
by the caller; durable receipt storage remains future work.
For deterministic live evaluation and replay, the evaluation time is fixed,
the event-time watermark is `evaluation_time - 120 seconds`, and the arrival
cutoff is `evaluation_time - configured_bounded_lateness`. Only observations
whose event time is before or at the watermark and whose receipt/arrival time
is before or at the cutoff participate unless explicitly marked unavailable.
Stale, out-of-order or post-cutoff observations are ignored and cannot mutate
detector state.

Counter and histogram aggregation requires compatible series and known
measurement intervals. Overlapping intervals are flagged invalid and their
counts are not added twice; partial delta intervals are not extrapolated.
Conflicting duplicate samples, ambiguous resets, and incompatible histogram
layouts produce invalid or unknown evaluations rather than a confident result.
Only in-window measurements and the required cumulative predecessor affect an
aggregate; unrelated historical and future resets or conflicts are ignored.

Heartbeat recovery requires the heartbeat to be present at the evaluation
watermark and distinct healthy observations spaced by the expected interval
within a configured tolerance. Recurring absence breaks the recovery streak;
stale evaluations are ignored, and pipeline suppression preserves firing state
without counting suppressed intervals. Log bursts deduplicate stable event IDs
before counting, reject conflicting IDs, and require fresh schedule-aligned
windows. Invalid or unavailable windows cannot expose actionable firing
signatures; signatures and supporting references are bounded and ordered
deterministically. Receipts include canonical rule configuration, aggregate
inputs, and state needed to replay a decision; the replay test invokes the
detector again from reconstructed receipt inputs. Receipt persistence remains
future work.

### P3.5.1-08 foundation freeze and migration gate

The telemetry contracts, normalization boundary, tenant/service credential
models, idempotency ledger, TimescaleDB hypertable, transactional outbox,
processing receipts, stream quarantine, Redis Streams reliability primitives,
pure detection algorithms and deterministic receipt replay form the frozen
P3.5.1 foundation. The migration chain has one head, `3c8d9f4e6a10`, whose
parent is `59ebb7a59cce`. Disposable migration tests verify upgrade,
legacy-row/default-tenant preservation, downgrade, re-upgrade and role
separation. No permanent database has been migrated.

The readiness entry points now have explicit stages:
`-SchemaStage Base` checks revision `59ebb7a59cce` and preserves the legacy
schema contract; `-SchemaStage Telemetry` checks revision `3c8d9f4e6a10` and
the telemetry objects. The stage is caller-selected and is never inferred from
the observed revision. `infrastructure/timescaledb/verify-readiness-telemetry.sql`
checks the migration-derived tables, constraints, hypertable partitioning,
chunk interval, role/privilege boundaries and absence of unintended retention
policy. `provision-roles.sql` and
`verify-roles.sql` conditionally account for telemetry tables and their
least-privilege grants; `final-sync.ps1`'s base-revision guard is for the
pre-migration source synchronization stage.

Database-backed detection scheduling, ingestion endpoints, publisher and
consumer workers, incident correlation, automatic incident creation and
lifecycle processing remain future work. P3.5.2 must not start until this
readiness gate is resolved and the permanent migration is separately approved.

## 7. Deterministic test plan

Keep current single-process tests on the protected candidate `calmops_test` and
isolated test Redis. Existing `db_session` wraps a connection in an outer
transaction/savepoint; it cannot expose commits to a second process and is not
suitable for concurrency/crash tests.

For multi-process tests, provision a disposable PostgreSQL/TimescaleDB instance
and Redis instance with unique test-run container names, volumes, networks,
loopback-only ports, and dedicated credentials. Each worker process gets its
own SQLAlchemy engine/session factory and joins the same test stack. Never point
these tests at development containers. Reset/delete only the disposable
test-run resources after identity checks; do not use FLUSHALL/FLUSHDB.

Use barriers and explicit failpoints to test:

- Outbox insert failure rolls back telemetry and idempotency records.
- Concurrent duplicate submissions produce one event and one outbox row;
  changed payload under the same key conflicts.
- Redis unavailable after DB commit still leaves accepted durable work.
- Publisher crash before XADD, after XADD before outcome recording, and lease
  expiry/reclaim; stale lease owners cannot overwrite new state.
- Consumer crash before commit leaves pending work; crash after commit before
  ACK redelivers without duplicate effects.
- Duplicate deliveries, Redis data loss, deleted XAUTOCLAIM IDs, reconciliation,
  poison-message quarantine, and explicit redrive.
- OOM/backpressure preserves prior stream entries and accepted PostgreSQL data.
- Safe retention never removes pending or unprocessed entries.
- Multiple publishers/consumers and schedulers do not double-create receipts,
  incidents, or evidence.
- Late data invalidating an evaluation snapshot causes a fenced reschedule;
  evidence-provider failure preserves the incident decision and retries the
  durable evidence job.

## 8. Decisions to ratify before implementation

1. Credential issuance, storage, rotation, revocation and service authorization.
2. Exact JSON schema/version, OpenTelemetry semantic-convention version,
   supported metric point types, batch/body/attribute limits and response shape.
3. Idempotency-key grammar and retention period; behavior for very late events.
4. Hypertable partition dimensions, retention windows and any compression policy.
5. Stream/group names, processor versioning, lease duration, retry schedule,
   attempt cap, reclaim idle time and quarantine/redrive audit policy.
6. Backlog count/age/byte thresholds and whether admission is strict or
   watermark-based.
7. Detection rules, window size, allowed lateness, hysteresis, cooldown,
   detection-state transitions, incident correlation key and reopen/resolve
   behavior.
8. Evidence sources, sensitivity/redaction rules, bundle format, immutability
   enforcement and retention.
9. Disposable multi-process test-stack lifecycle and required container image
   pins.

## 9. Technical debt and implementation gate

- The workspace Git index currently reports zero tracked files. A meaningful
  tracked-file secret audit is still required before any commit; first establish
  the intended tracked baseline, then scan staged/tracked content and verify
  protected `.env`/credential files remain excluded.
- The standalone Pylance MCP interpreter previously reported an unrelated
  Python 3.11 environment. The VS Code environment is verified to use the root
  `.venv` Python 3.12.10; this historical MCP discrepancy is not a current
  implementation failure.
- No PostgreSQL MCP tools were needed for this contract/normalization milestone.
  Pydantic documentation was retrieved with Context7 for P3.5.1-05.
- P3.5.1-04 itself was documentation-only. P3.5.1-05 adds schemas and pure
  normalization only; it creates no API, persistence worker, infrastructure,
  credential, database record, or applied migration.

P3.5.1-06 through P3.5.1-08 implementation and acceptance work are historical
completed phases except for the separately gated Git baseline and permanent
migration. Database-backed scheduling, ingestion, workers and incident
lifecycle behavior remain outside this frozen foundation.
