"""Short worker-recovery transactions for transactional outbox messages."""

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.source_control.repository_creation import RepositoryCreationStatus
from hub.domain.source_control.source_import import SourceImportStatus
from hub.infra.persistence.onboarding.models import ProjectOnboardingRow
from hub.infra.persistence.source_control.operation_models import (
    PrivateRepositoryCreationRow,
    SourceImportArchiveRow,
    SourceImportRow,
)
from ownlayer_contracts import (
    ExecutionMessage,
)
from ownlayer_contracts.hosting import (
    configure_hosting_delivery,
    disconnect_hosting_delivery,
    publish_hosting_configuration,
)
from ownlayer_contracts.source_control import (
    create_private_repository,
    import_source,
)
from shared.db.database_time import database_now
from shared.outbox.repository import enqueue_or_rearm_outbox_message
from worker.jobs.outbox_contracts import OutboxRecovery


class SQLAlchemyOutboxRecovery(OutboxRecovery):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def rearm(self, messages: Sequence[ExecutionMessage], *, cooldown: timedelta) -> int:
        changed = 0
        async with self._sessions() as session, session.begin():
            now = await database_now(session, clock="wall")
            for message in messages:
                changed += await enqueue_or_rearm_outbox_message(
                    session,
                    message.topic,
                    message.payload,
                    message.message_id,
                    now=now,
                    cooldown=cooldown,
                )
        return changed

    async def recover_hosting_mutations(self, *, cooldown: timedelta) -> int:
        async with self._sessions() as session, session.begin():
            now = await database_now(session, clock="wall")
            rows = await session.execute(
                select(
                    ProjectOnboardingRow.project_id,
                    ProjectOnboardingRow.stage,
                    ProjectOnboardingRow.revision,
                )
                .where(
                    ProjectOnboardingRow.stage.in_(
                        (
                            ProjectOnboardingStage.CONFIGURATION_PUBLISHING.value,
                            ProjectOnboardingStage.DELIVERY_CONFIGURING.value,
                            ProjectOnboardingStage.DELIVERY_DISCONNECTING.value,
                        )
                    )
                )
                .order_by(ProjectOnboardingRow.updated_at)
                .limit(100)
            )
            messages: list[ExecutionMessage] = []
            for project_id, stage, revision in rows:
                if stage == ProjectOnboardingStage.CONFIGURATION_PUBLISHING.value:
                    messages.append(publish_hosting_configuration(project_id, revision))
                elif stage == ProjectOnboardingStage.DELIVERY_CONFIGURING.value:
                    messages.append(configure_hosting_delivery(project_id, revision))
                else:
                    messages.append(disconnect_hosting_delivery(project_id, revision))
            return await self._rearm_in_session(session, messages, now, cooldown)

    async def recover_external_source_operations(self, *, cooldown: timedelta) -> int:
        async with self._sessions() as session, session.begin():
            now = await database_now(session, clock="wall")
            creation_ids = await session.scalars(
                select(PrivateRepositoryCreationRow.id)
                .where(
                    PrivateRepositoryCreationRow.status == RepositoryCreationStatus.PENDING.value
                )
                .order_by(PrivateRepositoryCreationRow.created_at)
                .limit(100)
            )
            import_ids = await session.scalars(
                select(SourceImportRow.id)
                .join(
                    SourceImportArchiveRow,
                    SourceImportArchiveRow.import_id == SourceImportRow.id,
                )
                .where(SourceImportRow.status == SourceImportStatus.PENDING.value)
                .order_by(SourceImportRow.created_at)
                .limit(100)
            )
            messages: list[ExecutionMessage] = [
                *(create_private_repository(item) for item in creation_ids),
                *(import_source(item) for item in import_ids),
            ]
            return await self._rearm_in_session(session, messages, now, cooldown)

    @staticmethod
    async def _rearm_in_session(
        session: AsyncSession,
        messages: Iterable[ExecutionMessage],
        now: datetime,
        cooldown: timedelta,
    ) -> int:
        changed = 0
        for message in messages:
            changed += await enqueue_or_rearm_outbox_message(
                session,
                message.topic,
                message.payload,
                message.message_id,
                now=now,
                cooldown=cooldown,
            )
        return changed
