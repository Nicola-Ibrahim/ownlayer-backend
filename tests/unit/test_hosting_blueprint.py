import asyncio
import json
import os
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import yaml

from hub.application.hosting.accept_merged_configuration import (
    AcceptMergedConfigurationCommand,
    AcceptMergedConfigurationHandler,
)
from hub.application.hosting.get_project_onboarding import (
    GetProjectOnboardingHandler,
    GetProjectOnboardingQuery,
)
from hub.application.hosting.propose_hosting_configuration import (
    ProposeHostingConfigurationCommand,
    ProposeHostingConfigurationHandler,
)
from hub.application.hosting.select_hosting_blueprint import (
    SelectHostingBlueprintCommand,
    SelectHostingBlueprintHandler,
)
from hub.application.interfaces.delivery import (
    GitHubPullRequestReviewStatus,
)
from hub.application.interfaces.source_control import (
    GitHubInstallation,
    RepositoryProviderContext,
)
from hub.application.projects.create_project import (
    CreateProjectCommand,
    CreateProjectHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DatabaseDependency,
    DeploymentSpecification,
    RuntimeVariable,
    SecretReference,
)
from hub.domain.errors import DomainError
from hub.domain.hosting.blueprint import (
    FASTAPI_VPS_POSTGRESQL,
    FASTAPI_VPS_POSTGRESQL_V1_0,
    FASTAPI_VPS_POSTGRESQL_V1_2,
    HostingBlueprintParameters,
)
from hub.domain.hosting.onboarding import ProjectOnboarding, ProjectOnboardingStage
from hub.domain.infrastructure.server import CustomerVps, VpsInspection
from hub.domain.infrastructure.server_configuration import (
    ServerConfigurationOperation,
    ServerConfigurationStatus,
)
from hub.domain.organizations.organization import Organization
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from hub.domain.projects.project import Project, ProjectName
from hub.domain.resources.capacity import ProjectQuotaConfiguration
from hub.domain.services.service import Service
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.domain.source_control.source_preparation import SourceInspection, SourcePreparationStatus
from hub.infra.persistence.onboarding.mapping import onboarding_from_row, onboarding_values
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.hosting import (
    HostingBlueprintParametersContext,
    HostingConfigurationPublicationExecutionContext,
    HostingDatabaseDependency,
    HostingDeploymentSpecification,
    HostingHealthCheck,
    HostingRuntimeVariable,
    HostingServiceContext,
    publish_hosting_configuration,
)
from ownlayer_contracts.source_control import SourcePreparationObservation
from worker.providers.hosting.configuration_renderer import (
    FastApiVpsHostingConfigurationRenderer,
)

NOW = datetime(2026, 12, 13, tzinfo=UTC)
FINGERPRINT = "SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def test_blueprint_parameters_normalize_public_domains_and_reject_shared_targets():
    parameters = HostingBlueprintParameters(
        service_id=uuid4(),
        development_environment_id=uuid4(),
        production_environment_id=uuid4(),
        development_server_id=uuid4(),
        production_server_id=uuid4(),
        development_domain="Dev.Example.com",
        production_domain="www.example.com",
        development_host_key_fingerprint=FINGERPRINT,
        production_host_key_fingerprint=FINGERPRINT,
    )

    assert parameters.development_domain == "dev.example.com"
    assert parameters.production_domain == "www.example.com"
    with pytest.raises(DomainError, match="fingerprints"):
        HostingBlueprintParameters(
            service_id=uuid4(),
            development_environment_id=uuid4(),
            production_environment_id=uuid4(),
            development_server_id=uuid4(),
            production_server_id=uuid4(),
            development_domain="dev.example.com",
            production_domain="prod.example.com",
            development_host_key_fingerprint="unverified",
            production_host_key_fingerprint=FINGERPRINT,
        )
    with pytest.raises(DomainError, match="distinct"):
        HostingBlueprintParameters(
            service_id=uuid4(),
            development_environment_id=uuid4(),
            production_environment_id=uuid4(),
            development_server_id=uuid4(),
            production_server_id=uuid4(),
            development_domain="example.com",
            production_domain="EXAMPLE.com",
            development_host_key_fingerprint=FINGERPRINT,
            production_host_key_fingerprint=FINGERPRINT,
        )


