"""Typed outcomes returned by application modules."""

from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from pydantic.json_schema import SkipJsonSchema


class Failure(BaseModel):
    """An expected application error and its optional structured details."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True, extra="forbid")

    error: SkipJsonSchema[Exception] = Field(repr=False, exclude=True)
    details: dict[str, JsonValue] = Field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Result[T]:
    # The tuple distinguishes a successful None from a failure.
    _outcome: tuple[T] | Failure

    @staticmethod
    def ok[ValueT](value: ValueT) -> Result[ValueT]:
        return Result((value,))

    @staticmethod
    def fail[ValueT](
        error: Exception, *, details: dict[str, JsonValue] | None = None
    ) -> Result[ValueT]:
        return Result(Failure(error=error, details={} if details is None else details))

    @property
    def is_ok(self) -> bool:
        return not self.is_fail

    @property
    def is_fail(self) -> bool:
        return isinstance(self._outcome, Failure)

    @property
    def value(self) -> T:
        if isinstance(self._outcome, Failure):
            raise ValueError("A failed result has no value")
        return self._outcome[0]

    @property
    def failure(self) -> Failure:
        if isinstance(self._outcome, Failure):
            return self._outcome
        raise ValueError("A successful result has no failure")

    def on_match[SuccessT, FailureT](
        self, on_ok: Callable[[T], SuccessT], on_fail: Callable[[Failure], FailureT]
    ) -> SuccessT | FailureT:
        if isinstance(self._outcome, Failure):
            return on_fail(self._outcome)
        return on_ok(self._outcome[0])
