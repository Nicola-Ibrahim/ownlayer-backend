"""Minimal settings for the isolated customer infrastructure worker."""

import os
from pathlib import Path

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class InfrastructureWorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BACKEND_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    customer_server_credential_key: SecretStr | None = Field(default=None, repr=False)
    customer_server_credential_key_id: str | None = Field(
        default=None, min_length=1, max_length=100
    )
    customer_server_execution_enabled: bool = False
    terraform_execution_enabled: bool = False
    terraform_binary_path: Path = Path("/usr/local/bin/terraform")
    terraform_blueprint_path: Path = Path("/app/worker/templates/terraform/aws-customer-vps/1.0.0")
    customer_vps_playbook_path: Path = Path(
        "/app/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml"
    )

    @model_validator(mode="after")
    def valid_configuration(self) -> "InfrastructureWorkerSettings":
        if (self.customer_server_credential_key is None) != (
            self.customer_server_credential_key_id is None
        ):
            raise ValueError(
                "Customer server credential key and key ID must be configured together"
            )
        key_id = self.customer_server_credential_key_id
        if key_id is not None and not all(char.isalnum() or char in "._:-" for char in key_id):
            raise ValueError("Customer server credential key ID is invalid")
        if self.customer_server_execution_enabled and (
            self.customer_server_credential_key is None or key_id is None
        ):
            raise ValueError(
                "Enabled customer server execution requires the credential key and key ID"
            )
        if self.terraform_execution_enabled and (
            not self.terraform_binary_path.is_file()
            or not os.access(self.terraform_binary_path, os.X_OK)
            or not self.terraform_blueprint_path.is_dir()
            or not (self.terraform_blueprint_path / "main.tf").is_file()
            or not (self.terraform_blueprint_path / ".terraform.lock.hcl").is_file()
        ):
            raise ValueError("Enabled customer Terraform execution requires the pinned runtime")
        return self