def test_fastapi_blueprint_renders_deterministic_customer_files_without_secrets(tmp_path):
    service_id = uuid4()
    service = Service(
        service_id,
        uuid4(),
        uuid4(),
        3,
        DeploymentSpecification(
            service_name="api",
            dockerfile="Dockerfile",
            build_context=".",
            port=8000,
            health_check=ApplicationHealthCheck("/health"),
            resources=ApplicationResources(cpu_millis=500, memory_bytes=1024**3),
            dependencies=(DatabaseDependency("postgres", "16"),),
            environment=(
                RuntimeVariable("PUBLIC_MODE", public_value="production"),
                RuntimeVariable("PRIVATE_KEY", secret_reference=SecretReference(uuid4())),
            ),
            preview_enabled=False,
            preview_lifetime_hours=None,
            target_id="local",
        ),
    )
    parameters = HostingBlueprintParameters(
        service_id=service_id,
        development_environment_id=uuid4(),
        production_environment_id=uuid4(),
        development_server_id=uuid4(),
        production_server_id=uuid4(),
        development_domain="dev.example.com",
        production_domain="app.example.com",
        development_host_key_fingerprint=FINGERPRINT,
        production_host_key_fingerprint=FINGERPRINT,
    )

    generated = _render(service, parameters, _source_inspection())
    files = {item.path: item.content for item in generated}

    assert files == {
        item.path: item.content for item in _render(service, parameters, _source_inspection())
    }
    assert files["deployment/compose.yaml"].count("postgres-data") == 2
    workflow = yaml.load(
        files[".github/workflows/developers-hub-build.yml"], Loader=yaml.BaseLoader
    )
    assert workflow["run-name"] == (
        "Ownlayer build ${{ inputs.operation_id }} ${{ inputs.build_id }}"
    )
    assert workflow["permissions"] == {
        "contents": "read",
        "packages": "write",
        "deployments": "write",
    }
    assert workflow["jobs"]["build"]["steps"][-1]["if"] == "always()"
    build_steps = workflow["jobs"]["build"]["steps"]
    for step in build_steps:
        if "run" in step:
            subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True)
    artifact_summary = next(
        step for step in build_steps if step["name"] == "Show immutable artifact reference"
    )
    assert "steps.image.outputs.digest" in artifact_summary["if"]
    assert "GITHUB_STEP_SUMMARY" in artifact_summary["run"]
    assert "ghcr.io/%s/%s@%s" in artifact_summary["run"]
    assert "${GITHUB_REPOSITORY%%/*}" in workflow["jobs"]["build"]["steps"][4]["run"]
    outcome_script = workflow["jobs"]["build"]["steps"][-1]["run"]
    assert "state=failure" in outcome_script
    assert "state=success" in outcome_script
    assert '"image_digest":$image_digest' in outcome_script
    assert '"workflow_run_id":$workflow_run_id' in outcome_script
    assert "repos/$GITHUB_REPOSITORY/deployments" in outcome_script
    workflow_text = files[".github/workflows/developers-hub-build.yml"]
    deploy_workflow_text = files[".github/workflows/developers-hub-deploy.yml"]
    for customer_workflow in (workflow_text, deploy_workflow_text):
        assert "DEVELOPERS_HUB_API" not in customer_workflow
        assert "HUB_API_URL" not in customer_workflow
        assert "api.developers-hub" not in customer_workflow
    assert "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683" in workflow_text
    assert "docker/setup-buildx-action@e468171a9de216ec08956ac3ada2f0791b6bd435" in workflow_text
    assert "docker/login-action@184bdaa0721073962dff0199f1fb9940f07167d1" in workflow_text
    assert "docker/build-push-action@263435318d21b8e681c14492fe198d362a7d2c83" in workflow_text
    assert '"image_digest":$image_digest' in workflow_text
    assert "postgres:16" in files["deployment/compose.yaml"]
    assert "service_healthy" in files["deployment/compose.yaml"]
    assert '"context": ".."' in files["deployment/compose.yaml"]
    assert (
        "postgresql://app:replace-with-a-random-secret@database:5432/app"
        in files["deployment/.env.example"]
    )
    assert "dev.example.com" in files["deployment/Caddyfile.development"]
    assert "app.example.com" in files["deployment/Caddyfile.production"]
    assert "Caddyfile.development" in files["deployment/compose.development.yaml"]
    assert "Caddyfile.production" in files["deployment/compose.production.yaml"]
    hub_configuration = json.loads(files["hub.yaml"])
    assert (
        hub_configuration["environments"]["development"]["ssh_host_key_fingerprint"] == FINGERPRINT
    )
    assert '"PUBLIC_MODE": "production"' in files["deployment/compose.yaml"]
    assert "PRIVATE_KEY" in files["deployment/.env.example"]
    assert str(service.specification.environment[1].secret_reference.id) not in "".join(
        files.values()
    )
    assert "/backups/" in files["deployment/.gitignore"]
    backup_script = files["deployment/scripts/backup-postgres.sh"]
    restore_script = files["deployment/scripts/restore-postgres.sh"]
    assert "chmod 700" in backup_script and "mktemp" in backup_script
    assert 'pg_dump --username="$POSTGRES_USER"' in backup_script
    assert "pg_restore --list" in backup_script
    assert "sha256sum" in backup_script and ".sha256" in backup_script
    assert 'compose_overlay="compose.$environment.yaml"' in backup_script
    assert 'cd "$script_dir/../.."' in backup_script
    assert 'backup_directory="${1:-./deployment/backups}"' in backup_script
    assert "compose.production.yaml" not in backup_script
    assert "--single-transaction" in restore_script
    assert 'pg_restore --username="$POSTGRES_USER"' in restore_script
    assert "sha256sum --check" in restore_script
    assert restore_script.index("pg_restore --list") < restore_script.index(
        "stop application https"
    )
    assert 'compose_overlay="compose.$environment.yaml"' in restore_script
    assert 'cd "$script_dir/../.."' in restore_script
    assert 'confirmation_phrase="RESTORE $environment_label DATABASE"' in restore_script
    assert "compose.production.yaml" not in restore_script
    assert "unix:///run/user/$(id -u)/docker.sock" in backup_script
    assert "unix:///run/user/$(id -u)/docker.sock" in restore_script
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker = fake_bin / "docker"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >> "$DOCKER_CALL_LOG"\n'
        'if [[ "$*" == *pg_dump* ]]; then printf "valid-dump"; fi\n',
        encoding="utf-8",
    )
    docker.chmod(0o755)
    sha256sum = fake_bin / "sha256sum"
    sha256sum.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1" == --check ]]; then exit 0; fi\n'
        'printf "test-checksum  %s\\n" "${@: -1}"\n',
        encoding="utf-8",
    )
    sha256sum.chmod(0o755)
    call_log = tmp_path / "docker-calls.log"
    script_environment = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "DOCKER_CALL_LOG": str(call_log),
    }
    for environment in ("development", "production"):
        environment_root = tmp_path / environment
        scripts = environment_root / "deployment" / "scripts"
        scripts.mkdir(parents=True)
        backup_path = scripts / "backup-postgres.sh"
        backup_path.write_text(backup_script, encoding="utf-8")
        subprocess.run(
            ["bash", str(backup_path)],
            cwd=tmp_path,
            env=script_environment,
            check=True,
            capture_output=True,
            text=True,
        )
        assert list((environment_root / "deployment" / "backups").glob("*.dump"))
        calls = call_log.read_text(encoding="utf-8")
        assert f"-f compose.{environment}.yaml" in calls
        call_log.write_text("", encoding="utf-8")

        restore_path = scripts / "restore-postgres.sh"
        restore_path.write_text(restore_script, encoding="utf-8")
        restore_file = tmp_path / f"{environment}.dump"
        restore_file.write_text("valid-dump", encoding="utf-8")
        subprocess.run(
            ["bash", str(restore_path), str(restore_file)],
            cwd=tmp_path,
            env=script_environment,
            input=f"RESTORE {environment.upper()} DATABASE\n",
            check=True,
            capture_output=True,
            text=True,
        )
        calls = call_log.read_text(encoding="utf-8")
        assert calls.count(f"-f compose.{environment}.yaml") == 4
        call_log.write_text("", encoding="utf-8")
    backup_unit = f"developers-hub-backup-{service_id}"
    production_backup_service = files[f"deployment/systemd/{backup_unit}-production.service"]
    production_backup_timer = files[f"deployment/systemd/{backup_unit}-production.timer"]
    development_backup_timer = files[f"deployment/systemd/{backup_unit}-development.timer"]
    assert f"ExecStart=/usr/bin/bash /var/lib/developers-hub/services/{service_id}/production/" in (
        production_backup_service
    )
    assert "OnCalendar=*-*-* 02:00:00" in production_backup_timer
    assert "Persistent=true" in production_backup_timer
    assert "OnCalendar=*-*-* 03:00:00" in development_backup_timer
    for script in (backup_script, restore_script):
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)
    assert "off-site storage" in files["deployment/OPERATIONS.md"]
    operations_guide = files["deployment/OPERATIONS.md"]
    assert str(service_id) in operations_guide
    assert "<service-id>" not in operations_guide
    assert "RESTORE PRODUCTION DATABASE" in operations_guide
    assert "RESTORE DEVELOPMENT DATABASE" in operations_guide
    assert "## Continue without Ownlayer" in operations_guide
    assert "do not call Hub" in operations_guide
    assert "do not leave the Hub public key installed" in operations_guide
    assert "ssh-keygen -t ed25519 -N ''" in operations_guide
    assert "workflow cannot unlock passphrase-protected keys" in operations_guide
    assert "correlation values used only in GitHub" in operations_guide
    assert "persistent systemd user timer" in operations_guide
    assert "They accumulate on" in operations_guide
    assert "The generated release workflow rolls back the application image only" in (
        operations_guide
    )
    assert "alembic upgrade head" in operations_guide
    assert "compatible with both the currently active and candidate image" in operations_guide
    assert "Database restoration is a separate" in operations_guide

    deployment_workflow_text = files[".github/workflows/developers-hub-deploy.yml"]
    deployment_workflow = yaml.load(deployment_workflow_text, Loader=yaml.BaseLoader)
    assert deployment_workflow["run-name"] == (
        "Ownlayer deploy ${{ inputs.operation_id }} ${{ inputs.deployment_id }}"
    )
    assert deployment_workflow["permissions"] == {
        "contents": "read",
        "packages": "read",
        "deployments": "write",
    }
    assert deployment_workflow["jobs"]["deploy"]["environment"] == "${{ inputs.environment }}"
    deployment_steps = deployment_workflow["jobs"]["deploy"]["steps"]
    for step in deployment_steps:
        if "run" in step:
            subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True)
    assert deployment_steps[2]["name"] == "Verify the customer VPS SSH host key"
    assert 'grep -Fxq "$EXPECTED_FINGERPRINT"' in deployment_steps[2]["run"]
    configuration_transfer = deployment_steps[3]["run"]
    assert "'$destination/deployment/scripts'" in configuration_transfer
    assert ".config/systemd/user" in configuration_transfer
    assert "deployment/scripts/backup-postgres.sh" in configuration_transfer
    assert "deployment/scripts/restore-postgres.sh" in configuration_transfer
    assert f'unit_name="developers-hub-backup-{service_id}-${{{{ inputs.environment }}}}"' in (
        configuration_transfer
    )
    assert "'$unit_name.timer'" in configuration_transfer
    assert "systemctl --user enable --now" in configuration_transfer
    assert '"$SSH_USER@$SSH_HOST:$destination/deployment/scripts/"' in configuration_transfer
    for step in (deployment_steps[4], deployment_steps[6]):
        assert "DOCKER_HOST=unix:///run/user/\\$(id -u)/docker.sock" in step["run"]
    assert "@sha256:" in deployment_steps[4]["run"]
    assert deployment_steps[4]["id"] == "deploy"
    assert "--no-build --wait --wait-timeout 180" in deployment_steps[4]["run"]
    assert deployment_steps[5]["name"] == "Verify the approved public application health endpoint"
    assert "secrets.DEPLOYMENT_ENDPOINT_URL" in deployment_steps[5]["env"]["ENDPOINT_URL"]
    assert '"${ENDPOINT_URL}/health"' in deployment_steps[5]["run"]
    assert deployment_steps[6]["name"] == (
        "Restore the previous release if the candidate is unhealthy"
    )
    assert "failure()" in deployment_steps[6]["if"]
    assert "steps.deploy.outputs.previous_image" in deployment_steps[6]["if"]
    assert deployment_steps[-1]["if"] == "always()"
    assert "secrets.DEPLOYMENT_ENDPOINT_URL" in deployment_steps[-1]["env"]["ENDPOINT_URL"]
    assert '"endpoint_url":$endpoint_url' in deployment_steps[-1]["run"]
    assert "deployments/$deployment_id/statuses" in deployment_steps[-1]["run"]
    assert "${IMAGE_REFERENCE:-api:local}" in files["deployment/compose.yaml"]


