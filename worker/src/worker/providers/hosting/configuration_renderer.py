"""Renderer for the reviewed FastAPI on customer VPS blueprint, version 1.0.0."""

import json
from dataclasses import dataclass
from importlib.resources import files as package_files
from uuid import UUID

from ownlayer_contracts.hosting import (
    HostingBlueprintParametersContext,
    HostingConfigurationPublicationExecutionContext,
    HostingServiceContext,
)
from ownlayer_contracts.source_control import SourcePreparationObservation
from worker.errors import WorkerFailure
from worker.jobs.hosting.contracts import GeneratedConfigurationFile, HostingConfigurationRenderer


@dataclass(frozen=True, slots=True)
class _Blueprint:
    id: str
    version: str


class FastApiVpsHostingConfigurationRenderer(HostingConfigurationRenderer):
    def render(
        self,
        context: HostingConfigurationPublicationExecutionContext,
    ) -> tuple[GeneratedConfigurationFile, ...]:
        blueprint = _Blueprint(context.blueprint_id, context.blueprint_version)
        if (blueprint.id, blueprint.version) not in {
            ("fastapi-vps-postgresql", "1.0.0"),
            ("fastapi-vps-postgresql", "1.1.0"),
            ("fastapi-vps-postgresql", "1.2.0"),
        }:
            raise WorkerFailure(
                "hosting_blueprint_unavailable",
                "Hosting blueprint renderer is unavailable",
                kind="conflict",
            )
        return render_fastapi_vps_postgresql(
            service=context.service,
            parameters=context.parameters,
            blueprint=blueprint,
            source_inspection=context.source_inspection,
        )


