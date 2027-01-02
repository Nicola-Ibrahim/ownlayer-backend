"""Identity application failures that are not domain validation errors."""


class IdentityServiceUnavailable(Exception):
    code = "database_unavailable"
    message = "Database unavailable"

    def __init__(self) -> None:
        super().__init__(self.message)