def test_legacy_blueprint_keeps_its_original_generated_identity():
    service = Service(
        uuid4(),
        uuid4(),
        uuid4(),
        1,
        DeploymentSpecification(
            service_name="api",
            dockerfile="Dockerfile",
            build_context=".",
            port=8000,
            health_check=ApplicationHealthCheck("/health"),
            resources=ApplicationResources(cpu_millis=500, memory_bytes=1024**3),
            dependencies=(),
            environment=(),
            preview_enabled=False,
            preview_lifetime_hours=None,
        ),
    )
    parameters = HostingBlueprintParameters(
        service_id=service.id,
        development_environment_id=uuid4(),
        production_environment_id=uuid4(),
        development_server_id=uuid4(),
        production_server_id=uuid4(),
        development_domain="dev.example.com",
        production_domain="prod.example.com",
        development_host_key_fingerprint=FINGERPRINT,
        production_host_key_fingerprint=FINGERPRINT,
    )

    files = _render(service, parameters, _source_inspection(), FASTAPI_VPS_POSTGRESQL_V1_0)

    workflow = next(
        item.content for item in files if item.path.endswith("developers-hub-build.yml")
    )
    assert workflow.startswith("name: Developers-Hub build")
    app_config = next(item.content for item in files if item.path == "hub.yaml")
    assert '"version": "1.0.0"' in app_config


def test_blueprint_renderer_generates_only_a_missing_fastapi_dockerfile():
    project_id, repository_id = uuid4(), uuid4()
    service = _service(project_id, repository_id)
    parameters = HostingBlueprintParameters(
        service_id=service.id,
        development_environment_id=uuid4(),
        production_environment_id=uuid4(),
        development_server_id=uuid4(),
        production_server_id=uuid4(),
        development_domain="dev.example.com",
        production_domain="prod.example.com",
        development_host_key_fingerprint=FINGERPRINT,
        production_host_key_fingerprint=FINGERPRINT,
    )

    files = _render(service, parameters, _source_inspection(dockerfiles=()))

    dockerfiles = [item for item in files if item.path == "Dockerfile"]
    assert len(dockerfiles) == 1
    assert '"main:app"' in dockerfiles[0].content
    assert "pip install --no-cache-dir -r /app/requirements.txt" in dockerfiles[0].content