def render_fastapi_vps_postgresql(
    *,
    service: HostingServiceContext,
    parameters: HostingBlueprintParametersContext,
    source_inspection: SourcePreparationObservation,
    blueprint: _Blueprint,
) -> tuple[GeneratedConfigurationFile, ...]:
    """Render safe, reproducible configuration without embedding secret values."""
    if service.service_id != parameters.service_id:
        raise WorkerFailure(
            "hosting_service_mismatch",
            "Blueprint service does not match the selected service identity",
            kind="conflict",
        )
    if source_inspection.application_type != "fastapi":
        raise WorkerFailure(
            "hosting_source_unsupported",
            "The selected blueprint requires a FastAPI source inspection",
            kind="conflict",
        )

    specification = service.specification
    reserved_environment_names = {
        "DATABASE_URL",
        "PORT",
        "POSTGRES_DB",
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
    }
    if reserved_environment_names.intersection(
        variable.name for variable in specification.environment
    ):
        raise WorkerFailure(
            "hosting_environment_conflict",
            "Service environment variables conflict with blueprint-owned settings",
            kind="conflict",
        )
    compose_build_context = (
        ".." if specification.build_context == "." else f"../{specification.build_context}"
    )
    compose_build_context = compose_build_context.replace("$", "$$")
    compose_dockerfile = (
        specification.dockerfile
        if specification.build_context == "."
        else specification.dockerfile[len(specification.build_context) + 1 :]
    )
    compose_dockerfile = compose_dockerfile.replace("$", "$$")
    common = {
        "build": {
            "context": compose_build_context,
            "dockerfile": compose_dockerfile,
        },
        "image": f"${{IMAGE_REFERENCE:-{specification.service_name}:local}}",
        "environment": {
            "DATABASE_URL": "${DATABASE_URL:?Set DATABASE_URL in the protected environment file}",
            "PORT": str(specification.port),
            **{
                item.name: item.public_value.replace("$", "$$")
                if item.public_value is not None
                else f"${{{item.name}:?Set {item.name} in the protected environment file}}"
                for item in specification.environment
            },
        },
        "expose": [specification.port],
        "healthcheck": {
            "test": [
                "CMD",
                "python",
                "-c",
                "import urllib.request; urllib.request.urlopen('http://127.0.0.1:' "
                "+ __import__('os').environ['PORT'] + "
                f"{json.dumps(specification.health_check.path)}).read()",
            ],
            "interval": "30s",
            "timeout": f"{specification.health_check.timeout_seconds}s",
            "retries": 3,
            "start_period": "30s",
        },
        "restart": "unless-stopped",
    }
    database_version = next(
        (
            dependency.version
            for dependency in specification.dependencies
            if dependency.kind == "postgres"
        ),
        "16",
    )
    common["depends_on"] = {"database": {"condition": "service_healthy"}}
    compose = {
        "services": {
            "application": common,
            "database": {
                "image": f"postgres:{database_version}",
                "environment": {
                    "POSTGRES_DB": "${POSTGRES_DB:?Set "
                    "POSTGRES_DB in the protected environment file}",
                    "POSTGRES_USER": "${POSTGRES_USER:?Set "
                    "POSTGRES_USER in the protected environment file}",
                    "POSTGRES_PASSWORD": "${POSTGRES_PASSWORD:?Set "
                    "POSTGRES_PASSWORD in the protected environment file}",
                },
                "volumes": ["postgres-data:/var/lib/postgresql/data"],
                "healthcheck": {
                    "test": [
                        "CMD-SHELL",
                        'pg_isready -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"',
                    ],
                    "interval": "10s",
                    "timeout": "5s",
                    "retries": 5,
                },
                "restart": "unless-stopped",
            },
        },
        "volumes": {"postgres-data": {}},
    }
    development_overlay = _https_overlay("Caddyfile.development")
    production_overlay = _https_overlay("Caddyfile.production")
    app_config = {
        "format_version": "1",
        "blueprint": {"id": blueprint.id, "version": blueprint.version},
        "service": {
            "id": str(service.service_id),
            "name": specification.service_name,
            "configuration_revision": service.configuration_revision,
            "source_repository_id": str(service.source_repository_id),
            "build": {
                "context": specification.build_context,
                "dockerfile": specification.dockerfile,
            },
            "port": specification.port,
            "health_check": {
                "path": specification.health_check.path,
                "timeout_seconds": specification.health_check.timeout_seconds,
            },
            "runtime_variables": [item.name for item in specification.environment],
        },
        "environments": {
            "development": {
                "id": str(parameters.development_environment_id),
                "server_id": str(parameters.development_server_id),
                "domain": parameters.development_domain,
                "ssh_host_key_fingerprint": parameters.development_host_key_fingerprint,
                "persistent": True,
            },
            "production": {
                "id": str(parameters.production_environment_id),
                "server_id": str(parameters.production_server_id),
                "domain": parameters.production_domain,
                "ssh_host_key_fingerprint": parameters.production_host_key_fingerprint,
                "persistent": True,
            },
        },
    }
    # json.dumps output is valid YAML for the scalar and object subset used here.
    compose_text = json.dumps(compose, indent=2, sort_keys=True) + "\n"
    config_text = json.dumps(app_config, indent=2, sort_keys=True) + "\n"
    files = (
        GeneratedConfigurationFile(
            ".github/workflows/developers-hub-build.yml",
            _github_build_workflow(service, blueprint),
        ),
        GeneratedConfigurationFile(
            ".github/workflows/developers-hub-deploy.yml",
            _github_deployment_workflow(service, blueprint),
        ),
        GeneratedConfigurationFile("deployment/compose.yaml", compose_text),
        GeneratedConfigurationFile("deployment/compose.development.yaml", development_overlay),
        GeneratedConfigurationFile("deployment/compose.production.yaml", production_overlay),
        GeneratedConfigurationFile(
            "deployment/Caddyfile.development",
            _caddyfile(parameters.development_domain, specification.port),
        ),
        GeneratedConfigurationFile(
            "deployment/Caddyfile.production",
            _caddyfile(parameters.production_domain, specification.port),
        ),
        GeneratedConfigurationFile("hub.yaml", config_text),
        GeneratedConfigurationFile(
            "deployment/.env.example",
            "# Copy to a protected .env file on the target server. Never commit real values.\n"
            f"PORT={specification.port}\n"
            "POSTGRES_DB=app\n"
            "POSTGRES_USER=app\n"
            "POSTGRES_PASSWORD=replace-with-a-random-secret\n"
            "DATABASE_URL=postgresql://app:replace-with-a-random-secret@database:5432/app\n"
            + "".join(
                f"# Set {item.name} in the protected environment file.\n"
                for item in specification.environment
                if item.secret_configured
            ),
        ),
        GeneratedConfigurationFile(
            "deployment/scripts/backup-postgres.sh", _backup_script(blueprint)
        ),
        GeneratedConfigurationFile(
            "deployment/scripts/restore-postgres.sh", _restore_script(blueprint)
        ),
        *_backup_systemd_files(service.service_id, blueprint),
        GeneratedConfigurationFile(
            "deployment/OPERATIONS.md", _operations_guide(service.service_id, blueprint)
        ),
        GeneratedConfigurationFile("deployment/.gitignore", "/backups/\n*.dump\n"),
    )
    if service.specification.dockerfile not in source_inspection.dockerfile_paths:
        if source_inspection.dockerfile_paths:
            raise WorkerFailure(
                "hosting_dockerfile_mismatch",
                "The service Dockerfile must match an existing repository Dockerfile",
                kind="conflict",
            )
        application_module = source_inspection.application_module
        manifest_path = source_inspection.dependency_manifest_path
        if application_module is None or manifest_path is None:
            raise WorkerFailure(
                "hosting_source_incomplete",
                "Source inspection needs an explicit FastAPI entry point and dependency manifest",
                kind="conflict",
            )
        build_context = service.specification.build_context
        relative_manifest = (
            manifest_path
            if build_context == "."
            else manifest_path[len(build_context) + 1 :]
            if manifest_path.startswith(build_context + "/")
            else None
        )
        if not relative_manifest:
            raise WorkerFailure(
                "hosting_manifest_outside_context",
                "The selected dependency manifest must be inside the service build context",
                kind="conflict",
            )
        filename = relative_manifest.rsplit("/", 1)[-1].casefold()
        if filename == "pyproject.toml":
            manifest_directory = (
                relative_manifest.rsplit("/", 1)[0] if "/" in relative_manifest else "."
            )
            install_target = "/app" if manifest_directory == "." else f"/app/{manifest_directory}"
            install_command = (
                f"RUN pip install --no-cache-dir {install_target} "
                "&& pip install --no-cache-dir 'uvicorn[standard]'"
            )
        elif filename == "requirements.txt" or filename.startswith("requirements-"):
            install_command = (
                f"RUN pip install --no-cache-dir -r /app/{relative_manifest} "
                "&& pip install --no-cache-dir 'uvicorn[standard]'"
            )
        else:
            raise WorkerFailure(
                "hosting_manifest_unsupported",
                "The selected dependency manifest is not supported by the FastAPI blueprint",
                kind="conflict",
            )
        dockerfile_template = (
            package_files(__package__)
            .joinpath("templates", "applications", "fastapi", "1.0.0", "Dockerfile")
            .read_text(encoding="utf-8")
        )
        dockerfile = (
            dockerfile_template.replace("@@INSTALL_DEPENDENCIES@@", install_command)
            .replace("@@APPLICATION_MODULE@@", application_module)
            .replace("@@PORT@@", str(specification.port))
        )
        if "@@" in dockerfile:
            raise WorkerFailure(
                "hosting_template_invalid",
                "FastAPI application template contains an unresolved setting",
                kind="conflict",
            )
        files = (*files, GeneratedConfigurationFile(service.specification.dockerfile, dockerfile))
    customer_files = set(source_inspection.dockerfile_paths)
    customer_files.update(source_inspection.ci_workflow_paths)
    customer_files.update(source_inspection.deployment_configuration_paths)
    return tuple(item for item in files if item.path not in customer_files)


