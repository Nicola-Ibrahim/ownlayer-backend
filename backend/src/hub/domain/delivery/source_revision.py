"""An immutable source-control commit identity."""

import re
from dataclasses import dataclass

from hub.domain.errors import DomainError

_COMMIT_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


@dataclass(frozen=True, slots=True)
class SourceRevision:
    commit_sha: str

    def __post_init__(self) -> None:
        if not isinstance(self.commit_sha, str) or not _COMMIT_SHA.fullmatch(self.commit_sha):
            raise DomainError("Source revision must be an immutable Git commit SHA.")