def test_current_blueprint_uses_ownlayer_customer_configuration_names():
    project_id, repository_id = uuid4(), uuid4()
    service = _service(project_id, repository_id)
    parameters = HostingBlueprintParameters(
        service_id=service.id,
        development_environment_id=uuid4(),
        production_environment_id=uuid4(),
        development_server_id=uuid4(),
        production_server_id=uuid4(),
        development_domain="dev.example.com",
        production_domain="prod.example.com",
        development_host_key_fingerprint=FINGERPRINT,
        production_host_key_fingerprint=FINGERPRINT,
    )

    files = _render(
        service,
        parameters,
        _source_inspection(dockerfiles=()),
        FASTAPI_VPS_POSTGRESQL_V1_2,
    )
    contents = {item.path: item.content for item in files}

    assert ".github/workflows/developers-hub-build.yml" in contents
    assert ".github/workflows/developers-hub-deploy.yml" in contents
    assert contents[".github/workflows/developers-hub-build.yml"].startswith("name: Ownlayer build")
    assert (
        contents[".github/workflows/developers-hub-build.yml"].count(
            '"environment":"developers-hub-build"'
        )
        == 1
    )
    assert (
        contents[".github/workflows/developers-hub-deploy.yml"].count(
            '"environment":"developers-hub-deployment"'
        )
        == 1
    )
    assert any("/var/lib/developers-hub/services/" in item.content for item in files)
    assert any("developers-hub-deploy" in item.content for item in files)


def test_versioned_templates_share_only_byte_identical_assets():
    project_id, repository_id = uuid4(), uuid4()
    service = _service(project_id, repository_id)
    parameters = HostingBlueprintParameters(
        service_id=service.id,
        development_environment_id=uuid4(),
        production_environment_id=uuid4(),
        development_server_id=uuid4(),
        production_server_id=uuid4(),
        development_domain="dev.example.com",
        production_domain="prod.example.com",
        development_host_key_fingerprint=FINGERPRINT,
        production_host_key_fingerprint=FINGERPRINT,
    )
    blueprints = (
        FASTAPI_VPS_POSTGRESQL_V1_0,
        FASTAPI_VPS_POSTGRESQL,
        FASTAPI_VPS_POSTGRESQL_V1_2,
    )
    rendered = {
        blueprint.version: {
            item.path: item.content
            for item in _render(service, parameters, _source_inspection(), blueprint)
        }
        for blueprint in blueprints
    }

    for path in (
        "deployment/scripts/backup-postgres.sh",
        "deployment/scripts/restore-postgres.sh",
    ):
        assert rendered["1.0.0"][path] == rendered["1.1.0"][path]
        assert rendered["1.1.0"][path] == rendered["1.2.0"][path]
    build_path = ".github/workflows/developers-hub-build.yml"
    assert rendered["1.1.0"][build_path] == rendered["1.2.0"][build_path]
    assert rendered["1.0.0"][build_path] != rendered["1.1.0"][build_path]
    deploy_path = ".github/workflows/developers-hub-deploy.yml"
    assert rendered["1.1.0"][deploy_path] != rendered["1.2.0"][deploy_path]
    assert (
        rendered["1.1.0"]["deployment/OPERATIONS.md"]
        != rendered["1.2.0"]["deployment/OPERATIONS.md"]
    )


def test_previous_blueprint_keeps_legacy_paths_for_reproducibility():
    project_id, repository_id = uuid4(), uuid4()
    service = _service(project_id, repository_id)
    parameters = HostingBlueprintParameters(
        service_id=service.id,
        development_environment_id=uuid4(),
        production_environment_id=uuid4(),
        development_server_id=uuid4(),
        production_server_id=uuid4(),
        development_domain="dev.example.com",
        production_domain="prod.example.com",
        development_host_key_fingerprint=FINGERPRINT,
        production_host_key_fingerprint=FINGERPRINT,
    )

    files = _render(service, parameters, _source_inspection(dockerfiles=()))

    assert any(item.path == ".github/workflows/developers-hub-build.yml" for item in files)
    assert any("/var/lib/developers-hub/services/" in item.content for item in files)


def test_blueprint_renderer_preserves_customer_dockerfile_without_generating_replacement():
    project_id, repository_id = uuid4(), uuid4()
    service = _service(project_id, repository_id)
    parameters = HostingBlueprintParameters(
        service_id=service.id,
        development_environment_id=uuid4(),
        production_environment_id=uuid4(),
        development_server_id=uuid4(),
        production_server_id=uuid4(),
        development_domain="dev.example.com",
        production_domain="prod.example.com",
        development_host_key_fingerprint=FINGERPRINT,
        production_host_key_fingerprint=FINGERPRINT,
    )

    files = _render(
        service, parameters, _source_inspection(dockerfiles=("Dockerfile",), module=None)
    )

    assert all(item.path != "Dockerfile" for item in files)


def test_blueprint_renderer_leaves_detected_customer_delivery_files_out_of_the_proposal():
    project_id, repository_id = uuid4(), uuid4()
    service = _service(project_id, repository_id)
    parameters = HostingBlueprintParameters(
        service_id=service.id,
        development_environment_id=uuid4(),
        production_environment_id=uuid4(),
        development_server_id=uuid4(),
        production_server_id=uuid4(),
        development_domain="dev.example.com",
        production_domain="prod.example.com",
        development_host_key_fingerprint=FINGERPRINT,
        production_host_key_fingerprint=FINGERPRINT,
    )

    files = _render(
        service,
        parameters,
        _source_inspection(
            workflows=(".github/workflows/developers-hub-build.yml",),
            deployment_files=("deployment/compose.yaml", "hub.yaml"),
        ),
    )

    paths = {item.path for item in files}
    assert ".github/workflows/developers-hub-build.yml" not in paths
    assert "deployment/compose.yaml" not in paths
    assert "hub.yaml" not in paths


