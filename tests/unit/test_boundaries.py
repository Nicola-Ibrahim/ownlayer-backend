"""Import contracts protect context/layer boundaries, including relative imports."""

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from api.app import create_app
from api.settings.config import APISettings
from backend_settings import BackendSettings
from shared.db.settings import DatabaseSettings

BACKEND = Path(__file__).parents[2]
SRC = BACKEND / "src"
ROOTS = {"api", "identity", "hub", "ownlayer_contracts", "shared", "worker"}
CONTEXTS = {"identity", "hub"}
RETIRED_ROOTS = {
    "containers",
    "entrypoints",
    "composition",
    "bootstrap",
    "provisioning",
    "platform_runtime",
    "platform_infrastructure",
    "developer_platform",
    "devops_hub",
    "infra",
}
IO_LIBRARIES = {
    "fastapi",
    "starlette",
    "pydantic",
    "pydantic_settings",
    "dishka",
    "sqlalchemy",
    "psycopg",
    "docker",
    "os",
    "pathlib",
    "subprocess",
    "socket",
    "hmac",
    "secrets",
}
# `hashlib` is omitted: SHA-256 configuration and idempotency digests are pure
# deterministic calculations, not infrastructure access.

# Cross-context dependencies of Platform persistence.
PROJECT_MEMBERSHIP_IMPORTS = {
    "hub.infra.persistence.projects.memberships": {
        "identity.infra.persistence.models.user",
        "identity.infra.persistence.models.user.UserRow",
    },
}

# These Hub handlers consume only Identity's stable, minimal principal contract.
HUB_IDENTITY_PRINCIPAL_IMPORTS = {
    "hub.application.source_control.connections.authorization",
    "hub.application.source_control.connections.disconnect_github",
    "hub.application.source_control.repositories.list_repositories",
    "hub.application.projects.list_projects",
    "hub.application.projects.manage_project_membership",
    "hub.application.resources.request_resource_provisioning",
    "hub.application.environments.request_preview",
}

# These Taskiq modules are worker-process composition points. They connect the
# shared transport to subdomain-owned task definitions, so they may import the
# task modules without granting shared infrastructure general domain knowledge.
TASKIQ_HOST_COMPOSITION_MODULES = {
    "worker.runtime",
    "worker.scheduler",
}

# These exact shared modules compose providers across bounded contexts. They may
# depend on context infrastructure, but may never import the API composition.
PROCESS_COMPOSITION_MODULES = {
    "api.composition",
    "worker.composition",
}


