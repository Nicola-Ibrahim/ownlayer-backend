class AuthenticationRejected(Exception):
    code = "unauthenticated"
    message = "A valid browser session is required"

    def __init__(self) -> None:
        super().__init__(self.message)


class SessionAuthenticationRejected(AuthenticationRejected):
    code = "authentication_rejected"
    message = "Credentials or browser session are invalid"


class IdentityValidationError(Exception):
    code = "invalid_identity_input"

    def __init__(self, message: str = "Invalid identity input") -> None:
        self.message = message
        super().__init__(message)
