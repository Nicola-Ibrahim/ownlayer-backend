"""Create Worker database state for build and deployment execution claims."""

from alembic import op

from worker.persistence import deployment_execution as _deployment_execution
from worker.persistence import image_build_execution as _image_build_execution
from worker.persistence.base import WorkerBase

revision = "20261231_04"
down_revision = "20261230_03"
branch_labels = None
depends_on = None

_TABLES = (
    "worker_image_build_executions",
    "worker_deployment_executions",
)


def upgrade() -> None:
    _ = (_image_build_execution, _deployment_execution)
    bind = op.get_bind()
    for table_name in _TABLES:
        WorkerBase.metadata.tables[table_name].create(bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    for table_name in reversed(_TABLES):
        WorkerBase.metadata.tables[table_name].drop(bind, checkfirst=True)
