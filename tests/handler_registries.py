"""Immutable application handler registries used by direct facade tests."""

from backend_core.mediator import HandlerDiscovery
from hub import application as hub_application
from identity import application as identity_application

IDENTITY_HANDLERS = HandlerDiscovery.discover(identity_application)
HUB_HANDLERS = HandlerDiscovery.discover(hub_application)
