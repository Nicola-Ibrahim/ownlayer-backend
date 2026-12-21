output "aws_region" {
  description = "Region used by the release workflows."
  value       = var.aws_region
}

output "aws_account_id" {
  description = "Account component for the image workflow configuration."
  value       = data.aws_caller_identity.current.account_id
}

output "instance_id" {
  description = "SSM target ID for the deploy workflow."
  value       = aws_instance.platform.id
}

output "docker_data_volume_id" {
  description = "Encrypted EBS volume storing Docker's persistent data root."
  value       = aws_ebs_volume.platform_data.id
}

output "public_ip" {
  description = "Host public IP; only ports 80/443 and configured SSH CIDRs are admitted."
  value       = aws_instance.platform.public_ip
}

output "ecr_repository_url" {
  description = "Immutable-tag ECR repository used by image release workflow."
  value       = aws_ecr_repository.platform.repository_url
}

output "backup_bucket_name" {
  description = "Private bucket for age-encrypted control-plane backup artifacts."
  value       = aws_s3_bucket.platform_backups.bucket
}

output "github_publish_role_arn" {
  description = "GitHub OIDC role for pushes from main."
  value       = aws_iam_role.github_image_publisher.arn
}

output "github_deploy_role_arn" {
  description = "GitHub OIDC role available only to the production environment."
  value       = aws_iam_role.github_deployer.arn
}

output "managed_services_enabled" {
  description = "Whether private RDS PostgreSQL and ElastiCache Redis resources were requested."
  value       = var.enable_managed_services
}

output "managed_database_address" {
  description = "Private RDS hostname. Set DATABASE_URL in Doppler with sslmode=verify-full."
  value       = try(aws_db_instance.platform[0].address, null)
}

output "managed_database_port" {
  description = "Private RDS PostgreSQL port."
  value       = try(aws_db_instance.platform[0].port, null)
}

output "managed_database_name" {
  description = "Database name for the optional platform RDS instance."
  value       = var.enable_managed_services ? var.managed_database_name : null
}

output "managed_database_username" {
  description = "Master username; the password is retained by RDS in Secrets Manager."
  value       = var.enable_managed_services ? var.managed_database_username : null
}

output "managed_database_master_secret_arn" {
  description = "Secrets Manager ARN containing the RDS-managed master password."
  value       = try(aws_db_instance.platform[0].master_user_secret[0].secret_arn, null)
}

output "managed_database_url_template" {
  description = "Non-secret database URL template. Insert the password from the RDS-managed Secrets Manager value in Doppler; preserve TLS verification settings."
  value = try(
    "postgresql+psycopg://${aws_db_instance.platform[0].username}@${aws_db_instance.platform[0].address}:${aws_db_instance.platform[0].port}/${aws_db_instance.platform[0].db_name}?sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca-certificates.crt",
    null
  )
}

output "managed_redis_url" {
  description = "Private TLS Redis URL for TASKIQ_REDIS_URL."
  value       = try("rediss://${aws_elasticache_replication_group.platform[0].primary_endpoint_address}:${aws_elasticache_replication_group.platform[0].port}/0", null)
}

output "host_cloudwatch_log_group" {
  description = "Log group receiving host syslog and Docker container logs."
  value       = aws_cloudwatch_log_group.host.name
}

