# Ownlayer platform deployment assets

This directory contains deployment and operations configuration for Ownlayer itself. Customer
Terraform and Ansible assets are versioned separately under `worker/src/worker/templates/`.

The legacy single-host EC2 Terraform root is transitional and has not been live-verified. No CI or
release workflow applies it. For the current local, transitional, and proposed AWS runtime views,
see [deployment architecture](../docs/infrastructure/deployment.md). For customer provisioning,
see [provisioning](../docs/infrastructure/provisioning.md).

Terraform applies require an operator-reviewed, account-specific plan and explicit approval. Keep
state, plan files, backend configuration, and real variable files private; do not commit them.
