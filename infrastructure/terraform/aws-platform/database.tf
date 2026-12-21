resource "aws_db_subnet_group" "platform" {
  count      = var.enable_managed_services ? 1 : 0
  name       = "${var.name_prefix}-postgres"
  subnet_ids = [for subnet in aws_subnet.managed_services_private : subnet.id]
  tags       = merge(local.common_tags, { Name = "${var.name_prefix}-postgres" })
}

resource "aws_db_instance" "platform" {
  count = var.enable_managed_services ? 1 : 0

  identifier                      = "${var.name_prefix}-postgres"
  engine                          = "postgres"
  engine_version                  = var.managed_database_engine_version
  instance_class                  = var.managed_database_instance_class
  allocated_storage               = var.managed_database_storage_gib
  max_allocated_storage           = var.managed_database_storage_gib * 2
  storage_type                    = "gp3"
  storage_encrypted               = true
  db_name                         = var.managed_database_name
  username                        = var.managed_database_username
  manage_master_user_password     = true
  db_subnet_group_name            = aws_db_subnet_group.platform[0].name
  vpc_security_group_ids          = [aws_security_group.managed_database[0].id]
  publicly_accessible             = false
  backup_retention_period         = var.managed_database_backup_retention_days
  backup_window                   = "02:00-03:00"
  maintenance_window              = "sun:03:00-sun:04:00"
  auto_minor_version_upgrade      = true
  apply_immediately               = false
  deletion_protection             = true
  skip_final_snapshot             = false
  final_snapshot_identifier       = "${var.name_prefix}-postgres-final"
  copy_tags_to_snapshot           = true
  enabled_cloudwatch_logs_exports = ["postgresql", "upgrade"]

  tags = merge(local.common_tags, { Name = "${var.name_prefix}-postgres" })

  depends_on = [
    aws_cloudwatch_log_group.postgresql,
    aws_cloudwatch_log_group.postgresql_upgrade
  ]
}
