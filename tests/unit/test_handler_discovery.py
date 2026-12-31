"""Decorator-based handler discovery and startup validation."""

import importlib
import sys
from uuid import uuid4

import pytest

from backend_core.mediator import Command, HandlerDiscovery, RegistrationError, query_handler
from hub import application as hub_application
from identity import application as identity_application
from identity.application.authentication.login import LoginCommand, LoginHandler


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
from backend_core.mediator import command_handler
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
from backend_core.mediator import command_handler
@command_handler(SaveCommand)
class Invalid:
    pass
""",
            "must be an asynchronous method",
        ),
        (
            "class SaveResult(BaseModel): value: str\nclass SaveCommand(Command[SaveResult]): pass",
            """
from backend_core.mediator import command_handler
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
from backend_core.mediator import command_handler
@command_handler(SaveCommand)
class Invalid:
    async def execute(self, query: object) -> SaveResult: return SaveResult(value="bad")
""",
            "must accept SaveCommand",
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
        "from pydantic import BaseModel\nfrom backend_core.mediator import Command\n"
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


def test_query_decorator_rejects_command_types_without_storing_kind_metadata() -> None:
    class SaveCommand(Command[str]):
        pass

    with pytest.raises(RegistrationError, match="requires a query message type"):
        query_handler(SaveCommand)


def test_discovery_accepts_typed_non_pydantic_handler_result(tmp_path) -> None:
    package_name = f"handler_discovery_{uuid4().hex}"
    package = tmp_path / package_name
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "messages.py").write_text(
        "from backend_core.mediator import AuthorizationMetadata, Command\n"
        "class SaveCommand(Command[str]):\n"
        "    authorization = AuthorizationMetadata(action='save')\n"
    )
    (package / "handlers.py").write_text(
        "from .messages import SaveCommand\n"
        "from backend_core.mediator import command_handler\n"
        "@command_handler(SaveCommand)\n"
        "class SaveHandler:\n"
        "    async def execute(self, command: SaveCommand) -> str: return 'saved'\n"
    )
    sys.path.insert(0, str(tmp_path))
    try:
        application = importlib.import_module(package_name)
        registry = HandlerDiscovery.discover(application)
    finally:
        sys.path.remove(str(tmp_path))
        for module_name in tuple(sys.modules):
            if module_name == package_name or module_name.startswith(package_name + "."):
                del sys.modules[module_name]

    assert len(registry.handlers) == 1
