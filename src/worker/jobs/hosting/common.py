"""Shared support for durable hosting mutations."""

import re

from worker.errors import WorkerFailure, WorkerFailureKind

_MANAGED_SECRET_NAMES = (
    "DEPLOYMENT_ENDPOINT_URL",
    "DEPLOY_SSH_HOST",
    "DEPLOY_SSH_PORT",
    "DEPLOY_SSH_USER",
    "DEPLOY_SSH_PRIVATE_KEY",
    "DEPLOY_SSH_HOST_KEY_FINGERPRINT",
)


def _operation_error(code: str, message: str, kind: WorkerFailureKind) -> WorkerFailure:
    return WorkerFailure(code, message, kind=kind)


def _error_code(value: str) -> str:
    return value if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value) else "provider_failure"
