resource "aws_cloudwatch_log_group" "host" {
  name              = "/aws/ownlayer/${var.name_prefix}/host"
  retention_in_days = 30
  tags              = local.common_tags
}

resource "aws_cloudwatch_log_group" "postgresql" {
  name              = "/aws/rds/instance/${var.name_prefix}-postgres/postgresql"
  retention_in_days = 30
  tags              = local.common_tags
}

resource "aws_cloudwatch_log_group" "postgresql_upgrade" {
  name              = "/aws/rds/instance/${var.name_prefix}-postgres/upgrade"
  retention_in_days = 30
  tags              = local.common_tags
}

resource "aws_cloudwatch_log_group" "redis_slow_log" {
  name              = "/aws/elasticache/${var.name_prefix}-broker/slow-log"
  retention_in_days = 30
  tags              = local.common_tags
}

resource "aws_ssm_parameter" "host_monitoring" {
  name        = "AmazonCloudWatch-${var.name_prefix}-host"
  description = "Non-secret CloudWatch Agent configuration for the Ownlayer staging host."
  type        = "String"
  value = jsonencode({
    agent = {
      metrics_collection_interval = 60
      run_as_user                 = "root"
    }
    metrics = {
      namespace = "Ownlayer/Host"
      append_dimensions = {
        InstanceId = "$${aws:InstanceId}"
      }
      metrics_collected = {
        mem  = { measurement = ["mem_used_percent"] }
        disk = { measurement = ["used_percent"], resources = ["/"] }
      }
    }
    logs = {
      logs_collected = {
        files = {
          collect_list = [
            {
              file_path       = "/srv/devops-hub-data/docker/containers/*/*-json.log"
              log_group_name  = aws_cloudwatch_log_group.host.name
              log_stream_name = "{instance_id}/docker"
            },
            {
              file_path       = "/var/log/syslog"
              log_group_name  = aws_cloudwatch_log_group.host.name
              log_stream_name = "{instance_id}/syslog"
            }
          ]
        }
      }
    }
  })
  tags = local.common_tags
}

resource "aws_ssm_association" "install_cloudwatch_agent" {
  name             = "AWS-ConfigureAWSPackage"
  association_name = "${var.name_prefix}-install-cloudwatch-agent"

  targets {
    key    = "InstanceIds"
    values = [aws_instance.platform.id]
  }

  parameters = {
    action  = "Install"
    name    = "AmazonCloudWatchAgent"
    version = var.cloudwatch_agent_version
  }

  schedule_expression = "rate(1 day)"
}

resource "aws_ssm_association" "configure_cloudwatch_agent" {
  name             = "AmazonCloudWatch-ManageAgent"
  association_name = "${var.name_prefix}-configure-cloudwatch-agent"

  targets {
    key    = "InstanceIds"
    values = [aws_instance.platform.id]
  }

  parameters = {
    action                        = "configure"
    mode                          = "ec2"
    optionalConfigurationSource   = "ssm"
    optionalConfigurationLocation = aws_ssm_parameter.host_monitoring.name
    optionalRestart               = "yes"
  }

  schedule_expression = "rate(1 hour)"
  depends_on          = [aws_ssm_association.install_cloudwatch_agent]
}

resource "aws_cloudwatch_metric_alarm" "host_cpu" {
  alarm_name          = "${var.name_prefix}-host-cpu-high"
  alarm_description   = "The platform Docker host CPU has remained above 80 percent."
  namespace           = "AWS/EC2"
  metric_name         = "CPUUtilization"
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  datapoints_to_alarm = 2
  threshold           = 80
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  dimensions          = { InstanceId = aws_instance.platform.id }
  alarm_actions       = var.alarm_sns_topic_arn == null ? [] : [var.alarm_sns_topic_arn]
  ok_actions          = var.alarm_sns_topic_arn == null ? [] : [var.alarm_sns_topic_arn]
  tags                = local.common_tags
}

resource "aws_cloudwatch_metric_alarm" "host_status" {
  alarm_name          = "${var.name_prefix}-host-status-check-failed"
  alarm_description   = "The platform EC2 instance is failing a system or instance status check."
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed"
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 2
  datapoints_to_alarm = 2
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  dimensions          = { InstanceId = aws_instance.platform.id }
  alarm_actions       = var.alarm_sns_topic_arn == null ? [] : [var.alarm_sns_topic_arn]
  ok_actions          = var.alarm_sns_topic_arn == null ? [] : [var.alarm_sns_topic_arn]
  tags                = local.common_tags
}

resource "aws_cloudwatch_metric_alarm" "database_cpu" {
  count = var.enable_managed_services ? 1 : 0

  alarm_name          = "${var.name_prefix}-postgres-cpu-high"
  alarm_description   = "The managed PostgreSQL instance CPU has remained above 80 percent."
  namespace           = "AWS/RDS"
  metric_name         = "CPUUtilization"
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  datapoints_to_alarm = 2
  threshold           = 80
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  dimensions          = { DBInstanceIdentifier = aws_db_instance.platform[0].identifier }
  alarm_actions       = var.alarm_sns_topic_arn == null ? [] : [var.alarm_sns_topic_arn]
  ok_actions          = var.alarm_sns_topic_arn == null ? [] : [var.alarm_sns_topic_arn]
  tags                = local.common_tags
}

resource "aws_cloudwatch_metric_alarm" "redis_cpu" {
  count = var.enable_managed_services ? 1 : 0

  alarm_name          = "${var.name_prefix}-redis-engine-cpu-high"
  alarm_description   = "A managed Redis node CPU has remained above 80 percent."
  namespace           = "AWS/ElastiCache"
  metric_name         = "EngineCPUUtilization"
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  datapoints_to_alarm = 2
  threshold           = 80
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  dimensions = {
    ReplicationGroupId = aws_elasticache_replication_group.platform[0].id
    Role               = "Primary"
  }
  alarm_actions = var.alarm_sns_topic_arn == null ? [] : [var.alarm_sns_topic_arn]
  ok_actions    = var.alarm_sns_topic_arn == null ? [] : [var.alarm_sns_topic_arn]
  tags          = local.common_tags
}
