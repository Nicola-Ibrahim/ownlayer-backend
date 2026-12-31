"""Health and readiness response models."""

from typing import Literal

from api.core.schemas import Contract


class LivenessResponse(Contract):
    status: Literal["alive"]


class ReadinessResponse(Contract):
    status: Literal["ready"]