def _github_build_workflow(service: HostingServiceContext, blueprint: _Blueprint) -> str:
    return _render_workflow_template("build-workflow.yml", service, blueprint)


def _github_deployment_workflow(service: HostingServiceContext, blueprint: _Blueprint) -> str:
    return _render_workflow_template("deployment-workflow.yml", service, blueprint)


def _render_workflow_template(
    filename: str, service: HostingServiceContext, blueprint: _Blueprint
) -> str:
    if filename == "build-workflow.yml":
        version = "1.0.0" if blueprint.version == "1.0.0" else "1.1.0"
        template_path = (
            "templates",
            "delivery",
            "github-actions",
            "build-workflows",
            f"{version}.yml",
        )
    elif filename == "deployment-workflow.yml":
        template_path = (
            "templates",
            "delivery",
            "github-actions",
            "deployment-workflows",
            f"{blueprint.version}.yml",
        )
    else:
        raise ValueError(f"Unsupported hosting workflow template: {filename}")
    template = package_files(__package__).joinpath(*template_path).read_text(encoding="utf-8")
    specification = service.specification
    replacements = {
        "@@SERVICE_ID@@": str(service.service_id),
        "@@SERVICE_NAME@@": specification.service_name,
        "@@BUILD_CONTEXT_JSON@@": json.dumps(specification.build_context),
        "@@DOCKERFILE_JSON@@": json.dumps(specification.dockerfile),
        "@@HEALTH_PATH@@": specification.health_check.path,
    }
    for placeholder, value in replacements.items():
        template = template.replace(placeholder, value)
    if "@@" in template:
        raise ValueError("Hosting workflow template contains an unresolved value.")
    return template