def test_onboarding_accepts_an_immutable_versioned_blueprint_selection():
    onboarding = ProjectOnboarding.start(
        onboarding_id=uuid4(), project_id=uuid4(), organization_id=uuid4()
    )
    parameters = HostingBlueprintParameters(
        service_id=uuid4(),
        development_environment_id=uuid4(),
        production_environment_id=uuid4(),
        development_server_id=uuid4(),
        production_server_id=uuid4(),
        development_domain="dev.example.com",
        production_domain="example.com",
        development_host_key_fingerprint=FINGERPRINT,
        production_host_key_fingerprint=FINGERPRINT,
    )

    selected = onboarding.select_blueprint(blueprint=FASTAPI_VPS_POSTGRESQL, parameters=parameters)

    assert selected.stage is ProjectOnboardingStage.BLUEPRINT_SELECTED
    assert selected.revision == 1
    assert selected.blueprint == FASTAPI_VPS_POSTGRESQL
    assert selected.parameters == parameters
    assert onboarding.stage is ProjectOnboardingStage.DRAFT


def test_blueprint_host_fingerprints_survive_onboarding_persistence_mapping():
    onboarding = ProjectOnboarding.start(
        onboarding_id=uuid4(), project_id=uuid4(), organization_id=uuid4()
    ).select_blueprint(
        blueprint=FASTAPI_VPS_POSTGRESQL,
        parameters=HostingBlueprintParameters(
            service_id=uuid4(),
            development_environment_id=uuid4(),
            production_environment_id=uuid4(),
            development_server_id=uuid4(),
            production_server_id=uuid4(),
            development_domain="dev.example.com",
            production_domain="app.example.com",
            development_host_key_fingerprint=FINGERPRINT,
            production_host_key_fingerprint="SHA256:BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB",
            service_configuration_revision=1,
        ),
    )

    persisted = onboarding_values(onboarding)
    reconstructed = onboarding_from_row(SimpleNamespace(**persisted))

    assert reconstructed == onboarding

    legacy = replace(onboarding, blueprint=FASTAPI_VPS_POSTGRESQL_V1_0)
    reconstructed_legacy = onboarding_from_row(SimpleNamespace(**onboarding_values(legacy)))
    assert reconstructed_legacy == legacy

    current = replace(onboarding, blueprint=FASTAPI_VPS_POSTGRESQL_V1_2)
    reconstructed_current = onboarding_from_row(SimpleNamespace(**onboarding_values(current)))
    assert reconstructed_current == current


def test_verified_production_completion_survives_onboarding_persistence_mapping():
    production_environment_id = uuid4()
    deployment_id = uuid4()
    completed_at = datetime(2026, 12, 14, tzinfo=UTC)
    onboarding = (
        ProjectOnboarding.start(onboarding_id=uuid4(), project_id=uuid4(), organization_id=uuid4())
        .select_blueprint(
            blueprint=FASTAPI_VPS_POSTGRESQL,
            parameters=HostingBlueprintParameters(
                service_id=uuid4(),
                development_environment_id=uuid4(),
                production_environment_id=production_environment_id,
                development_server_id=uuid4(),
                production_server_id=uuid4(),
                development_domain="dev.example.com",
                production_domain="app.example.com",
                development_host_key_fingerprint=FINGERPRINT,
                production_host_key_fingerprint=FINGERPRINT,
                service_configuration_revision=1,
            ),
        )
        .propose_configuration(
            pull_request_number=1,
            branch="developers-hub/config",
            pull_request_url="https://github.com/customer/api/pull/1",
            head_commit_sha="a" * 40,
        )
        .accept_merged_configuration(
            pull_request_number=1,
            branch="developers-hub/config",
            head_commit_sha="b" * 40,
            merged=True,
            approved_review_count=1,
        )
        .begin_delivery_configuration(production_reviewer_ids=(1234,))
        .complete_delivery_configuration()
        .record_production_deployment(
            deployment_id=deployment_id,
            environment_id=production_environment_id,
            completed_at=completed_at,
        )
    )

    persisted = onboarding_values(onboarding)
    reconstructed = onboarding_from_row(SimpleNamespace(**persisted))

    assert reconstructed == onboarding
    assert reconstructed.completion_deployment_id == deployment_id
    assert reconstructed.completed_at == completed_at


def test_onboarding_persists_idempotent_proposal_and_blocks_reselection_while_pending():
    onboarding = ProjectOnboarding.start(
        onboarding_id=uuid4(), project_id=uuid4(), organization_id=uuid4()
    ).select_blueprint(
        blueprint=FASTAPI_VPS_POSTGRESQL,
        parameters=HostingBlueprintParameters(
            service_id=uuid4(),
            development_environment_id=uuid4(),
            production_environment_id=uuid4(),
            development_server_id=uuid4(),
            production_server_id=uuid4(),
            development_domain="dev.example.com",
            production_domain="app.example.com",
            development_host_key_fingerprint=FINGERPRINT,
            production_host_key_fingerprint=FINGERPRINT,
        ),
    )
    branch = "developers-hub/config-0123456789abcdef01234567"
    proposal = onboarding.propose_configuration(
        pull_request_number=12,
        branch=branch,
        pull_request_url="https://github.com/customer/api/pull/12",
        head_commit_sha="a" * 40,
    )

    assert proposal.stage is ProjectOnboardingStage.CONFIGURATION_PROPOSED
    assert proposal.revision == onboarding.revision + 1
    assert (
        proposal.propose_configuration(
            pull_request_number=12,
            branch=branch,
            pull_request_url="https://github.com/customer/api/pull/12",
            head_commit_sha="a" * 40,
        )
        is proposal
    )
    assert (
        proposal.propose_configuration(
            pull_request_number=12,
            branch=branch,
            pull_request_url="https://github.com/customer/api/pull/12",
            head_commit_sha="b" * 40,
        ).revision
        == proposal.revision + 1
    )
    with pytest.raises(DomainError, match="approved and merged"):
        proposal.accept_merged_configuration(
            pull_request_number=12,
            branch=branch,
            head_commit_sha="a" * 40,
            merged=True,
            approved_review_count=0,
        )
    with pytest.raises(DomainError, match="pending"):
        proposal.select_blueprint(
            blueprint=FASTAPI_VPS_POSTGRESQL,
            parameters=HostingBlueprintParameters(
                service_id=uuid4(),
                development_environment_id=uuid4(),
                production_environment_id=uuid4(),
                development_server_id=uuid4(),
                production_server_id=uuid4(),
                development_domain="dev.example.com",
                production_domain="app.example.com",
                development_host_key_fingerprint=FINGERPRINT,
                production_host_key_fingerprint=FINGERPRINT,
            ),
        )


