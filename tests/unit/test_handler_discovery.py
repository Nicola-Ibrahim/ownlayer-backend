"""Decorator-based handler discovery and startup validation."""

import importlib
import sys
from uuid import uuid4

import pytest

from hub import application as hub_application
from identity import application as identity_application
from identity.application.authentication.login import LoginCommand, LoginHandler
from shared.mediator import HandlerDiscovery, RegistrationError


def test_context_discovery_builds_independent_read_only_registries() -> None:
    identity = HandlerDiscovery.discover(identity_application)
    hub = HandlerDiscovery.discover(hub_application)

    assert identity.handlers[LoginCommand].handler_type is LoginHandler
    assert LoginCommand not in hub.handlers
    with pytest.raises(TypeError):
        identity.handlers[LoginCommand] = LoginHandler  # type: ignore[index]
    with pytest.raises(AttributeError):
        identity.handlers = {}  # type: ignore[misc]


@pytest.mark.parametrize(
    ("message_source", "handler_source", "error"),
    [
        (
            "class SaveResult(BaseModel): value: str\nclass SaveCommand(Command[SaveResult]): pass",
            "",
            "authorization action",
        ),
        (
            "class SaveResult(BaseModel): value: str\nclass SaveCommand(Command[SaveResult]): pass",
            """
from shared.mediator import command_handler
@command_handler(SaveCommand)
class First:
    async def execute(self, command: SaveCommand) -> SaveResult: return SaveResult(value="one")
@command_handler(SaveCommand)
class Second:
    async def execute(self, command: SaveCommand) -> SaveResult: return SaveResult(value="two")
""",
            "more than one",
        ),
        (
            "class SaveResult(BaseModel): value: str\nclass SaveCommand(Command[SaveResult]): pass",
            """
from shared.mediator import command_handler
@command_handler(SaveCommand)
class Invalid:
    pass
""",
            "must be an asynchronous method",
        ),
        (
            "class SaveResult(BaseModel): value: str\nclass SaveCommand(Command[SaveResult]): pass",
            """
from shared.mediator import command_handler
@command_handler(SaveCommand)
class Invalid:
    def execute(self, command: SaveCommand) -> SaveResult:
        return SaveResult(value="bad")
""",
            "must be an asynchronous method",
        ),
        (
            "class SaveResult(BaseModel): value: str\nclass SaveCommand(Command[SaveResult]): pass",
            """
from shared.mediator import query_handler
@query_handler(SaveCommand)
class Invalid:
    async def execute(self, command: SaveCommand) -> SaveResult:
        return SaveResult(value="bad")
""",
            "invalid message type",
        ),
        (
            "class SaveResult(BaseModel): value: str\nclass SaveCommand(Command[SaveResult]): pass",
            """
from shared.mediator import command_handler
@command_handler(SaveCommand)
class Invalid:
    async def execute(self, query: object) -> SaveResult: return SaveResult(value="bad")
""",
            "must accept SaveCommand",
        ),
        (
            "class SaveResult(BaseModel): value: str\nclass SaveCommand(Command[SaveResult]): pass",
            """
from shared.mediator import command_handler
@command_handler(SaveCommand)
class Invalid:
    async def execute(self, command: SaveCommand) -> str: return "plain value"
""",
            "must return a Pydantic model",
        ),
    ],
)
def test_discovery_rejects_missing_duplicate_and_invalid_handlers(
    tmp_path, message_source: str, handler_source: str, error: str
) -> None:
    package_name = f"handler_discovery_{uuid4().hex}"
    package = tmp_path / package_name
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "messages.py").write_text(
        "from pydantic import BaseModel\nfrom shared.mediator import Command\n"
        + message_source
        + "\n"
    )
    (package / "handlers.py").write_text(
        "from .messages import SaveCommand, SaveResult\n" + handler_source + "\n"
    )
    sys.path.insert(0, str(tmp_path))
    try:
        application = importlib.import_module(package_name)
        with pytest.raises(RegistrationError, match=error):
            HandlerDiscovery.discover(application)
    finally:
        sys.path.remove(str(tmp_path))
        for module_name in tuple(sys.modules):
            if module_name == package_name or module_name.startswith(package_name + "."):
                del sys.modules[module_name]
