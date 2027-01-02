import re
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import FastapiProvider, setup_dishka
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from api.core.dependencies import Credentials
from api.core.errors import (
    APIError,
    handle_api_error,
    handle_application_error,
    handle_validation_error,
)
from api.core.middlewares.request_boundary import request_boundary
from api.core.pagination import (
    decode_cursor,
    encode_cursor,
    parse_cursor_offset,
    parse_cursor_timestamp,
)
from api.core.schemas import Contract
from api.settings.config import BrowserCookiePolicy
from backend_core.authorization.contracts import RequestCredentials
from identity.application.interfaces.session_tokens import SessionTokenVerifier
from identity.application.shared.errors import IdentityServiceUnavailable
from shared.db.errors import DatabaseFailure, DatabaseUnavailable, DatabaseUniqueViolation


@pytest.mark.parametrize("value", ["", "-", "e30", "A" * 513])
def test_invalid_cursor_returns_sanitized_error(value):
    with pytest.raises(APIError, match="Pagination cursor is invalid") as error:
        decode_cursor(value, str)
    assert error.value.status == 400
    assert error.value.code == "invalid_cursor"


def test_negative_page_offset_cursor_is_rejected():
    with pytest.raises(APIError) as error:
        decode_cursor(encode_cursor("-1"), parse_cursor_offset)
    assert error.value.code == "invalid_cursor"


def test_cursor_round_trips_typed_values():
    identifier = uuid4()
    timestamp = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    cursor = encode_cursor(timestamp.isoformat(), str(identifier))

    assert re.fullmatch(r"[A-Za-z0-9_-]+", cursor)
    assert decode_cursor(cursor, parse_cursor_timestamp, UUID) == (
        timestamp,
        identifier,
    )
    with pytest.raises(APIError, match="Pagination cursor is invalid"):
        decode_cursor(encode_cursor("2026-12-03T10:00:00"), parse_cursor_timestamp)


def test_validation_details_hide_inputs_and_unknown_property_names():
    class Payload(Contract):
        project_id: int

    app = FastAPI()

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError):
        request.state.request_id = str(uuid4())
        return await handle_validation_error(request, error)

    @app.post("/")
    def create(body: Payload):
        return body

    response = TestClient(app).post("/", json={"project_id": "private-value", "private-key": 1})

    assert response.status_code == 422
    assert response.json()["details"] == [
        {"location": ["body", "project_id"], "code": "int_parsing"},
        {"location": ["body"], "code": "extra_forbidden"},
    ]
    assert "private" not in response.text


@pytest.mark.parametrize(
    ("failure", "status", "code"),
    [
        (DatabaseUnavailable(), 503, "database_unavailable"),
        (IdentityServiceUnavailable(), 503, "database_unavailable"),
        (
            DatabaseUniqueViolation(details={"constraint": "uq_private"}),
            409,
            "database_unique_violation",
        ),
        (DatabaseFailure(details={"sqlstate": "XX000"}), 500, "internal_error"),
    ],
)
def test_database_failures_have_safe_http_translations(failure, status, code):
    app = FastAPI()
    app.middleware("http")(request_boundary)
    app.add_exception_handler(DatabaseFailure, handle_application_error)
    app.add_exception_handler(IdentityServiceUnavailable, handle_application_error)

    @app.get("/")
    async def fail():
        raise failure

    response = TestClient(app, raise_server_exceptions=False).get("/")

    assert response.status_code == status
    assert response.json()["code"] == code
    assert "uq_private" not in response.text


def test_authenticated_request_identity_does_not_depend_on_legacy_project_header():
    class CredentialsProvider(Provider):
        @provide(scope=Scope.REQUEST)
        def credentials(self) -> RequestCredentials:
            return RequestCredentials()

        @provide(scope=Scope.APP)
        def browser_policy(self) -> BrowserCookiePolicy:
            return BrowserCookiePolicy(False)

        @provide(scope=Scope.APP)
        def token_verifier(self) -> SessionTokenVerifier:
            class Verifier:
                def principal(self, token):
                    return None if token == "unsigned" else (uuid4(), uuid4())

            return Verifier()

    app = FastAPI()
    app.middleware("http")(request_boundary)
    app.add_exception_handler(APIError, handle_api_error)

    @app.get("/projects/{project_id}/items")
    def list_items(project_id: UUID, credentials: Credentials):
        return {"project_id": str(project_id), "credentials": credentials}

    @app.get("/items/{item_id}")
    def get_item(item_id: int, credentials: Credentials):
        return {"item_id": item_id, "credentials": credentials}

    container = make_async_container(CredentialsProvider(), FastapiProvider())
    setup_dishka(container, app)
    with TestClient(app) as client:
        requested = uuid4()
        path = f"/projects/{requested}/items"
        token = {"Cookie": "devops_session=session"}
        response = client.get(path, headers=token)
        assert response.status_code == 200
        assert response.json()["project_id"] == str(requested)
        assert response.json()["credentials"]["session_token"] == "session"
        assert client.get("/items/101", headers=token).json() == {
            "item_id": 101,
            "credentials": {
                "session_token": "session",
                "csrf_token": None,
                "csrf_required": False,
                "lock_session": False,
            },
        }
        legacy_header = client.get(path, headers={"X-Project-ID": str(uuid4())})
        assert legacy_header.status_code == 200
        assert legacy_header.json()["project_id"] == str(requested)
        invalid_token = client.get(path, headers={"Cookie": "devops_session=unsigned"})
        assert invalid_token.status_code == 401