def test_customer_project_creation_persists_initial_onboarding_draft_in_same_use_case():
    organization_id, user_id = uuid4(), uuid4()
    projects, organizations, memberships, resources, onboardings = (AsyncMock() for _ in range(5))
    projects.get_by_name.return_value = None
    projects.count_for_organization.return_value = 0
    organizations.get_for_update.return_value = Organization(organization_id, "sample", NOW)
    onboardings.add.return_value = True
    handler = CreateProjectHandler(
        projects,
        organizations,
        memberships,
        resources,
        onboardings,
        ProjectQuotaConfiguration(),
        AuthenticatedPrincipal(user_id, uuid4()),
    )

    result = asyncio.run(
        handler.execute(CreateProjectCommand(organization_id=organization_id, name="sample"))
    )

    draft = onboardings.add.await_args.args[0]
    assert result.project_id == draft.project_id
    assert draft.organization_id == organization_id
    assert draft.stage is ProjectOnboardingStage.DRAFT
    assert draft.revision == 0


def _verified_server(organization_id, name):
    server = CustomerVps.register(
        server_id=uuid4(),
        organization_id=organization_id,
        name=name,
        hostname=f"{name.casefold().replace(' ', '-')}.example.com",
        port=22,
        username="devops",
        host_key_fingerprint=FINGERPRINT,
        now=NOW,
    )
    inspection = VpsInspection(
        address="8.8.8.8",
        operating_system="Linux",
        distribution="ubuntu",
        os_version="24.04",
        architecture="x86_64",
        cpu_count=4,
        memory_bytes=8 * 1024**3,
        available_storage_bytes=100 * 1024**3,
        docker_version="27.0",
    )
    return server.confirm_verification(inspection=inspection, now=NOW)


def _service(project_id, repository_id):
    specification = DeploymentSpecification(
        service_name="api",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=512 * 1024**2),
        dependencies=(),
        environment=(),
        preview_enabled=False,
        preview_lifetime_hours=None,
        target_id="local",
    )
    return Service(uuid4(), project_id, repository_id, 1, specification)


def _source_inspection(
    *,
    dockerfiles=("Dockerfile",),
    module="main:app",
    manifest="requirements.txt",
    workflows=(),
    deployment_files=(),
):
    return SourceInspection(
        source_revision=SourceRevision("a" * 40),
        archive_sha256="b" * 64,
        expanded_size_bytes=100,
        application_type="fastapi",
        detected_frameworks=("fastapi",),
        dockerfile_paths=dockerfiles,
        dependency_manifest_paths=("requirements.txt", "pyproject.toml"),
        ci_workflow_paths=workflows,
        deployment_configuration_paths=deployment_files,
        warnings=(),
        path_lists_truncated=False,
        manifest_scan_limited=False,
        application_module=module,
        dependency_manifest_path=manifest,
    )


def _render(service, parameters, inspection, blueprint=FASTAPI_VPS_POSTGRESQL):
    context = HostingConfigurationPublicationExecutionContext(
        project_id=service.project_id,
        revision=1,
        blueprint_id=blueprint.id,
        blueprint_version=blueprint.version,
        parameters=HostingBlueprintParametersContext(
            service_id=parameters.service_id,
            development_environment_id=parameters.development_environment_id,
            production_environment_id=parameters.production_environment_id,
            development_server_id=parameters.development_server_id,
            production_server_id=parameters.production_server_id,
            development_domain=parameters.development_domain,
            production_domain=parameters.production_domain,
            development_host_key_fingerprint=parameters.development_host_key_fingerprint,
            production_host_key_fingerprint=parameters.production_host_key_fingerprint,
            service_configuration_revision=service.configuration_revision,
        ),
        service=HostingServiceContext(
            service_id=service.id,
            source_repository_id=service.source_repository_id,
            configuration_revision=service.configuration_revision,
            specification=HostingDeploymentSpecification(
                service_name=service.specification.service_name,
                dockerfile=service.specification.dockerfile,
                build_context=service.specification.build_context,
                port=service.specification.port,
                health_check=HostingHealthCheck(
                    path=service.specification.health_check.path,
                    timeout_seconds=service.specification.health_check.timeout_seconds,
                ),
                dependencies=tuple(
                    HostingDatabaseDependency(kind=item.kind, version=item.version)
                    for item in service.specification.dependencies
                ),
                environment=tuple(
                    HostingRuntimeVariable(
                        name=item.name,
                        public_value=item.public_value,
                        secret_configured=item.secret_reference is not None,
                    )
                    for item in service.specification.environment
                ),
            ),
        ),
        repository_slug="customer/api",
        default_branch="main",
        installation_id=123,
        source_commit_sha=inspection.source_revision.commit_sha,
        source_inspection=SourcePreparationObservation(
            commit_sha=inspection.source_revision.commit_sha,
            archive_sha256=inspection.archive_sha256,
            expanded_size_bytes=inspection.expanded_size_bytes,
            application_type=inspection.application_type,
            detected_frameworks=inspection.detected_frameworks,
            dockerfile_paths=inspection.dockerfile_paths,
            dependency_manifest_paths=inspection.dependency_manifest_paths,
            ci_workflow_paths=inspection.ci_workflow_paths,
            deployment_configuration_paths=inspection.deployment_configuration_paths,
            warnings=inspection.warnings,
            path_lists_truncated=inspection.path_lists_truncated,
            manifest_scan_limited=inspection.manifest_scan_limited,
            application_module=inspection.application_module,
            dependency_manifest_path=inspection.dependency_manifest_path,
        ),
    )
    return FastApiVpsHostingConfigurationRenderer().render(context)


