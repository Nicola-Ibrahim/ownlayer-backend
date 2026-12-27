"""Discover and validate decorated CQRS handlers at composition time."""

import inspect
from importlib import import_module
from pkgutil import walk_packages
from types import ModuleType
from typing import Any, get_args, get_type_hints

from pydantic import BaseModel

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
                        metadata.kind,
                        external_io=metadata.external_io,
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

    @classmethod
    def _validate_declaration(cls, handler: type[Any], metadata: HandlerMetadata) -> None:
        message_type = metadata.message_type
        expected_base = Command if metadata.kind == "command" else Query
        if (
            not isinstance(message_type, type)
            or not issubclass(message_type, expected_base)
            or message_type in (Command, Query)
        ):
            raise RegistrationError(f"{handler.__qualname__} declares an invalid message type")

        execute = getattr(handler, "execute", None)
        if not callable(execute):
            raise RegistrationError(f"{handler.__qualname__} must declare execute")
        cls._validate_handler_message_parameter(handler, "execute", execute, message_type)
        response_type = get_type_hints(execute).get("return")
        response_types = get_args(response_type) or (response_type,)
        if not all(
            isinstance(response, type) and issubclass(response, BaseModel)
            for response in response_types
        ):
            raise RegistrationError(f"{handler.__qualname__}.execute must return a Pydantic model")

    @staticmethod
    def _validate_handler_message_parameter(
        handler: type[Any],
        method_name: str,
        method: Any,
        message_type: type[Any],
        *,
        parameter_count: int = 2,
    ) -> None:
        parameters = tuple(inspect.signature(method).parameters.values())
        if len(parameters) != parameter_count:
            raise RegistrationError(
                f"{handler.__qualname__}.{method_name} must accept self and one message"
            )
        try:
            message_parameter = get_type_hints(method).get(parameters[1].name)
        except (NameError, TypeError) as error:
            raise RegistrationError(
                f"{handler.__qualname__}.{method_name} has unresolved type annotations"
            ) from error
        if message_parameter is not message_type:
            raise RegistrationError(
                f"{handler.__qualname__}.{method_name} must accept {message_type.__qualname__}"
            )
