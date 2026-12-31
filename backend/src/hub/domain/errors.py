"""Safe, transport-independent domain errors."""


class DomainError(Exception):
    """Base for expected domain rule violations."""

    code = "domain_error"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or type(self).code


class LeaseViolation(DomainError):
    """A requested lease violates time or lifecycle policy."""

    code = "lease_violation"


class TransitionViolation(DomainError):
    """A requested status change violates the lifecycle state machine."""

    code = "invalid_resource_transition"


class ResourceScopeMismatch(DomainError):
    """An admission snapshot belongs to another project, environment, or target."""

    code = "resource_scope_mismatch"


class ResourceQuotaExceeded(DomainError):
    """The request exceeds a configured project or provider capacity."""

    code = "resource_quota_exceeded"


class ResourceQuotaUnconfigured(DomainError):
    """A resource request has no configured project or target budget."""

    code = "resource_quota_unconfigured"


class ResourceNotReady(DomainError):
    """The resource cannot currently provide a client connection."""

    code = "resource_not_ready"


class MembershipPolicyViolation(DomainError):
    """A membership change would violate project administrator policy."""

    code = "membership_policy_violation"


class InvalidProjectRole(DomainError):
    """A membership was assigned a role outside the supported project roles."""

    code = "invalid_project_role"

    def __init__(self) -> None:
        super().__init__("Unknown project role")
