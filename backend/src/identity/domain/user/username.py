"""Normalized username value."""

import re
from dataclasses import dataclass

from identity.domain.errors import IdentityValidationError

_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")


@dataclass(frozen=True, slots=True)
class Username:
    value: str

    def __post_init__(self) -> None:
        normalized = self.value.strip().lower()
        if not _USERNAME.fullmatch(normalized):
            raise IdentityValidationError(
                "Username must use letters, numbers, dots, underscores or hyphens"
            )
        object.__setattr__(self, "value", normalized)
