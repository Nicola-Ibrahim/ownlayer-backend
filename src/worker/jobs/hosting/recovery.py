"""Rearm durable hosting mutations whose worker was interrupted."""

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.application.messages.hosting import (
    HostingConfigurationPublicationRequested,
    HostingDeliveryConfigurationRequested,
    HostingDeliveryDisconnectionRequested,
)
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.infra.persistence.database_time import database_now
from hub.infra.persistence.models.onboarding import ProjectOnboardingRow
from worker.persistence.outbox import WorkerTransactionalOutbox


class RecoverHostingMutationsJob:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def execute(self, *, cooldown: timedelta) -> int:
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
            outbox = WorkerTransactionalOutbox(session)
            count = 0
            for project_id, stage, revision in rows:
                message = (
                    HostingConfigurationPublicationRequested(project_id, revision)
                    if stage == ProjectOnboardingStage.CONFIGURATION_PUBLISHING.value
                    else HostingDeliveryConfigurationRequested(project_id, revision)
                    if stage == ProjectOnboardingStage.DELIVERY_CONFIGURING.value
                    else HostingDeliveryDisconnectionRequested(project_id, revision)
                )
                count += int(await outbox.rearm(message, now=now, cooldown=cooldown))
            return count