def imports(source, module, is_package=False):
    package = module if is_package else module.rpartition(".")[0]
    tree = ast.parse(source)
    dynamic_import_names = {"__import__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in {"importlib", "builtins"}:
            for alias in node.names:
                if alias.name in {"import_module", "__import__"}:
                    dynamic_import_names.add(alias.asname or alias.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = importlib.util.resolve_name("." * node.level + base, package)
            yield base
            # Include imported submodules/re-exports, not just the parent package.
            yield from (base + "." + alias.name for alias in node.names if alias.name != "*")
        elif isinstance(node, ast.Call):
            function = node.func
            dynamic_import = (
                isinstance(function, ast.Name) and function.id in dynamic_import_names
            ) or (
                isinstance(function, ast.Attribute)
                and function.attr in {"import_module", "__import__"}
            )
            if dynamic_import and node.args and isinstance(node.args[0], ast.Constant):
                if isinstance(node.args[0].value, str):
                    yield node.args[0].value


def context_name(module):
    if module == "identity" or module.startswith("identity."):
        return "identity"
    if module == "hub" or module.startswith("hub."):
        return "hub"
    return None


def violation(module, target):
    if target in {
        "shared.database_credentials",
        "shared.database_credentials.DatabaseCredentials",
    }:
        return False
    if target in PROJECT_MEMBERSHIP_IMPORTS.get(module, ()):
        return False
    if module in HUB_IDENTITY_PRINCIPAL_IMPORTS and target in {
        "identity.contracts",
        "identity.contracts.AuthenticatedPrincipal",
    }:
        return False
    if module == "identity.application.users.deactivate_user" and target in {
        "hub.contracts",
        "hub.contracts.HubAccountDeactivation",
    }:
        return False
    if (module == "hub.module" or module.startswith("hub.infra.")) and (
        target == "identity.contracts" or target.startswith("identity.contracts.")
    ):
        return False
    if module == "identity.contracts" and target.split(".")[:2] in (
        ["shared", "mediator"],
        ["shared", "result"],
    ):
        return False
    if module == "hub.application.interfaces.authorization" and target.startswith(
        "shared.authorization."
    ):
        return False
    if module == "api.composition" and context_name(target) is not None:
        return False
    if module in PROCESS_COMPOSITION_MODULES and context_name(target) is not None:
        return False
    root = module.split(".")[0]
    other = target.split(".")[0]
    target_parts = target.split(".")
    module_parts = module.split(".")
    module_context = context_name(module)
    target_context = context_name(target)
    if root == "worker":
        if module.startswith(("worker.jobs.", "worker.tasks.")) and (
            other in {"sqlalchemy", "psycopg", "asyncpg"}
            or target.startswith(
                (
                    "worker.persistence.",
                    "hub.infra.persistence.",
                    "identity.infra.persistence.",
                )
            )
        ):
            return True
        if other == "identity":
            return not (
                module == "worker.composition"
                and target.startswith("identity.infra.persistence.models.")
                and target.rsplit(".", 1)[-1] in {"user", "session"}
            )
        if other == "hub":
            if target.startswith("ownlayer_contracts"):
                return False  # Worker consumes transport-independent execution contracts.
            if target.startswith("hub.domain."):
                return False
            if target.startswith("hub.infra.persistence.") and (
                module.startswith("worker.persistence.") or module == "worker.composition"
            ):
                return False
            return True
        if other in {"api", "backend"}:
            return True
    if module == "worker.runtime" and (
        target == "backend" or target.startswith(("backend.", "api.composition"))
    ):
        return True
    if module in TASKIQ_HOST_COMPOSITION_MODULES and target_context is not None:
        return False
    if other in RETIRED_ROOTS:
        return True
    if target == "shared.authorization" or target.startswith("shared.authorization."):
        return module_context is not None and module_parts[1:2] in (["application"], ["domain"])
    if module_context:
        layer_parts = module_parts[1:2]
        if module_context == "hub" and target.startswith("identity.contracts"):
            return False  # Identity's published authentication and account contract.
        if module_context == "worker" and target.startswith("ownlayer_contracts"):
            return False  # Worker consumes transport-independent execution contracts.
        if target in {
            "shared.unit_of_work",
            "shared.unit_of_work.UnitOfWork",
        }:
            return False
        if target == "shared.mediator" or target.startswith("shared.mediator."):
            return False  # Pure cross-context message/handler contract.
        if target == "shared.result" or target.startswith("shared.result."):
            return layer_parts == ["domain"]
        if (target_context is not None and target_context != module_context) or other in {
            "api",
            "backend",
            "containers",
            "entrypoints",
            "worker",
        }:
            return True
        if layer_parts in (["domain"], ["application"]) or module == "identity.contracts":
            if other == "shared" or "infra" in target_parts[1:]:
                return True
            if other in {"secrets", "hmac"} and module in {
                "hub.application.source_control.connections.authorization_attempts",
                "hub.application.source_control.connections.complete_github_connection",
                "hub.application.source_control.connections.start_github_connection",
            }:
                return False  # OAuth state and PKCE require secure randomness and comparison.
            if other == "pydantic" and layer_parts == ["application"]:
                return False
            if other in IO_LIBRARIES:
                return True
        if layer_parts == ["infra"]:
            if (target_context is not None and target_context != module_context) or other in {
                "api",
                "backend",
                "containers",
                "entrypoints",
                "worker",
            }:
                return True
            if other == "shared":
                return len(target_parts) > 1 and target_parts[1] not in {
                    "infra",
                    "db",
                    "outbox",
                    "taskiq",
                }
            return False
        return False
    if root == "shared":
        if module.startswith("ownlayer_contracts") and target.startswith("hub.domain."):
            return True
        return target_context is not None or other in {
            "api",
            "backend",
            "containers",
            "entrypoints",
        }
    if root == "api":
        if module == "api.composition":
            return other == "worker"
        if target == "shared.mediator" or target.startswith("shared.mediator."):
            return False
        if target == "shared.result" or target.startswith("shared.result."):
            return False
        api_adapters = {
            "api.app",
            "api.command_relay",
            "api.composition",
            "api.core.providers",
            "api.health.metrics_adapter",
            "api.health.readiness",
            "api.internal_asgi",
            "api.internal_server_verification",
            "api.result_consumer",
        }
        if module in api_adapters:
            is_context_infrastructure = target_context is not None and "infra" in target_parts
            if is_context_infrastructure or target.startswith("shared.infra."):
                return False
            if module == "api.app" and target in {
                "shared.db.settings",
                "shared.db.settings.DatabaseSettings",
            }:
                return False
            if module == "api.internal_asgi" and other in {
                "alembic",
                "dishka",
                "sqlalchemy",
                "taskiq",
                "taskiq_aio_pika",
            }:
                return False
            if module in {
                "api.internal_asgi",
                "api.internal_server_verification",
                "api.result_consumer",
            } and target in {
                "shared.db.settings",
                "shared.db.settings.DatabaseSettings",
            }:
                return False
            if module == "api.result_consumer" and (
                target == "shared.db.errors"
                or target.startswith("shared.db.errors.")
                or target == "shared.messaging.rabbitmq"
                or target.startswith("shared.messaging.rabbitmq.")
                or target == "sqlalchemy.ext.asyncio"
                or target.startswith("sqlalchemy.ext.asyncio.")
            ):
                return False
            if module == "api.command_relay" and (
                target == "shared.db.settings"
                or target.startswith("shared.db.settings.")
                or target == "shared.db.engine"
                or target.startswith("shared.db.engine.")
                or target == "shared.messaging.rabbitmq"
                or target.startswith("shared.messaging.rabbitmq.")
                or target == "shared.outbox"
                or target.startswith("shared.outbox.")
                or target == "sqlalchemy.ext.asyncio"
                or target.startswith("sqlalchemy.ext.asyncio.")
                or target == "taskiq"
                or target.startswith("taskiq.")
            ):
                return False
            if module == "api.core.providers" and target in {
                "sqlalchemy.ext.asyncio",
                "sqlalchemy.ext.asyncio.AsyncSession",
                "sqlalchemy.ext.asyncio.async_sessionmaker",
            }:
                return False
            if module == "api.app" and target in {
                "sqlalchemy.ext.asyncio",
                "sqlalchemy.ext.asyncio.AsyncEngine",
            }:
                return False
            if module == "api.app" and other == "backend":
                return False
            if module in {"api.health.metrics_adapter", "api.health.readiness"} and other in {
                "alembic",
                "dishka",
                "sqlalchemy",
            }:
                return False
        if module == "api.core.errors" and target in {
            "shared.db.errors",
            "shared.db.errors.DatabaseFailure",
            "shared.db.errors.DatabaseUnavailable",
            "shared.db.errors.DatabaseConcurrencyConflict",
            "shared.db.errors.DatabaseUniqueViolation",
            "shared.db.errors.DatabaseForeignKeyViolation",
            "shared.db.errors.DatabaseCheckViolation",
            "shared.db.errors.DatabaseIntegrityViolation",
        }:
            return False
        return (
            other
            in {
                "shared",
                "backend",
                "containers",
                "entrypoints",
                "sqlalchemy",
                "psycopg",
                "docker",
            }
            or "infra" in target_parts[1:]
        )
    if root == "backend":
        http_bindings = (
            "api.core.providers",
            "api.health.metrics",
            "api.health.metrics_adapter",
            "api.health.readiness",
            "api.settings.config",
        )
        return other in {"containers", "entrypoints"} or (
            other == "api"
            and (
                module != "backend"
                or not any(
                    target == path or target.startswith(path + ".") or path.startswith(target + ".")
                    for path in http_bindings
                )
            )
        )
    return False


def test_source_import_contracts():
    actual_roots = {
        path.name for path in SRC.iterdir() if path.is_dir() and not path.name.startswith("__")
    }
    assert actual_roots == ROOTS
    assert (SRC / "api" / "composition.py").is_file()
    assert (SRC / "worker" / "composition.py").is_file()
    assert (SRC / "hub").is_dir()
    assert not (SRC / "developers_hub").exists()
    assert not (SRC / "devops_hub").exists()
    assert not any((SRC / root).exists() for root in RETIRED_ROOTS)
    assert not (SRC / "platform.py").exists(), (
        "src/platform.py would shadow Python's platform module"
    )
    import platform

    assert SRC not in Path(platform.__file__).resolve().parents
    for context in CONTEXTS:
        context_path = SRC.joinpath(*context.split("."))
        assert not (context_path / "infra" / "composition").exists()
        assert (context_path / "module.py").is_file()
        assert (context_path / "infra" / "facade.py").is_file()

    sources = {
        "backend_settings": ((SRC / "backend_settings.py").read_text(), False),
    }
    for root in ROOTS:
        for path in (SRC / root).rglob("*.py"):
            parts = path.relative_to(SRC).with_suffix("").parts
            package = parts[-1] == "__init__"
            module = ".".join(parts[:-1] if package else parts)
            sources[module] = (path.read_text(), package)
    assert boundary_failures(sources) == []


def test_worker_uses_only_domain_and_persistence_schema_from_hub():
    sources = {}
    for root in ROOTS:
        for path in (SRC / root).rglob("*.py"):
            parts = path.relative_to(SRC).with_suffix("").parts
            package = parts[-1] == "__init__"
            module = ".".join(parts[:-1] if package else parts)
            sources[module] = (path.read_text(), package)
    graph = {
        module: set(imports(source, module, package))
        for module, (source, package) in sources.items()
    }

    def source_module(target: str) -> str | None:
        candidate = target
        while candidate:
            if candidate in sources:
                return candidate
            candidate = candidate.rpartition(".")[0]
        return None

    worker_modules = tuple(
        module for module in sources if module == "worker" or module.startswith("worker.")
    )
    for module in worker_modules:
        for target in graph[module]:
            if target.startswith("hub.infra.persistence."):
                assert module.startswith("worker.persistence.") or module == "worker.composition", (
                    f"{module} imports Hub ORM outside Worker persistence/composition: {target}"
                )
            if target.startswith("identity."):
                assert module == "worker.composition" and target in {
                    "identity.infra.persistence.models",
                    "identity.infra.persistence.models.user",
                    "identity.infra.persistence.models.session",
                }, f"{module} imports Identity outside schema registration: {target}"
    for origin in worker_modules:
        visited: set[str] = set()
        pending = list(graph[origin])
        while pending:
            target = pending.pop()
            if target in visited:
                continue
            visited.add(target)
            assert not target.startswith(("hub.application.", "hub.module", "hub.infra.facade")), (
                f"{origin} transitively imports Hub application code: {target}"
            )
            if target.startswith("identity."):
                assert target in {
                    "identity.infra.persistence.models",
                    "identity.infra.persistence.models.user",
                    "identity.infra.persistence.models.session",
                } or target.startswith(
                    (
                        "identity.infra.persistence.models.user.",
                        "identity.infra.persistence.models.session.",
                    )
                ), f"{origin} transitively imports non-schema Identity code: {target}"
            module = source_module(target)
            if module is not None:
                pending.extend(graph[module])


def test_worker_boundary_detects_dynamic_hub_application_imports():
    sources = {
        "worker.jobs.probe": (
            'from importlib import import_module as load\nload("hub.application.facade")',
            False,
        )
    }

    assert boundary_failures(sources) == ["worker.jobs.probe -> hub.application.facade"]


def test_worker_job_boundary_denies_orm_and_persistence_imports():
    sources = {
        "worker.jobs.probe": (
            "from sqlalchemy import select\n"
            "from worker.persistence.image_builds import SQLAlchemyImageBuildExecutionRepository",
            False,
        )
    }

    assert set(boundary_failures(sources)) == {
        "worker.jobs.probe -> sqlalchemy",
        "worker.jobs.probe -> sqlalchemy.select",
        "worker.jobs.probe -> worker.persistence.image_builds",
        (
            "worker.jobs.probe -> "
            "worker.persistence.image_builds.SQLAlchemyImageBuildExecutionRepository"
        ),
    }


def test_worker_task_loader_has_no_forbidden_runtime_dependencies():
    script = """
import importlib.abc,os,sys
sys.path.insert(0,sys.argv[1])
os.environ.update({
    'TASKIQ_AMQP_URL': 'amqp://test:test@rabbitmq:5672/',
})
forbidden=('hub.application','hub.integrations','hub.module','identity.application','identity.infra.repositories')
class DenyForbidden(importlib.abc.MetaPathFinder):
    def find_spec(self,fullname,path=None,target=None):
        if fullname.startswith('hub.infra.') and not (
            fullname == 'hub.infra.persistence' or fullname.startswith('hub.infra.persistence.')
        ):
            raise AssertionError('Forbidden worker runtime dependency: '+fullname)
        if fullname.startswith('identity.infra.') and not (
            fullname in (
                'identity.infra.persistence',
                'identity.infra.persistence.models',
            )
            or fullname.startswith('identity.infra.persistence.models.')
        ):
            raise AssertionError('Forbidden worker runtime dependency: '+fullname)
        if any(fullname==name or fullname.startswith(name+'.') for name in forbidden):
            raise AssertionError('Forbidden worker runtime dependency: '+fullname)
sys.meta_path.insert(0,DenyForbidden())
from worker.tasks import load_task_modules
modules=load_task_modules()
assert len(modules)==8
import worker.composition,worker.dependencies
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, str(SRC)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_api_routes_are_capability_oriented():
    api = SRC / "api"
    required = (
        "health/schemas.py",
        "identity/schemas.py",
        "hub/delivery/router.py",
        "hub/delivery/builds/routes.py",
        "hub/delivery/builds/schemas.py",
        "hub/delivery/deployments/routes.py",
        "hub/delivery/deployments/schemas.py",
        "hub/delivery/workflows/routes.py",
        "hub/delivery/workflows/schemas.py",
        "hub/source_control/router.py",
        "hub/source_control/connections/routes.py",
        "hub/source_control/repositories/routes.py",
        "hub/source_control/preparations/routes.py",
        "hub/source_control/webhooks/routes.py",
        "hub/infrastructure/servers/routes.py",
        "hub/infrastructure/servers/schemas.py",
        "hub/infrastructure/terraform/routes.py",
        "hub/infrastructure/terraform/schemas.py",
        "hub/organizations/schemas.py",
        "hub/hosting/schemas.py",
        "hub/services/schemas.py",
    )
    assert all((api / path).is_file() for path in required)
    obsolete = (
        "hub/delivery/routes.py",
        "hub/delivery/schemas.py",
        "hub/source_control/routes.py",
        "hub/source_control/schemas.py",
        "hub/infrastructure/routes.py",
        "hub/infrastructure/servers.py",
        "hub/infrastructure/terraform.py",
        "hub/projects/memberships.py",
        "identity/sessions/mapping.py",
    )
    assert all(not (api / path).exists() for path in obsolete)

    for path in api.rglob("routes.py"):
        tree = ast.parse(path.read_text())
        assert not any(
            isinstance(node, ast.ClassDef)
            and any(
                isinstance(base, ast.Name) and base.id in {"BaseModel", "Contract"}
                for base in node.bases
            )
            for node in ast.walk(tree)
        ), f"HTTP models must live in schemas.py, not {path.relative_to(api)}"


def test_http_adapters_do_not_access_internal_execution_or_infrastructure_adapters():
    forbidden_imports = (
        "shared.mediator.Mediator",
        "shared.db.unit_of_work.SQLAlchemyUnitOfWork",
        "hub.infra.",
        "identity.infra.",
    )
    route_roots = (SRC / "api" / "hub", SRC / "api" / "identity")
    for path in (candidate for root in route_roots for candidate in root.rglob("*.py")):
        module_parts = path.relative_to(SRC).with_suffix("").parts
        package = module_parts if module_parts[-1] == "__init__" else module_parts[:-1]
        module = ".".join(package if module_parts[-1] == "__init__" else module_parts)
        source = path.read_text()
        targets = set(imports(source, module, module_parts[-1] == "__init__"))
        assert not any(
            target == forbidden or target.startswith(forbidden)
            for target in targets
            for forbidden in forbidden_imports
        ), path
        assert "execute_internal(" not in source, path
        tree = ast.parse(source)
        assert not any(
            alias.name.endswith(("Handler", "Repository", "Reader", "Provider"))
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
        ), path


def boundary_failures(sources):
    graph = {
        module: set(imports(source, module, package))
        for module, (source, package) in sources.items()
    }
    failures = []
    for origin in sources:
        visited = set()
        pending = list(graph[origin])
        while pending:
            target = pending.pop()
            if target in visited:
                continue
            visited.add(target)
            if violation(origin, target):
                failures.append(f"{origin} -> {target}")
            if target == "identity.contracts" or target.startswith("identity.contracts."):
                continue
            # Importing a child executes its package initializers. Follow their
            # reexports, but check ordinary modules as their own origins; treating
            # every transitive import as an import by the caller incorrectly makes
            # an HTTP adapter responsible for its dependencies' SQL imports.
            for package, (_, is_package) in sources.items():
                if is_package and (target == package or target.startswith(package + ".")):
                    pending.extend(graph[package])
            origin_context = context_name(origin)
            origin_parts = origin.split(".")
            origin_layer = origin_parts[1:2]
            if origin_context and origin_layer in (["domain"], ["application"]):
                pending.extend(graph.get(target, ()))
    return sorted(failures)


def test_indirect_package_reexport_cannot_smuggle_infrastructure_into_core():
    sources = {
        "identity": ("from .infra.security.opaque_secrets import PepperedTokenHasher", True),
        "identity.application.flow": ("from identity import PepperedTokenHasher", False),
        "identity.infra.security.opaque_secrets": ("import hmac", False),
    }
    failures = boundary_failures(sources)
    assert "identity.application.flow -> identity.infra.security.opaque_secrets" in failures
    assert "identity.application.flow -> hmac" in failures


@pytest.mark.parametrize(
    "module,source,forbidden",
    [
        ("identity.application.flow", "from ..infra import tokens", True),
        ("identity.application.flow", "from ..domain import credentials", False),
        ("identity.application.flow", "from shared.mediator import Command", False),
        ("hub.application.flow", "from worker.jobs import WorkerJob", True),
        ("identity.application.flow", "from pydantic import BaseModel", False),
        ("identity.domain.model", "from pydantic import BaseModel", True),
        ("hub.application.flow", "from identity import contracts", True),
        (
            "api.hub.resources.routes",
            "from hub.infra import persistence",
            True,
        ),
        (
            "backend",
            "from hub.infra import module",
            False,
        ),
        ("shared.infra.database", "import containers.http", True),
        ("identity.contracts", "from .infra import tokens", True),
        ("identity.infra.security.opaque_secrets", "from shared.infra import database", False),
        ("hub.infra.persistence", "from identity.domain import records", True),
        ("identity.infra.persistence", "from .models import UserRow", False),
        ("identity.infra.persistence", "import sqlalchemy", False),
        ("identity.infra.persistence", "from datetime import datetime", False),
        ("identity.infra.persistence", "import shared", False),
        (
            "identity.infra.persistence",
            "from shared.outbox.repository import enqueue_outbox_message",
            False,
        ),
        (
            "identity.application.flow",
            "from shared.outbox.repository import enqueue_outbox_message",
            True,
        ),
        ("identity.infra.persistence", "from shared.domain import value", True),
        ("identity.infra.persistence", "from api import errors", True),
        ("identity.infra.persistence", "from backend import settings", True),
        (
            "worker.scheduler",
            "from worker.tasks import resources",
            False,
        ),
        (
            "worker.composition",
            "from worker.dependencies import ApplicationWorkerProvider",
            False,
        ),
        (
            "api.composition",
            "from hub.module import HubModule",
            False,
        ),
        (
            "api.composition",
            "from api.core.providers import APIProvider",
            False,
        ),
        ("worker.composition", "from api.app import create_app", True),
        (
            "shared.application.interfaces.example",
            "from hub.module import HubModule",
            True,
        ),
        ("worker.scheduler", "from api.composition import make_api_container", True),
    ],
)
def test_checker_resolves_relative_imports_and_reexports(module, source, forbidden):
    assert any(violation(module, target) for target in imports(source, module)) is forbidden


def test_application_packages_import_without_io_frameworks_or_other_contexts():
    # Independent interpreters prevent previously loaded modules from hiding a leak.
    for context in ("identity", "hub"):
        script = """
import importlib.abc,sys
sys.path.insert(0,sys.argv[1])
class DenyIO(importlib.abc.MetaPathFinder):
    def find_spec(self,fullname,path=None,target=None):
        if any(
            fullname == name or fullname.startswith(name + ".")
            for name in sys.argv[3].split(",")
        ):
            raise AssertionError('Forbidden dependency: '+fullname)
sys.meta_path.insert(0,DenyIO())
if sys.argv[2]=='identity':
    import identity.application.authentication.login
    import identity.application.sessions.revoke_session
else:
    import hub.application.resources.catalog
    import hub.domain
"""
        # Pydantic uses stdlib modules such as secrets internally. The import
        # graph check above still restricts their use in application source.
        denied = (IO_LIBRARIES - sys.stdlib_module_names - {"pydantic"}) | (CONTEXTS - {context})
        subprocess.run(
            [sys.executable, "-I", "-c", script, str(SRC), context, ",".join(sorted(denied))],
            check=True,
            capture_output=True,
            text=True,
        )


def test_public_openapi_matches_versioned_ledger_contract():
    expected = json.loads((BACKEND / "tests/contracts/openapi.json").read_text())
    backend_settings = BackendSettings(token_pepper="baseline-test-pepper-" * 3)
    database_settings = DatabaseSettings(
        database_url="postgresql+psycopg://localhost:1/devops_hub_test"
    )
    api_settings = APISettings(
        title="Ownlayer API",
        version="0.1.0",
        description=(
            "Ownlayer API for organization and project hosting, customer-owned infrastructure, "
            "and application delivery."
        ),
        openapi_url="/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
        allowed_origins=("http://localhost:3000", "http://127.0.0.1:3000"),
        trusted_hosts=(),
        cookie_secure=True,
        environment="test",
    )
    assert (
        create_app(
            backend_settings,
            database_settings=database_settings,
            api_settings=api_settings,
        ).openapi()
        == expected
    )


def test_initial_migration_is_a_single_explicit_snapshot():
    migrations = {
        path.name: path.read_text() for path in (BACKEND / "migrations/versions").glob("*.py")
    }
    assert {
        "initial_schema.py",
        "20261226_request_keys.py",
        "20261226_workflow_action_uncertain.py",
        "20261226_simplify_fingerprints.py",
    } <= set(migrations)

    initial = migrations["initial_schema.py"]
    assert 'revision: str = "initial_schema"' in initial
    assert "down_revision: str | Sequence[str] | None = None" in initial
    assert initial.count("op.create_table(") == 40
    assert '"outbox_messages"' in initial
    assert '"project_onboardings"' in initial
    assert '"audit_events"' not in initial
    assert '"identity_activity"' not in initial
    assert '"resource_activity"' not in initial
    assert "op.f(" not in initial
    assert "fk_terraform_stack_active_run" in initial
    assert "create_all(" not in initial
    assert "drop_all(" not in initial
    assert "registered_metadata" not in initial

    request_keys = migrations["20261226_request_keys.py"]
    assert 'revision: str = "20261226_request_keys"' in request_keys
    assert 'down_revision: str | Sequence[str] | None = "initial_schema"' in request_keys
    assert 'op.create_table(\n        "build_retry_requests"' in request_keys

    uncertain = migrations["20261226_workflow_action_uncertain.py"]
    assert 'down_revision: str | Sequence[str] | None = "20261226_request_keys"' in uncertain
    assert "'uncertain'" in uncertain
    retry_requests = migrations["20261226_simplify_fingerprints.py"]
    assert 'down_revision: str | Sequence[str] | None = "20261226_workflow_uncertain"' in (
        retry_requests
    )
    assert 'op.drop_column("build_retry_requests", "request_fingerprint")' in retry_requests
    assert 'op.drop_column("builds", "request_fingerprint")' in retry_requests
    assert 'op.drop_column("deployments", "request_fingerprint")' not in retry_requests
    final = migrations["20261227_remove_workflow_actions_and_resource_hash.py"]
    assert 'down_revision: str | Sequence[str] | None = "20261226_simplify_fingerprints"' in final
    assert 'op.drop_table("workflow_action_requests")' in final
    assert 'op.drop_column("idempotency_records", "request_hash")' in final
    assert "pending or uncertain standalone workflow actions" in final
