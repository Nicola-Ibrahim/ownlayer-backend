"""PostgreSQL coverage for the Identity browser boundary."""

import hashlib
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from conftest import add_test_organization
from sqlalchemy.orm import Session
from test_foundation_postgres import client_for

from api.settings.config import APISettings
from backend_settings import BackendSettings
from identity.infra.persistence.models.session import LoginThrottleRow, SessionRow
from identity.infra.persistence.models.user import UserRow
from identity.infra.security.passwords import Argon2idPasswordHasher
from shared.db.settings import DatabaseSettings
from shared.infra.persistence.hub.projects.models import ProjectMembershipRow, ProjectRow

pytestmark = pytest.mark.postgres

PEPPER = "browser-test-pepper-" * 3
ORIGIN = "http://localhost:3000"
PASSWORD = "local-safe-test-password"


def seed_user(engine, role="admin"):
    user_id, project_id = uuid.uuid4(), uuid.uuid4()
    organization_id = uuid.uuid4()
    name = f"operator-{user_id}"
    with Session(engine) as session, session.begin():
        session.add(
            UserRow(
                id=user_id,
                username=name,
                is_active=True,
                password_hash=Argon2idPasswordHasher().hash(PASSWORD),
                security_version=1,
            )
        )
        add_test_organization(session, user_id, organization_id)
        session.add(
            ProjectRow(
                id=project_id,
                organization_id=organization_id,
                name=f"project-{project_id}",
            )
        )
        session.flush()
        session.add(
            ProjectMembershipRow(
                user_id=user_id,
                project_id=project_id,
                organization_id=organization_id,
                role=role,
            )
        )
    return user_id, project_id, name


def _config():
    return (
        BackendSettings(token_pepper=PEPPER),
        DatabaseSettings(database_url="postgresql+psycopg://localhost/devops_hub_test"),
        APISettings(allowed_origins=(ORIGIN,), cookie_secure=False),
    )


def test_login_session_profile_csrf_recovery_and_revocation(postgres_engine):
    user_id, _project_id, username = seed_user(postgres_engine)
    backend, database, api = _config()
    with client_for(postgres_engine, (backend, database, api)) as client:
        login = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": username, "password": PASSWORD},
        )
        assert login.status_code == 200
        assert "project_id" not in login.json()["principal"]
        assert "memberships" not in login.json()["principal"]
        csrf = login.json()["csrf_token"]

        me = client.get("/api/v1/me/browser")
        assert me.status_code == 200
        assert me.json()["principal"]["user_id"] == str(user_id)
        assert "memberships" not in me.json()["principal"]

        denied = client.patch(
            "/api/v1/me/profile",
            headers={"Origin": ORIGIN},
            json={"display_name": "Alice"},
        )
        assert denied.status_code == 401

        recovery = client.post("/api/v1/me/browser/csrf", headers={"Origin": ORIGIN})
        assert recovery.status_code == 200, recovery.text
        csrf = recovery.json()["csrf_token"]
        changed = client.patch(
            "/api/v1/me/profile",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            json={"display_name": "Alice"},
        )
        assert changed.status_code == 200
        assert changed.json()["display_name"] == "Alice"

        logout = client.post(
            "/api/v1/auth/logout", headers={"Origin": ORIGIN, "X-CSRF-Token": csrf}
        )
        assert logout.status_code == 204
        assert client.get("/api/v1/me/browser").status_code == 401


def test_concurrent_password_changes_use_security_version_fence(postgres_engine):
    _user_id, _project_id, username = seed_user(postgres_engine)
    runtime = _config()
    with (
        client_for(postgres_engine, runtime) as first,
        client_for(postgres_engine, runtime) as second,
    ):
        first_login = first.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": username, "password": PASSWORD},
        )
        second_login = second.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": username, "password": PASSWORD},
        )
        assert first_login.status_code == second_login.status_code == 200
        first_headers = {"Origin": ORIGIN, "X-CSRF-Token": first_login.json()["csrf_token"]}
        second_headers = {"Origin": ORIGIN, "X-CSRF-Token": second_login.json()["csrf_token"]}

        def change(client, headers, new_password):
            return client.post(
                "/api/v1/me/password",
                headers=headers,
                json={"current_password": PASSWORD, "new_password": new_password},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(
                workers.map(
                    lambda pair: change(*pair),
                    [
                        (first, first_headers, "new-password-one-value"),
                        (second, second_headers, "new-password-two-value"),
                    ],
                )
            )
        assert sorted(outcomes) == [204, 401]

    with client_for(postgres_engine, runtime) as verification:
        passwords = ("new-password-one-value", "new-password-two-value")
        responses = [
            verification.post(
                "/api/v1/auth/login",
                headers={"Origin": ORIGIN},
                json={"username": username, "password": candidate},
            )
            for candidate in passwords
        ]
        assert [response.status_code for response in responses].count(200) == 1


def test_rejected_logins_persist_throttle_and_block_correct_password(postgres_engine):
    _user_id, _project_id, username = seed_user(postgres_engine)
    backend, database, api = _config()
    with client_for(postgres_engine, (backend, database, api)) as client:
        for _ in range(6):
            rejected = client.post(
                "/api/v1/auth/login",
                headers={"Origin": ORIGIN},
                json={"username": username, "password": "incorrect-password"},
            )
            assert rejected.status_code == 401

        correct_password = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": username, "password": PASSWORD},
        )
        assert correct_password.status_code == 401

    with Session(postgres_engine) as session:
        throttles = session.query(LoginThrottleRow).all()
        assert len(throttles) == 1
        assert throttles[0].failed_attempts == 6
        assert throttles[0].locked_until is not None
        assert session.query(SessionRow).count() == 0


def test_session_expiry_and_account_deactivation_reject_existing_session(postgres_engine):
    user_id, _project_id, username = seed_user(postgres_engine)
    backend, database, api = _config()
    with client_for(postgres_engine, (backend, database, api)) as client:
        login = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": username, "password": PASSWORD},
        )
        assert login.status_code == 200

        with Session(postgres_engine) as session, session.begin():
            stored = session.get(SessionRow, uuid.UUID(login.json()["principal"]["session_id"]))
            assert stored is not None
            stored.idle_expires_at = datetime.now(UTC) + timedelta(seconds=1)

        time.sleep(1.05)

        assert client.get("/api/v1/me/browser").status_code == 401

        renewed_login = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": username, "password": PASSWORD},
        )
        assert renewed_login.status_code == 200
        with Session(postgres_engine) as session, session.begin():
            user = session.get(UserRow, user_id)
            assert user is not None
            user.is_active = False

        assert client.get("/api/v1/me/browser").status_code == 401


def test_login_rehashes_legacy_password_without_revoking_credentials(postgres_engine):
    user_id, _project_id, username = seed_user(postgres_engine)
    salt = bytes(range(16))
    encoded = hashlib.scrypt(PASSWORD.encode(), salt=salt, n=1 << 14, r=8, p=1, dklen=32)
    with Session(postgres_engine) as session, session.begin():
        user = session.get(UserRow, user_id)
        assert user is not None
        user.password_hash = f"scrypt${1 << 14}$8$1${salt.hex()}${encoded.hex()}"
        security_version = user.security_version

    backend, database, api = _config()
    with client_for(postgres_engine, (backend, database, api)) as client:
        response = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": username, "password": PASSWORD},
        )
        assert response.status_code == 200

    with Session(postgres_engine) as session:
        user = session.get(UserRow, user_id)
        assert user is not None and user.password_hash is not None
        assert user.password_hash.startswith("$argon2id$")
        assert user.security_version == security_version
