"""Authoritative row reconstruction for customer server aggregates."""

from typing import Any, cast

from hub.domain.infrastructure.server import CustomerServerStatus, CustomerVps, VpsInspection
from hub.infra.persistence.infrastructure.models import CustomerVpsRow


def server_from_row(row: CustomerVpsRow) -> CustomerVps:
    inspection = (
        None if row.inspection is None else VpsInspection(**cast(dict[str, Any], row.inspection))
    )
    return CustomerVps(
        id=row.id,
        organization_id=row.organization_id,
        name=row.name,
        hostname=row.hostname,
        port=row.port,
        username=row.username,
        host_key_fingerprint=row.host_key_fingerprint,
        status=CustomerServerStatus(row.status),
        version=row.version,
        created_at=row.created_at,
        verified_at=row.verified_at,
        inspection=inspection,
    )
