# Identity use cases

Identity owns accounts and browser sessions. A protected use case gets an immutable
`AuthenticatedPrincipal` from its Dishka `Scope.ACTION` context. IdentityFacade validates
the signed token, revalidates the database session and security version in the action's
Unit of Work, checks CSRF for browser mutations, asks OPA, then resolves the handler. Project
selection and project membership are not part of Identity; Hub authorizes each project target.

The API tree has no frontend application. API consumers should remove login project fields,
stop calling the removed active-project endpoint, and read project membership from Hub. The
browser principal no longer contains project memberships or a CSRF secret. OpenAPI is the
updated public contract.

## CQRS operations

| Operation | Inputs | Handler dependencies and result | Authorization | Disposition |
| --- | --- | --- | --- | --- |
| `LoginCommand` | `username`, `password` | User and session repositories, password/token services; `LoginResult` | Public login; throttling and rejected attempts persist | Retained. Facade coordinates credential read, password verification outside the transaction, and atomic throttle/session persistence. |
| `LogoutCommand` | None | Session repository and principal; `None` | OPA: authenticated user owns the current session | Retained. |
| `GetProfileQuery` | None | User repository and principal; `UserProfile` | OPA: authenticated user owns the profile | Renamed from `ProfileQuery` / `ReadProfileHandler`. |
| `UpdateProfileCommand` | Nullable `display_name` | User repository and principal; `UserProfile` | OPA: authenticated user owns the profile; valid CSRF | Retained. Null clears the display name. |
| `ChangePasswordCommand` | `current_password`, `new_password` | User/session repositories, password hasher and principal; `None` | OPA: authenticated user owns the account; valid CSRF; security version is rechecked before persistence | Retained. Password verification and hashing occur between short read and write transactions. |
| `CreateUserCommand` | `username`, `password` | User repository and password hasher; `UserCreated` | Internal Facade entry point; OPA system action | Retained. Constructs a User aggregate and persists it with its password hash. |
| `ActivateUserCommand` | `user_id` | User repository; `None` | Internal Facade entry point; OPA system action | Replaces the generic status command. User owns activation state and security-version changes. |
| `DeactivateUserCommand` | `user_id` | User, session and Hub project-access repositories; `None` | Internal Facade entry point; OPA system action | Deactivation invalidates sessions and password setup links atomically. Hub enforces the final-project-admin invariant. |
| `ListSessionsQuery` | `limit`, nullable cursor, nullable current-session filter | Session repository and principal; tuple of `SessionDetails` | OPA: authenticated user owns the session collection | Retained. Removed actor and current-session IDs from the query. |
| `RevokeSessionCommand` | `session_id` | Session repository and principal; `None` | OPA checks confirmed target existence and session ownership; valid CSRF | Retained. |
| `RevokeAllSessionsCommand` | None | Session repository and principal; revoked count (`int`) | OPA: authenticated user owns the session collection; valid CSRF | Retained. Removed actor ID and wrapper result. |
| `StartPasswordSetupCommand` | `user_id` | User repository, token generator and hasher; `PasswordSetupStarted` | Internal Facade entry point; OPA system action | Retained as an internal setup capability. |
| `CompletePasswordSetupCommand` | Secret, new password | User/session repositories, password hasher and token hasher; `None` | Public possession-of-secret flow | Retained because this repository has no replacement account recovery workflow. Invalid, expired, consumed and invalidated credentials return the same generic failure. |

## Consolidated session-security operations

| Former CQRS operation | Replacement | Inputs / result | Authorization and disposition |
| --- | --- | --- | --- |
| `AuthenticateSessionQuery` / `AuthenticateSessionHandler` | `IdentityFacade.authenticate()` | Raw session token and transport CSRF facts at the trusted boundary; `AuthenticatedPrincipal` | No longer a business message. Signed JWT, active account, session expiry/revocation, security version, session refresh, and CSRF are checked in one ACTION transaction. |
| `RotateCsrfCommand` / `RotateCsrfHandler` | `IdentityFacade.recover_csrf()` | Cookie-backed session and validated request origin; new CSRF token | No general CSRF bypass. OPA requires the authenticated owner of the existing session; the session is locked and the digest is rotated atomically. |
| `SelectActiveProjectCommand` | Removed | None | Frontend-managed project selection replaces server-side session state. Hub independently authorizes each project request. |

## Persistence and migration

The current schema stores browser sessions and security versions in Identity-owned tables. Hub accesses authentication only through the public IdentityFacade contract.
New login tokens carry a UUID session ID in the signed `jti`. For already-issued signed tokens
with an opaque `jti`, the Facade resolves the session by token digest and user ID in a short
ACTION transaction, then performs normal session and credential revalidation in the request's
ACTION transaction. Existing valid sessions therefore remain usable until their normal expiry
or revocation.
