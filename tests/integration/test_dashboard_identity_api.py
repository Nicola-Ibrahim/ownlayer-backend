"""Dashboard-facing identity contracts against isolated PostgreSQL schemas."""

import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import add_test_organization_member
from dishka import Provider, Scope, provide
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_browser_identity_postgres import ORIGIN, PASSWORD, PEPPER, seed_user
from test_foundation_postgres import async_engine_for, client_for

from api.app import create_app
from api.composition import make_api_container
from api.settings.config import APISettings
from backend_settings import BackendSettings
from hub.application.resources.list_catalog import ListCatalogQuery
from identity.application.profile.update_profile import UpdateProfileCommand
from identity.infra.persistence.models.user import UserRow
from identity.infra.security.passwords import Argon2idPasswordHasher
from shared.authorization.enforcement import authorization_action_for
from shared.authorization.interfaces import AuthorizationDecisionPort, AuthorizationUnavailable
from shared.authorization.models import AuthorizationDecision
from shared.db.settings import DatabaseSettings
from shared.infra.persistence.hub.projects.models import ProjectMembershipRow, ProjectRow

pytestmark = pytest.mark.postgres


def config():
    return (
        BackendSettings(token_pepper=PEPPER),
        DatabaseSettings(database_url="postgresql+psycopg://localhost/devops_hub_test"),
        APISettings(cookie_secure=False, allowed_origins=(ORIGIN,)),
    )


def login(client, name, project_id, password=PASSWORD):
    response = client.post(
        "/api/v1/auth/login",
        headers={"Origin": ORIGIN},
        json={"username": name, "password": password},
    )
    assert response.status_code == 200
    assert "httponly" in response.headers["set-cookie"].lower()
    assert "no-store" in response.headers["cache-control"]
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


def test_session_controls_password_change_and_logout_all(postgres_engine):
    _, project_id, name = seed_user(postgres_engine)
    with (
        client_for(postgres_engine, config()) as current,
        client_for(postgres_engine, config()) as other,
    ):
        headers = login(current, name, project_id)
        login(other, name, project_id)
        sessions = current.get("/api/v1/me/sessions")
        assert sessions.status_code == 200
        assert "no-store" in sessions.headers["cache-control"]
        assert len(sessions.json()["items"]) == 2
        assert sum(item["current"] for item in sessions.json()["items"]) == 1
        target = next(
            item["session_id"] for item in sessions.json()["items"] if not item["current"]
        )
        first_page = current.get("/api/v1/me/sessions", params={"limit": 1})
        assert first_page.status_code == 200
        assert first_page.json()["next_cursor"]
        second_page = current.get(
            "/api/v1/me/sessions", params={"limit": 1, "cursor": first_page.json()["next_cursor"]}
        )
        assert second_page.status_code == 200
        assert second_page.json()["next_cursor"] is None
        page_ids = {
            first_page.json()["items"][0]["session_id"],
            second_page.json()["items"][0]["session_id"],
        }
        assert page_ids == {item["session_id"] for item in sessions.json()["items"]}
        filtered = current.get("/api/v1/me/sessions", params={"current": "false"})
        assert filtered.status_code == 200
        assert [item["session_id"] for item in filtered.json()["items"]] == [target]
        assert (
            current.delete(f"/api/v1/me/sessions/{target}", headers={"Origin": ORIGIN}).status_code
            == 401
        )
        assert (
            current.delete(
                f"/api/v1/me/sessions/{target}",
                headers={**headers, "Origin": "https://foreign.invalid"},
            ).status_code
            == 401
        )
        assert other.get("/api/v1/me/sessions").status_code == 200
        assert current.delete(f"/api/v1/me/sessions/{target}", headers=headers).status_code == 204
        assert other.get("/api/v1/me/sessions").status_code == 401
        login(other, name, project_id)
        response = current.post(
            "/api/v1/me/password",
            headers=headers,
            json={
                "current_password": PASSWORD,
                "new_password": "replacement-private-test-password",
            },
        )
        assert response.status_code == 204
        assert current.get("/api/v1/me/sessions").status_code == 401
        assert other.get("/api/v1/me/sessions").status_code == 401
        assert (
            current.post(
                "/api/v1/auth/login",
                headers={"Origin": ORIGIN},
                json={"username": name, "password": PASSWORD},
            ).status_code
            == 401
        )
        headers = login(current, name, project_id, "replacement-private-test-password")
        login(other, name, project_id, "replacement-private-test-password")
        assert current.post("/api/v1/auth/logout-all", headers=headers).status_code == 200
        assert other.get("/api/v1/me/sessions").status_code == 401
        assert current.get("/api/v1/me/sessions").status_code == 401


