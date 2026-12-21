import asyncio
from uuid import uuid4

import httpx
import pytest

from shared.authorization.interfaces import AuthorizationUnavailable
from shared.authorization.models import AuthorizationRequest
from shared.infra.authorization.opa_client import OpaAuthorizationClient


@pytest.mark.parametrize("target_exists", [None, False, True])
def test_opa_client_uses_policy_existence_fact_name(target_exists):
    payload = None

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal payload
        payload = await request.aread()
        return httpx.Response(
            200,
            json={"result": {"allow": False, "policy_revision": "test-v1"}},
        )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            client = OpaAuthorizationClient("http://opa:8181", http)
            await client.evaluate(
                AuthorizationRequest(
                    subject_id=uuid4(),
                    action="resources.get",
                    resource_kind="resources",
                    target_exists=target_exists,
                )
            )

    asyncio.run(run())

    assert payload is not None
    resource = httpx.Response(200, content=payload).json()["input"]["resource"]
    if target_exists is None:
        assert "exists" not in resource
    else:
        assert resource["exists"] is target_exists
    assert "target_exists" not in resource


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={}),
        httpx.Response(200, json={"result": {"allow": "true", "policy_revision": "v1"}}),
        httpx.Response(200, json={"result": {"allow": True}}),
        httpx.Response(503),
    ],
)
def test_opa_invalid_or_unavailable_decision_fails_closed(response):
    async def respond(request: httpx.Request) -> httpx.Response:
        return response

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            client = OpaAuthorizationClient("http://opa:8181", http)
            with pytest.raises(AuthorizationUnavailable):
                await client.evaluate(
                    AuthorizationRequest(
                        subject_id=uuid4(),
                        action="projects.get",
                        resource_kind="project",
                    )
                )

    asyncio.run(run())
