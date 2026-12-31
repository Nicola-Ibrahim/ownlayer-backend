"""JWT transport for browser sessions; database session rows remain authoritative."""

from datetime import datetime
from uuid import UUID

import jwt
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from jwt import InvalidTokenError

from identity.application.interfaces.session_tokens import SessionTokenIssuer, SessionTokenVerifier

_ISSUER = "developers-hub"
_AUDIENCE = "developers-hub-browser"
_ALGORITHM = "HS256"
_INFO = b"developers-hub/browser-session-jwt/v1"


class JwtSessionTokens(SessionTokenIssuer, SessionTokenVerifier):
    def __init__(self, token_pepper: str) -> None:
        self._key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_INFO).derive(
            token_pepper.encode()
        )

    def issue(
        self, subject: str, session_id: UUID, issued_at: datetime, expires_at: datetime
    ) -> str:
        return jwt.encode(
            {
                "iss": _ISSUER,
                "aud": _AUDIENCE,
                "sub": subject,
                "jti": str(session_id),
                "iat": int(issued_at.timestamp()),
                "exp": int(expires_at.timestamp()),
            },
            self._key,
            algorithm=_ALGORITHM,
        )

    def principal(self, token: str) -> tuple[UUID, UUID | None] | None:
        try:
            claims = jwt.decode(
                token,
                self._key,
                algorithms=[_ALGORITHM],
                issuer=_ISSUER,
                audience=_AUDIENCE,
                options={"require": ["iss", "aud", "sub", "jti", "iat", "exp"]},
            )
            user_id = UUID(claims["sub"])
            try:
                session_id = UUID(claims["jti"])
            except TypeError, ValueError:
                # Legacy, correctly signed sessions used a random opaque jti.
                return user_id, None
            return user_id, session_id
        except InvalidTokenError:
            return None
        except KeyError, TypeError, ValueError:
            return None