def _selection_fixture():
    project_id, organization_id, connector_id = uuid4(), uuid4(), uuid4()
    project = Project.create(
        project_id=project_id,
        organization_id=organization_id,
        name=ProjectName("sample"),
    )
    development = Environment(
        uuid4(),
        project_id,
        EnvironmentName("development"),
        maximum_lifetime_seconds=None,
        lifetime=EnvironmentLifetime.PERSISTENT,
    )
    production = Environment(
        uuid4(),
        project_id,
        EnvironmentName("production"),
        maximum_lifetime_seconds=None,
        lifetime=EnvironmentLifetime.PERSISTENT,
    )
    project = project.add_environment(development).add_environment(production)
    source_repository_id = uuid4()
    service = _service(project_id, source_repository_id)
    repository = ConnectedRepository(
        id=source_repository_id,
        project_id=project_id,
        connection_id=connector_id,
        provider=SourceControlProvider.GITHUB,
        provider_repository_id="123",
        slug=RepositorySlug("customer/api"),
        web_url="https://github.com/customer/api",
        default_branch="main",
    )
    servers = (
        _verified_server(organization_id, "Development"),
        _verified_server(organization_id, "Production"),
    )
    onboarding = ProjectOnboarding.start(
        onboarding_id=uuid4(), project_id=project_id, organization_id=organization_id
    )
    projects = AsyncMock()
    projects.get.return_value = project
    projects.get_for_update.return_value = project
    services = AsyncMock()
    services.get.return_value = service
    integrations = AsyncMock()
    integrations.get_repository_state.return_value = repository
    integrations.get_repository_provider_context.return_value = RepositoryProviderContext(
        repository_slug=repository.slug.value,
        repository_connected=True,
        connector_connected=True,
        installation_id=456,
    )
    server_repository = AsyncMock()

    async def get_server(*, organization_id, server_id):
        server = next(
            (
                server
                for server in servers
                if server.organization_id == organization_id and server.id == server_id
            ),
            None,
        )
        return None if server is None else (server, b"encrypted", "test-key")

    server_repository.get_for_update.side_effect = get_server
    source_preparation_id = uuid4()
    source_preparations = AsyncMock()
    source_preparations.get.return_value = SimpleNamespace(
        id=source_preparation_id,
        repository_id=source_repository_id,
        status=SourcePreparationStatus.SUCCEEDED,
        result=_source_inspection(),
    )
    onboardings = AsyncMock()
    onboardings.get_for_update.return_value = onboarding
    onboardings.save.return_value = True
    handler = SelectHostingBlueprintHandler(
        onboardings, projects, services, integrations, server_repository, source_preparations
    )
    command = SelectHostingBlueprintCommand(
        project_id=project_id,
        blueprint_id=FASTAPI_VPS_POSTGRESQL_V1_2.id,
        blueprint_version=FASTAPI_VPS_POSTGRESQL_V1_2.version,
        service_id=service.id,
        source_preparation_id=source_preparation_id,
        development_environment_id=development.id,
        production_environment_id=production.id,
        development_server_id=servers[0].id,
        production_server_id=servers[1].id,
        development_domain="dev.example.com",
        production_domain="example.com",
    )
    return handler, command, onboardings, projects, servers


def test_select_blueprint_checks_service_environment_and_verified_server_ownership():
    handler, command, onboardings, projects, servers = _selection_fixture()

    result = asyncio.run(handler.execute(command))

    assert result.project_id == command.project_id
    assert result.stage is ProjectOnboardingStage.BLUEPRINT_SELECTED
    assert result.revision == 1
    assert result.source_preparation_id == command.source_preparation_id
    assert result.source_commit_sha == "a" * 40
    assert result.development_server_id == servers[0].id
    assert result.production_server_id == servers[1].id
    assert onboardings.save.await_args.args[0].parameters.service_configuration_revision == 1
    updated_project = projects.save.await_args.args[0]
    environments = {item.name.value: item for item in updated_project.environments}
    assert environments["development"].customer_server_id == servers[0].id
    assert environments["development"].domain == EnvironmentDomain("dev.example.com")
    assert environments["production"].customer_server_id == servers[1].id
    assert environments["production"].domain == EnvironmentDomain("example.com")
    projects.save.assert_awaited_once()
    onboardings.save.assert_awaited_once()


def test_select_blueprint_requires_customer_input_for_ambiguous_fastapi_entrypoint():
    handler, command, onboardings, _, _ = _selection_fixture()
    handler._source_preparations.get.return_value.result = _source_inspection(
        dockerfiles=(), module=None
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))

    assert failure.value.code == "application_module_required"
    onboardings.save.assert_not_awaited()


def test_select_blueprint_requires_customer_input_for_ambiguous_dependency_manifests():
    handler, command, onboardings, _, _ = _selection_fixture()
    handler._source_preparations.get.return_value.result = _source_inspection(
        dockerfiles=(), manifest=None
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))

    assert failure.value.code == "dependency_manifest_required"
    onboardings.save.assert_not_awaited()


def test_select_blueprint_rejects_reusing_one_server_for_both_environments():
    handler, command, onboardings, _, _ = _selection_fixture()
    command = command.model_copy(update={"production_server_id": command.development_server_id})

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))

    assert failure.value.code == "verified_servers_required"
    onboardings.save.assert_not_awaited()


def test_select_blueprint_rejects_unreviewed_or_unknown_blueprint_versions():
    handler, command, onboardings, _, _ = _selection_fixture()
    command = command.model_copy(update={"blueprint_version": "2.0.0"})

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))

    assert failure.value.code == "hosting_blueprint_not_found"
    onboardings.get_for_update.assert_not_awaited()


