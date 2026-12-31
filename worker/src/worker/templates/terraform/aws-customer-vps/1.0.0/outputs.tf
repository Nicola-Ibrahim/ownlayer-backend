output "vpc_id" {
  value = aws_vpc.customer.id
}

output "instance_id" {
  value = aws_instance.application.id
}

output "public_ip" {
  value = aws_instance.application.public_ip
}

output "database_endpoint" {
  value = aws_db_instance.customer.address
}

output "database_secret_arn" {
  value = aws_secretsmanager_secret.database.arn
}
