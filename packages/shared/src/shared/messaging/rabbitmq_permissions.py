"""Install the local RabbitMQ identities with queue-scoped permissions."""

import base64
import json
import os
import re
import time
from collections.abc import Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import Request, urlopen

MANAGEMENT_URL = "http://rabbitmq:15672/api"
VHOST = "/"


def _request(path: str, method: str, payload: Mapping[str, object] | None = None) -> None:
    admin_user = os.environ["RABBITMQ_DEFAULT_USER"]
    admin_password = os.environ["RABBITMQ_DEFAULT_PASS"]
    headers = {"Content-Type": "application/json"}
    body = json.dumps(payload).encode() if payload is not None else None
    request = Request(
        f"{MANAGEMENT_URL}{path}",
        data=body,
        headers=headers,
        method=method,
    )
    credentials = f"{admin_user}:{admin_password}".encode()
    request.add_header("Authorization", f"Basic {base64.b64encode(credentials).decode()}")
    with urlopen(request, timeout=5):
        pass


def _put(path: str, payload: Mapping[str, object]) -> None:
    try:
        _request(path, "PUT", payload)
    except (HTTPError, URLError) as error:
        raise RuntimeError(f"RabbitMQ permission setup failed for {path}") from error


def _alternation(*names: str) -> str:
    return "^(?:" + "|".join(re.escape(name) for name in names) + ")$"


def _install_user(
    username: str,
    password: str,
    *,
    configure: str,
    write: str,
    read: str,
) -> None:
    user_path = f"/users/{quote(username, safe='')}"
    _put(user_path, {"password": password, "tags": ""})
    permission_path = f"/permissions/{quote(VHOST, safe='')}/{quote(username, safe='')}"
    _put(permission_path, {"configure": configure, "write": write, "read": read})


def _identity(url_variable: str) -> tuple[str, str]:
    parts = urlsplit(os.environ[url_variable])
    username = unquote(parts.username or "")
    password = unquote(parts.password or "")
    vhost = unquote(parts.path.removeprefix("/")) or "/"
    if not username or not password or vhost != VHOST:
        raise ValueError(f"{url_variable} must provide credentials for the default RabbitMQ vhost")
    return username, password


def install_permissions() -> None:
    app_queue = os.environ.get("TASKIQ_QUEUE_NAME", "devops-hub:tasks")
    infra_queue = f"{app_queue}-infrastructure"
    result_queue = os.environ.get("TASKIQ_RESULT_QUEUE_NAME", "server-verification-results")
    command_resources = (
        "ownlayer.tasks",
        "ownlayer.tasks.dead-letter",
        app_queue,
        f"{app_queue}.delay",
        infra_queue,
        f"{infra_queue}.delay",
    )
    app_resources = (
        "ownlayer.tasks",
        "ownlayer.tasks.dead-letter",
        app_queue,
        f"{app_queue}.delay",
    )
    infrastructure_resources = (
        "ownlayer.tasks",
        "ownlayer.tasks.dead-letter",
        infra_queue,
        f"{infra_queue}.delay",
    )
    result_resources = (
        "ownlayer.results",
        "ownlayer.tasks.dead-letter",
        result_queue,
        f"{result_queue}.delay",
    )
    identity_variables = (
        "TASKIQ_COMMAND_AMQP_URL",
        "TASKIQ_WORKER_AMQP_URL",
        "TASKIQ_PROVISIONING_WORKER_AMQP_URL",
        "TASKIQ_RESULT_AMQP_URL",
        "TASKIQ_RESULT_CONSUMER_AMQP_URL",
    )
    identities = [_identity(variable) for variable in identity_variables]
    usernames = [username for username, _password in identities]
    if len(set(usernames)) != len(usernames) or os.environ["RABBITMQ_DEFAULT_USER"] in usernames:
        raise ValueError("RabbitMQ runtime identities must use distinct non-administrator users")
    _install_user(
        *identities[0],
        configure=_alternation(*command_resources),
        write=_alternation("ownlayer.tasks", "amq.default", app_queue, infra_queue),
        read=_alternation("ownlayer.tasks", app_queue, f"{app_queue}.delay", infra_queue),
    )
    _install_user(
        *identities[1],
        configure=_alternation(*app_resources),
        write=_alternation("ownlayer.tasks", "amq.default", app_queue),
        read=_alternation("ownlayer.tasks", app_queue, f"{app_queue}.delay"),
    )
    _install_user(
        *identities[2],
        configure=_alternation(*infrastructure_resources),
        write=_alternation("ownlayer.tasks", "amq.default", infra_queue),
        read=_alternation("ownlayer.tasks", infra_queue, f"{infra_queue}.delay"),
    )
    _install_user(
        *identities[3],
        configure=_alternation(*result_resources),
        write=_alternation("ownlayer.results", "amq.default", result_queue),
        read=_alternation("ownlayer.results", result_queue, f"{result_queue}.delay"),
    )
    _install_user(
        *identities[4],
        configure=_alternation(*result_resources),
        write=_alternation("amq.default", f"{result_queue}.delay"),
        read=_alternation(result_queue, f"{result_queue}.delay"),
    )


def main() -> None:
    deadline = time.monotonic() + 90
    while True:
        try:
            install_permissions()
            return
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)


if __name__ == "__main__":
    main()