def test_membership_administration_enforces_role_project_and_admin_retention(postgres_engine):
    admin_id, project_a, admin_name = seed_user(postgres_engine)
    member_id, project_b, member_name = seed_user(postgres_engine, role="developer")
    with Session(postgres_engine) as session, session.begin():
        project = session.get(ProjectRow, project_a)
        assert project is not None
        add_test_organization_member(session, project.organization_id, member_id)
    with (
        client_for(postgres_engine, config()) as admin,
        client_for(postgres_engine, config()) as member,
    ):
        headers = login(admin, admin_name, project_a)
        route = f"/api/v1/projects/{project_a}/members"
        assert admin.get(f"/api/v1/projects/{project_b}/members").status_code == 403
        assert (
            admin.put(
                f"{route}/{member_id}", headers=headers, json={"role": "developer"}
            ).status_code
            == 204
        )
        member_headers = login(member, member_name, project_a)
        denied_read = member.get(route)
        assert denied_read.status_code == 403
        assert denied_read.json()["code"] == "forbidden"
        denied_write = member.put(
            f"{route}/{member_id}", headers=member_headers, json={"role": "admin"}
        )
        assert denied_write.status_code == 403
        assert denied_write.json()["code"] == "forbidden"
        assert member.get("/api/v1/me/sessions").status_code == 200
        assert admin.delete(f"{route}/{admin_id}", headers=headers).status_code == 409
        assert (
            admin.put(
                f"{route}/{admin_id}", headers=headers, json={"role": "developer"}
            ).status_code
            == 409
        )
        assert (
            admin.put(f"{route}/{member_id}", headers=headers, json={"role": "admin"}).status_code
            == 204
        )
        assert member.get(route).status_code == 200
        members = admin.get(route)
        assert "no-store" in members.headers["cache-control"]
        member_items = members.json()["items"]
        assert {item["user_id"] for item in member_items} == {str(admin_id), str(member_id)}
        assert admin.delete(f"{route}/{member_id}", headers=headers).status_code == 204
        assert member.get(route).status_code == 403
        assert len(admin.get(route).json()["items"]) == 1


def test_concurrent_admin_demotion_retains_one_active_project_admin(postgres_engine):
    first_admin_id, project_id, first_name = seed_user(postgres_engine)
    second_admin_id = uuid.uuid4()
    second_name = f"operator-{second_admin_id}"
    with Session(postgres_engine) as session, session.begin():
        project = session.get(ProjectRow, project_id)
        assert project is not None
        session.add(
            UserRow(
                id=second_admin_id,
                username=second_name,
                is_active=True,
                password_hash=Argon2idPasswordHasher().hash(PASSWORD),
                security_version=1,
            )
        )
        session.flush()
        add_test_organization_member(session, project.organization_id, second_admin_id, "admin")
        session.add(
            ProjectMembershipRow(
                user_id=second_admin_id,
                project_id=project_id,
                organization_id=project.organization_id,
                role="admin",
            )
        )

    with (
        client_for(postgres_engine, config()) as first,
        client_for(postgres_engine, config()) as second,
    ):
        first_headers = login(first, first_name, project_id)
        second_headers = login(second, second_name, project_id)
        route = f"/api/v1/projects/{project_id}/members"

        def demote(client, headers, user_id):
            response = client.put(
                f"{route}/{user_id}",
                headers=headers,
                json={"role": "developer"},
            )
            return response.status_code

        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(
                workers.map(
                    lambda args: demote(*args),
                    [
                        (first, first_headers, second_admin_id),
                        (second, second_headers, first_admin_id),
                    ],
                )
            )

    # The losing request can observe revocation (403) or lose its concurrent transaction (409).
    assert sorted(outcomes) in ([204, 403], [204, 409])
    with Session(postgres_engine) as session:
        active_admins = session.scalars(
            select(ProjectMembershipRow.user_id)
            .join(UserRow, UserRow.id == ProjectMembershipRow.user_id)
            .where(
                ProjectMembershipRow.project_id == project_id,
                ProjectMembershipRow.role == "admin",
                UserRow.is_active.is_(True),
            )
        )
        assert len(tuple(active_admins)) == 1


@pytest.mark.parametrize("unavailable, expected", [(False, 403), (True, 503)])
def test_shared_policy_denies_identity_and_platform_without_fallback(
    postgres_engine, unavailable, expected
):
    user_id, project_id, name = seed_user(postgres_engine)
    calls = []

    class Decisions:
        async def evaluate(self, request):
            calls.append(request)
            if unavailable:
                raise AuthorizationUnavailable()
            return AuthorizationDecision(False, "authorization-v1")

    class Bindings(Provider):
        @provide(scope=Scope.APP, override=True)
        def decisions(self) -> AuthorizationDecisionPort:
            return Decisions()

    engine = async_engine_for(postgres_engine)
    backend_settings, database_settings, api_settings = config()
    container = make_api_container(
        backend_settings,
        database_settings,
        api_settings=api_settings,
        engine=engine,
        overrides=(Bindings(),),
    )
    try:
        with TestClient(
            create_app(
                backend_settings,
                database_settings=database_settings,
                api_settings=api_settings,
                engine=engine,
                container=container,
            )
        ) as client:
            headers = login(client, name, project_id)
            assert calls == []
            profile = client.patch(
                "/api/v1/me/profile", headers=headers, json={"display_name": "Must not persist"}
            )
            catalog = client.get(f"/api/v1/projects/{project_id}/catalog")
            assert profile.status_code == catalog.status_code == expected
            assert [request.action for request in calls] == [
                authorization_action_for(UpdateProfileCommand),
                authorization_action_for(ListCatalogQuery),
            ]
            assert all(request.subject_id == user_id for request in calls)
    finally:
        asyncio.run(container.close())
        asyncio.run(engine.dispose())

    with Session(postgres_engine) as session:
        record = session.get(UserRow, user_id)
        assert record is not None and record.display_name is None
