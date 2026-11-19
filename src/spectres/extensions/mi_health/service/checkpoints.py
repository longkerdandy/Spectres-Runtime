"""Mi Health-owned checkpoints committed atomically with Core health records."""

from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from spectres.extensions.mi_health.mapping import PROVIDER
from spectres.extensions.mi_health.models import MiHealthSyncCheckpoint
from spectres.health.ingestion import HealthIngestionService, HealthRecord, HealthRepository


class CheckpointConflictError(RuntimeError):
    """A synchronization checkpoint changed while its provider window was read."""


class MiHealthCheckpointRepository:
    """Issue Mi Health checkpoint writes inside a caller-owned transaction."""

    def __init__(self, session: Session) -> None:
        """Bind all operations to one explicit SQLAlchemy session."""
        self._session = session

    def checkpoint(self, user_id: str, stream: str) -> MiHealthSyncCheckpoint | None:
        """Read one owner/stream checkpoint."""
        return self._session.get(MiHealthSyncCheckpoint, (user_id, stream))

    def checkpoints(self, user_id: str) -> list[MiHealthSyncCheckpoint]:
        """Read every Mi Health checkpoint for one owner."""
        statement = select(MiHealthSyncCheckpoint).where(MiHealthSyncCheckpoint.user_id == user_id).order_by(MiHealthSyncCheckpoint.stream)
        return list(self._session.scalars(statement))

    def mark_started(self, user_id: str, stream: str, *, now: datetime) -> int:
        """Record an attempt and return the revision required for its commit."""
        current = self.checkpoint(user_id, stream)
        if current is None:
            current = MiHealthSyncCheckpoint(user_id=user_id, stream=stream, last_run_started_at=now)
            self._session.add(current)
            self._session.flush()
            return current.revision
        current.last_run_started_at = now
        self._session.flush()
        return current.revision

    def mark_failed(self, user_id: str, stream: str, *, error_code: str, now: datetime) -> None:
        """Record a safe stream failure without advancing its successful window."""
        current = self.checkpoint(user_id, stream)
        if current is None:
            current = MiHealthSyncCheckpoint(user_id=user_id, stream=stream)
            self._session.add(current)
        current.last_failed_at = now
        current.consecutive_failures += 1
        current.last_error_code = error_code[:64]
        current.revision += 1

    def complete_window(
        self,
        user_id: str,
        stream: str,
        *,
        expected_revision: int,
        window_end: int,
        backfill_completed: bool,
        records: Sequence[HealthRecord],
        health: HealthRepository,
        now: datetime,
    ) -> None:
        """Commit one complete health window and advance its Mi Health checkpoint."""
        current = self.checkpoint(user_id, stream)
        if current is None or current.revision != expected_revision:
            raise CheckpointConflictError("Mi Health synchronization checkpoint changed during synchronization")
        for record in records:
            health.upsert(user_id, PROVIDER, record, now=now)
        current.last_successful_window_end = window_end
        current.backfill_completed = backfill_completed
        current.last_succeeded_at = now
        current.last_error_code = None
        current.consecutive_failures = 0
        current.revision += 1
        self._session.flush()

    def delete_owner(self, user_id: str) -> None:
        """Delete only one owner's Mi Health checkpoints."""
        self._session.execute(delete(MiHealthSyncCheckpoint).where(MiHealthSyncCheckpoint.user_id == user_id))


class MiHealthCheckpointService:
    """Manage Mi Health checkpoints and their atomic Core health writes."""

    def __init__(self, session_factory: sessionmaker[Session], *, ingestion: HealthIngestionService) -> None:
        """Inject the Extension session factory and Core health ingestion service."""
        self._session_factory = session_factory
        self._ingestion = ingestion

    def repository(self, session: Session) -> MiHealthCheckpointRepository:
        """Create a checkpoint repository participating in an existing transaction."""
        return MiHealthCheckpointRepository(session)

    def checkpoint(self, user_id: str, stream: str) -> MiHealthSyncCheckpoint | None:
        """Read one detached checkpoint for sync planning."""
        with self._session_factory() as session:
            state = self.repository(session).checkpoint(user_id, stream)
            if state is not None:
                session.expunge(state)
            return state

    def checkpoints(self, user_id: str) -> list[MiHealthSyncCheckpoint]:
        """Read detached checkpoints for owner-scoped status responses."""
        with self._session_factory() as session:
            states = self.repository(session).checkpoints(user_id)
            for state in states:
                session.expunge(state)
            return states

    def mark_started(self, user_id: str, stream: str) -> int:
        """Persist a stream attempt start and return its optimistic revision."""
        with self._session_factory() as session, session.begin():
            return self.repository(session).mark_started(user_id, stream, now=datetime.now(UTC))

    def mark_failed(self, user_id: str, stream: str, *, error_code: str) -> None:
        """Persist only a typed error code and failure timestamps."""
        with self._session_factory() as session, session.begin():
            self.repository(session).mark_failed(user_id, stream, error_code=error_code, now=datetime.now(UTC))

    def complete_window(
        self,
        user_id: str,
        stream: str,
        *,
        expected_revision: int,
        window_end: int,
        backfill_completed: bool,
        records: Sequence[HealthRecord],
    ) -> None:
        """Commit one provider window together with its Extension-owned checkpoint."""
        with self._session_factory() as session, session.begin():
            now = datetime.now(UTC)
            self.repository(session).complete_window(
                user_id,
                stream,
                expected_revision=expected_revision,
                window_end=window_end,
                backfill_completed=backfill_completed,
                records=records,
                health=self._ingestion.repository(session),
                now=now,
            )

    def delete_owner(self, user_id: str, *, session: Session | None = None) -> None:
        """Delete owner checkpoints alone or within the unbind transaction."""
        if session is not None:
            self.repository(session).delete_owner(user_id)
            return
        with self._session_factory() as owned_session, owned_session.begin():
            self.repository(owned_session).delete_owner(user_id)
