resource "aws_elasticache_subnet_group" "platform" {
  count      = var.enable_managed_services ? 1 : 0
  name       = "${var.name_prefix}-redis"
  subnet_ids = [for subnet in aws_subnet.managed_services_private : subnet.id]
  tags       = merge(local.common_tags, { Name = "${var.name_prefix}-redis" })
}

resource "aws_elasticache_replication_group" "platform" {
  count = var.enable_managed_services ? 1 : 0

  replication_group_id       = "${var.name_prefix}-broker"
  description                = "Private Redis Streams broker for Ownlayer staging."
  engine                     = "redis"
  engine_version             = var.managed_redis_version
  node_type                  = var.managed_redis_node_type
  port                       = 6379
  parameter_group_name       = "default.redis7"
  num_cache_clusters         = 2
  automatic_failover_enabled = true
  multi_az_enabled           = true
  subnet_group_name          = aws_elasticache_subnet_group.platform[0].name
  security_group_ids         = [aws_security_group.managed_redis[0].id]
  at_rest_encryption_enabled = true
  transit_encryption_enabled = true
  apply_immediately          = false
  snapshot_retention_limit   = 7
  snapshot_window            = "04:00-05:00"
  maintenance_window         = "sun:05:00-sun:06:00"

  log_delivery_configuration {
    destination      = aws_cloudwatch_log_group.redis_slow_log.name
    destination_type = "cloudwatch-logs"
    log_format       = "json"
    log_type         = "slow-log"
  }

  tags = merge(local.common_tags, { Name = "${var.name_prefix}-broker" })
}