def test_configuration_proposal_persists_pending_state_and_outbox_message():
    project_id, organization_id, user_id, connector_id = uuid4(), uuid4(), uuid4(), uuid4()
    project = Project.create(
        project_id=project_id,
        organization_id=organization_id,
        name=ProjectName("sample"),
    )
    repository_id = uuid4()
    repository = ConnectedRepository(
        id=repository_id,
        project_id=project_id,
        connection_id=connector_id,
        provider=SourceControlProvider.GITHUB,
        provider_repository_id="123",
        slug=RepositorySlug("customer/api"),
        web_url="https://github.com/customer/api",
        default_branch="main",
    )
    service = _service(project_id, repository_id)
    source_preparation_id = uuid4()
    onboarding = ProjectOnboarding.start(
        onboarding_id=uuid4(), project_id=project_id, organization_id=organization_id
    ).select_blueprint(
        blueprint=FASTAPI_VPS_POSTGRESQL,
        source_preparation_id=source_preparation_id,
        source_commit_sha="a" * 40,
        parameters=HostingBlueprintParameters(
            service_id=service.id,
            development_environment_id=uuid4(),
            production_environment_id=uuid4(),
            development_server_id=uuid4(),
            production_server_id=uuid4(),
            development_domain="dev.example.com",
            production_domain="app.example.com",
            development_host_key_fingerprint=FINGERPRINT,
            production_host_key_fingerprint=FINGERPRINT,
            service_configuration_revision=service.configuration_revision,
        ),
    )
    onboardings = AsyncMock()
    onboardings.get.return_value = onboarding
    onboardings.get_for_update.return_value = onboarding
    onboardings.save.return_value = True
    projects = AsyncMock()
    projects.get.return_value = project
    services = AsyncMock()
    services.get.return_value = service
    integrations = AsyncMock()
    integrations.get_repository_state.return_value = repository
    integrations.get_repository_provider_context.return_value = RepositoryProviderContext(
        repository_slug=repository.slug.value,
        repository_connected=True,
        connector_connected=True,
        installation_id=456,
    )
    integrations.get_source_control_connection.return_value = SourceControlConnection(
        connector_id,
        project_id,
        SourceControlProvider.GITHUB,
        "customer",
        user_id,
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    integrations.get_installation.return_value = GitHubInstallation(installation_id=456)
    source_preparations = AsyncMock()
    source_preparations.get.return_value = SimpleNamespace(
        repository_id=repository_id,
        status=SourcePreparationStatus.SUCCEEDED,
        result=_source_inspection(),
    )

    outbox = AsyncMock()
    handler = ProposeHostingConfigurationHandler(
        onboardings, projects, services, integrations, source_preparations, outbox
    )
    command = ProposeHostingConfigurationCommand(project_id=project_id)
    result = asyncio.run(handler.execute(command))

    assert result.project_id == project_id
    assert result.stage is ProjectOnboardingStage.CONFIGURATION_PUBLISHING
    assert result.revision == onboarding.revision + 1
    assert result.pull_request_number is None
    outbox.schedule.assert_awaited_once_with(
        publish_hosting_configuration(project_id, result.revision)
    )
    saved = onboardings.save.await_args.args[0]
    assert saved.stage is ProjectOnboardingStage.CONFIGURATION_PUBLISHING


def test_merged_configuration_is_accepted_only_after_a_current_head_approval():
    project_id, organization_id, user_id, connector_id = uuid4(), uuid4(), uuid4(), uuid4()
    repository_id = uuid4()
    repository = ConnectedRepository(
        id=repository_id,
        project_id=project_id,
        connection_id=connector_id,
        provider=SourceControlProvider.GITHUB,
        provider_repository_id="123",
        slug=RepositorySlug("customer/api"),
        web_url="https://github.com/customer/api",
        default_branch="main",
    )
    service = _service(project_id, repository_id)
    selected = ProjectOnboarding.start(
        onboarding_id=uuid4(), project_id=project_id, organization_id=organization_id
    ).select_blueprint(
        blueprint=FASTAPI_VPS_POSTGRESQL,
        parameters=HostingBlueprintParameters(
            service_id=service.id,
            development_environment_id=uuid4(),
            production_environment_id=uuid4(),
            development_server_id=uuid4(),
            production_server_id=uuid4(),
            development_domain="dev.example.com",
            production_domain="app.example.com",
            development_host_key_fingerprint=FINGERPRINT,
            production_host_key_fingerprint=FINGERPRINT,
        ),
    )
    branch = "developers-hub/config-0123456789abcdef01234567"
    proposal = selected.propose_configuration(
        pull_request_number=17,
        branch=branch,
        pull_request_url="https://github.com/customer/api/pull/17",
        head_commit_sha="a" * 40,
    )
    onboardings = AsyncMock()
    onboardings.get.return_value = proposal
    onboardings.get_for_update.return_value = proposal
    onboardings.save.return_value = True
    services = AsyncMock()
    services.get.return_value = service
    integrations = AsyncMock()
    integrations.get_repository_state.return_value = repository
    integrations.get_repository_provider_context.return_value = RepositoryProviderContext(
        repository_slug=repository.slug.value,
        repository_connected=True,
        connector_connected=True,
        installation_id=456,
    )
    integrations.get_source_control_connection.return_value = SourceControlConnection(
        connector_id,
        project_id,
        SourceControlProvider.GITHUB,
        "customer",
        user_id,
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    integrations.get_installation.return_value = GitHubInstallation(installation_id=456)
    github = AsyncMock()
    github.get_pull_request_review_status.return_value = GitHubPullRequestReviewStatus(
        number=17,
        state="closed",
        merged=True,
        base_branch="main",
        head_branch=branch,
        head_commit_sha="b" * 40,
        approved_review_count=1,
        web_url="https://github.com/customer/api/pull/17",
        updated_at=NOW,
    )
    integrations.get_repository_provider_context.return_value = RepositoryProviderContext(
        repository_slug=repository.slug.value,
        repository_connected=True,
        connector_connected=True,
        installation_id=456,
    )
    handler = AcceptMergedConfigurationHandler(
        onboardings, services, integrations, integrations, github
    )
    command = AcceptMergedConfigurationCommand(project_id=project_id)
    result = asyncio.run(handler.execute(command))

    assert result.stage is ProjectOnboardingStage.CONFIGURATION_ACCEPTED
    assert result.revision == proposal.revision + 1
    assert result.accepted_head_commit_sha == "b" * 40
    assert onboardings.save.await_args.args[0].configuration_head_commit_sha == "b" * 40


def test_project_onboarding_reports_existing_durable_server_configuration_operations():
    organization_id, project_id = uuid4(), uuid4()
    parameters = HostingBlueprintParameters(
        service_id=uuid4(),
        development_environment_id=uuid4(),
        production_environment_id=uuid4(),
        development_server_id=uuid4(),
        production_server_id=uuid4(),
        development_domain="dev.example.com",
        production_domain="app.example.com",
        development_host_key_fingerprint=FINGERPRINT,
        production_host_key_fingerprint=FINGERPRINT,
    )
    onboarding = ProjectOnboarding.start(
        onboarding_id=uuid4(), project_id=project_id, organization_id=organization_id
    ).select_blueprint(blueprint=FASTAPI_VPS_POSTGRESQL, parameters=parameters)
    development_operation = ServerConfigurationOperation.request(
        operation_id=uuid4(),
        organization_id=organization_id,
        server_id=parameters.development_server_id,
        expected_server_version=1,
        now=NOW,
    )
    onboardings = AsyncMock()
    onboardings.get.return_value = onboarding
    configurations = AsyncMock()
    configurations.get_latest.side_effect = [development_operation, None]
    handler = GetProjectOnboardingHandler(onboardings, configurations)

    result = asyncio.run(handler.execute(GetProjectOnboardingQuery(project_id=project_id)))

    assert result.development_server_configuration_operation_id == development_operation.id
    assert result.development_server_configuration_status is ServerConfigurationStatus.PENDING
    assert result.production_server_configuration_operation_id is None
    assert result.production_server_configuration_status is None