def _https_overlay(caddyfile: str) -> str:
    overlay = {
        "services": {
            "https": {
                "image": "caddy:2",
                "ports": ["80:80", "443:443"],
                "volumes": [
                    f"./{caddyfile}:/etc/caddy/Caddyfile:ro",
                    "caddy-data:/data",
                    "caddy-config:/config",
                ],
                "depends_on": {"application": {"condition": "service_healthy"}},
                "restart": "unless-stopped",
            }
        },
        "volumes": {"caddy-data": {}, "caddy-config": {}},
    }
    return json.dumps(overlay, indent=2, sort_keys=True) + "\n"


def _caddyfile(domain: str, port: int) -> str:
    return f"{domain} {{\n    reverse_proxy application:{port}\n}}\n"


def _backup_systemd_files(
    service_id: UUID, blueprint: _Blueprint
) -> tuple[GeneratedConfigurationFile, ...]:
    brand = "ownlayer" if blueprint.version == "1.2.0" else "developers-hub"
    service_name = f"{brand}-backup-{service_id}"
    service_root = f"/var/lib/developers-hub/services/{service_id}"
    files: list[GeneratedConfigurationFile] = []
    for environment, hour in (("development", "03"), ("production", "02")):
        unit = f"{service_name}-{environment}"
        directory = f"{service_root}/{environment}/deployment"
        files.extend(
            (
                GeneratedConfigurationFile(
                    f"deployment/systemd/{unit}.service",
                    "\n".join(
                        (
                            "[Unit]",
                            f"Description=PostgreSQL backup for {environment}",
                            "[Service]",
                            "Type=oneshot",
                            "UMask=0077",
                            f"ExecStart=/usr/bin/bash {directory}/scripts/backup-postgres.sh "
                            f"{directory}/backups",
                            "",
                        )
                    ),
                ),
                GeneratedConfigurationFile(
                    f"deployment/systemd/{unit}.timer",
                    "\n".join(
                        (
                            "[Unit]",
                            f"Description=Daily PostgreSQL backup for {environment}",
                            "[Timer]",
                            f"OnCalendar=*-*-* {hour}:00:00",
                            "Persistent=true",
                            "RandomizedDelaySec=15m",
                            f"Unit={unit}.service",
                            "[Install]",
                            "WantedBy=timers.target",
                            "",
                        )
                    ),
                ),
            )
        )
    return tuple(files)


def _backup_script(blueprint: _Blueprint) -> str:
    return _render_static_template("backup-postgres.sh", blueprint)


def _restore_script(blueprint: _Blueprint) -> str:
    return _render_static_template("restore-postgres.sh", blueprint)


def _operations_guide(service_id: UUID, blueprint: _Blueprint) -> str:
    return _render_static_template("operations.md", blueprint, {"@@SERVICE_ID@@": str(service_id)})


def _render_static_template(
    filename: str,
    blueprint: _Blueprint,
    replacements: dict[str, str] | None = None,
) -> str:
    version = blueprint.version
    if filename in {"backup-postgres.sh", "restore-postgres.sh"}:
        version = "1.0.0"
    template = (
        package_files(__package__)
        .joinpath(
            "templates",
            "blueprints",
            "fastapi-vps-postgresql",
            version,
            filename,
        )
        .read_text(encoding="utf-8")
    )
    for placeholder, value in (replacements or {}).items():
        template = template.replace(placeholder, value)
    if "@@" in template:
        raise ValueError("Hosting configuration template contains an unresolved value.")
    return template
