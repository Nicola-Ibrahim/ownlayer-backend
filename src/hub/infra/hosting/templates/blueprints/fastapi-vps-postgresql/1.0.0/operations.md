# Production operations

## First deployment

Before the first release, create each environment directory on its customer VPS and prepare
`/var/lib/developers-hub/services/@@SERVICE_ID@@/development/.env` and
`/var/lib/developers-hub/services/@@SERVICE_ID@@/production/.env` from the generated
`.env.example`. Set
separate database credentials and all required runtime values for each environment, then set
the files to mode `0600`. Never commit these files. The generated GitHub Actions workflow
copies the example for reference but deliberately does not overwrite customer-managed `.env`
files. It uses GitHub environment secrets only for the verified SSH connection. Production
dispatch waits for the configured GitHub environment reviewers.

Hub's `GET /api/v1/projects/{project_id}/services` response lists the last health-verified active
deployment for each environment. Use the project/repository managed-deployment list and detail
endpoints for the deployment history, failure state, and public endpoint. A failed candidate does
not replace the active-release record.

Each release deploys the immutable GHCR digest. If Compose or the public HTTPS health check
fails, the workflow attempts to restore the previous digest and records the candidate as failed.
The service may be briefly unavailable during the replacement and rollback.

## Database migrations and rollback

The generated release workflow rolls back the application image only. It does not reverse an
Alembic migration or restore a database backup. Run schema changes from the candidate image
before starting the application, and stop the release if migration fails. For example, when the
image provides an Alembic CLI and the production Compose service is named `application`, run this
over the verified SSH connection before `docker compose up`:

```sh
docker compose -f compose.yaml -f compose.production.yaml run --rm application alembic upgrade head
```

Keep every schema change compatible with both the currently active and candidate image until the
candidate passes its health check.
Take and verify a backup before destructive schema changes. Database restoration is a separate,
explicitly confirmed operation; do not treat image rollback as database rollback.

## Continue without Developers-Hub

Both GitHub Actions workflows are customer-owned and do not call Hub. Before disconnecting Hub,
retain the accepted service configuration, configuration commit and digest, environment IDs,
and the current image digest. Replace the authorized key for the `developers-hub-deploy`
account with a customer-owned SSH public key; do not leave the Hub public key installed. Put
the matching unencrypted private key in each GitHub environment as `DEPLOY_SSH_PRIVATE_KEY`;
the workflow cannot unlock passphrase-protected keys. For example, generate a dedicated key
with `ssh-keygen -t ed25519 -N '' -f ./customer-deploy-key`, install its `.pub` file for the
deployment account, and store the private file only in GitHub's protected environment secrets.
Set the other `DEPLOY_SSH_*` and `DEPLOYMENT_ENDPOINT_URL` secrets
to the customer VPS values, confirm repository access to its GHCR package, and keep production
environment reviewers enabled. Then disconnect Hub delivery to remove Hub-managed copies of
the secrets and disconnect server management to erase Hub's encrypted SSH credentials. Neither
action stops or deletes the service.

To release independently, run **Developers-Hub build** from GitHub Actions with the desired
source commit, retained build configuration digest, and target architecture. Enter fresh UUIDs
for `operation_id` and `build_id`; after handover they are correlation values used only in GitHub
Deployment records. Copy the immutable image digest from the GitHub Actions run summary. Then run
**Developers-Hub deploy** with fresh `operation_id` and `deployment_id` UUIDs, the same `build_id`,
source commit, image digest, accepted configuration commit and digest, and environment ID/name.
The workflow deploys that digest, checks HTTPS health, and attempts to restore the previous image
if the candidate is unhealthy.

## PostgreSQL backups

Run the selected environment's backup script from any directory on the VPS (replace
`@@SERVICE_ID@@` with the generated service ID and `production` with `development` when needed):

```bash
service_root=/var/lib/developers-hub/services/@@SERVICE_ID@@/production
bash "$service_root/deployment/scripts/backup-postgres.sh"
```

The script selects the Compose overlay from its environment directory and writes a PostgreSQL
custom-format dump under that environment's `deployment/backups/` directory (or to the directory
passed as its first argument). It creates the directory with mode `0700` and the
backup file and SHA-256 checksum sidecar with mode `0600`. The script validates the custom-format
archive before reporting success. Keep both files together outside the application repository,
encrypt and copy them to customer-controlled off-site storage, and define retention there.

## Scheduled backups

The deployment workflow installs a persistent systemd user timer for the selected environment.
Production runs daily near 02:00 and development near 03:00 local server time, with up to 15
minutes of randomized delay. Missed runs are started after the deployment user's systemd manager
returns. The timer runs under the rootless deployment account and writes dumps and checksums to
that environment's `deployment/backups` directory. Inspect timers and recent results with:

```bash
systemctl --user list-timers 'developers-hub-backup-*'
journalctl --user -u developers-hub-backup-@@SERVICE_ID@@-production.service
journalctl --user -u developers-hub-backup-@@SERVICE_ID@@-development.service
```

The blueprint does not encrypt, transfer, expire, or alert on local backups. They accumulate on
the VPS until the customer configures storage and retention. Copy both each dump and its checksum
to customer-controlled off-site storage, encrypt them there, define retention, and alert on
failed or missing backups. Test restoration periodically on a separate database before relying
on the backups.

## Restore

Take and verify a fresh backup before restoring. If a matching `.sha256` sidecar is present, the
restore script checks it, then validates the PostgreSQL archive before stopping application
traffic. Restore requires the exact confirmation text shown by the script:

```bash
service_root=/var/lib/developers-hub/services/@@SERVICE_ID@@/production
bash "$service_root/deployment/scripts/restore-postgres.sh" \
  /secure/path/postgres-backup.dump
```

The script selects the Compose overlay from its environment directory and requires the matching
`RESTORE PRODUCTION DATABASE` or `RESTORE DEVELOPMENT DATABASE` confirmation. It stops the
application and HTTPS proxy before restoring in a single PostgreSQL transaction. It starts them
again only after `pg_restore` succeeds; on failure, leave traffic
closed and investigate the database before restarting the services. Restore is destructive
and should first be rehearsed against a separate, disposable database. Verify application and
database health after the restore. Developers-Hub does not automatically restore customer data.
