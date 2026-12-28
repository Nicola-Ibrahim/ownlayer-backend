"""Discover and validate decorated CQRS handlers at composition time."""

import inspect
from importlib import import_module
from pkgutil import walk_packages
from types import ModuleType
from typing import Any, get_type_hints

from shared.mediator.decorators import HANDLER_METADATA, HandlerMetadata
from shared.mediator.errors import RegistrationError
from shared.mediator.messages import AuthorizationMetadata, Command, Query
from shared.mediator.registry import HandlerRegistration, HandlerRegistry


class HandlerDiscovery:
    """Build an immutable registry from one bounded context's application package."""

    @classmethod
    def discover(cls, application: ModuleType) -> HandlerRegistry:
        registrations: list[HandlerRegistration] = []
        messages: set[type[Command[Any]] | type[Query[Any]]] = set()

        for entry in walk_packages(application.__path__, application.__name__ + "."):
            module = import_module(entry.name)
            for value in vars(module).values():
                if not isinstance(value, type) or value.__module__ != entry.name:
                    continue
                if value not in (Command, Query) and issubclass(value, Command | Query):
                    messages.add(value)
                metadata = vars(value).get(HANDLER_METADATA)
                if metadata is None:
                    continue
                if not isinstance(metadata, HandlerMetadata):
                    raise RegistrationError(f"{value.__qualname__} has invalid handler metadata")
                cls._validate_declaration(value, metadata)
                registrations.append(
                    HandlerRegistration(
                        metadata.message_type,
                        value,
                        metadata.external_io,
                    )
                )

        registry = HandlerRegistry(registrations)
        for message in messages:
            authorization = getattr(message, "authorization", None)
            if not isinstance(authorization, AuthorizationMetadata):
                raise RegistrationError(
                    f"{message.__qualname__} must declare typed authorization metadata"
                )
            mode = authorization.mode
            if mode not in {"protected", "public", "internal"}:
                raise RegistrationError(
                    f"{message.__qualname__} must declare a valid authorization mode"
                )
            action = authorization.action
            if mode in {"protected", "internal"} and (
                not isinstance(action, str) or not action.strip()
            ):
                raise RegistrationError(
                    f"{message.__qualname__} must declare an authorization action"
                )
        registry.require_messages_registered(messages)
        return registry

    @staticmethod
    def _validate_declaration(handler: type[Any], metadata: HandlerMetadata) -> None:
        if (
            not isinstance(metadata.message_type, type)
            or not issubclass(metadata.message_type, Command | Query)
            or not (
                issubclass(metadata.message_type, Command)
                ^ issubclass(metadata.message_type, Query)
            )
            or metadata.message_type in (Command, Query)
        ):
            raise RegistrationError(f"{handler.__qualname__} declares an invalid message type")
        message_type = metadata.message_type

        execute = getattr(handler, "execute", None)
        if not callable(execute) or not inspect.iscoroutinefunction(execute):
            raise RegistrationError(
                f"{handler.__qualname__}.execute must be an asynchronous method"
            )
        parameters = tuple(inspect.signature(execute).parameters.values())
        if len(parameters) != 2 or parameters[0].name != "self":
            raise RegistrationError(
                f"{handler.__qualname__}.execute must accept self and one message"
            )
        try:
            hints = get_type_hints(execute)
        except (NameError, TypeError) as error:
            raise RegistrationError(
                f"{handler.__qualname__}.execute has unresolved type annotations"
            ) from error
        if hints.get(parameters[1].name) is not message_type:
            raise RegistrationError(
                f"{handler.__qualname__}.execute must accept {message_type.__qualname__}"
            )
        if "return" not in hints:
            raise RegistrationError(f"{handler.__qualname__}.execute must declare a result type")
