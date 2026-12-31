"""Optional account display-name value."""

from dataclasses import dataclass

from identity.domain.errors import IdentityValidationError


@dataclass(frozen=True, slots=True)
class DisplayName:
    value: str

    def __post_init__(self) -> None:
        normalized = self.value.strip()
        if not normalized or len(normalized) > 100:
            raise IdentityValidationError("Display name must contain 1 to 100 characters")
        object.__setattr__(self, "value", normalized)
