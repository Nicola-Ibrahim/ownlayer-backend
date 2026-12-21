data "aws_availability_zones" "available" {
  state = "available"
}

data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720109477"]

  filter {
    name   = "name"
    values = [local.ami_name_filter]
  }

  filter {
    name   = "architecture"
    values = [local.ami_architecture]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

locals {
  stack_suffix     = substr(replace(var.stack_id, "-", ""), 0, 10)
  resource_prefix  = "dh-${var.stack_name}-${local.stack_suffix}"
  ami_architecture = startswith(var.instance_type, "t4g.") ? "arm64" : "x86_64"
  ami_name_filter  = local.ami_architecture == "arm64" ? "ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-arm64-server-*" : "ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"
  common_tags = {
    ManagedBy       = "Developers-Hub"
    HubStackId      = var.stack_id
    HubBlueprint    = "aws-fastapi-vps-postgresql-1.0.0"
    CustomerService = var.stack_name
  }
}

resource "aws_vpc" "customer" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = merge(local.common_tags, { Name = "${local.resource_prefix}-vpc" })
}

resource "aws_internet_gateway" "customer" {
  vpc_id = aws_vpc.customer.id
  tags   = merge(local.common_tags, { Name = "${local.resource_prefix}-igw" })
}

resource "aws_subnet" "public" {
  vpc_id                  = aws_vpc.customer.id
  cidr_block              = cidrsubnet(var.vpc_cidr, 4, 0)
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = true
  tags                    = merge(local.common_tags, { Name = "${local.resource_prefix}-public" })
}

resource "aws_subnet" "database" {
  count                   = 2
  vpc_id                  = aws_vpc.customer.id
  cidr_block              = cidrsubnet(var.vpc_cidr, 4, count.index + 1)
  availability_zone       = data.aws_availability_zones.available.names[count.index]
  map_public_ip_on_launch = false
  tags                    = merge(local.common_tags, { Name = "${local.resource_prefix}-database-${count.index + 1}" })
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.customer.id
  tags   = merge(local.common_tags, { Name = "${local.resource_prefix}-public" })
}

resource "aws_route" "internet" {
  route_table_id         = aws_route_table.public.id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.customer.id
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

resource "aws_security_group" "application" {
  name        = "${local.resource_prefix}-application"
  description = "Public HTTP/HTTPS and customer-restricted SSH; no public database ingress."
  vpc_id      = aws_vpc.customer.id
  tags        = local.common_tags

  ingress {
    description = "HTTP for ACME validation and HTTPS redirect."
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    description = "Public HTTPS application ingress."
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    description = "SSH only from the customer's approved management network."
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.management_cidr]
  }

  egress {
    description = "Outbound image, package and HTTPS connections."
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "database" {
  name        = "${local.resource_prefix}-database"
  description = "Private PostgreSQL ingress from the owned application server only."
  vpc_id      = aws_vpc.customer.id
  tags        = local.common_tags

  ingress {
    description     = "PostgreSQL from the customer application instance."
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.application.id]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_key_pair" "customer" {
  key_name   = "${local.resource_prefix}-management"
  public_key = var.ssh_public_key
  tags       = local.common_tags
}

resource "aws_instance" "application" {
  ami                         = data.aws_ami.ubuntu.id
  instance_type               = var.instance_type
  subnet_id                   = aws_subnet.public.id
  vpc_security_group_ids      = [aws_security_group.application.id]
  key_name                    = aws_key_pair.customer.key_name
  associate_public_ip_address = true
  monitoring                  = true
  user_data                   = ""
  user_data_replace_on_change = false
  tags                        = merge(local.common_tags, { Name = "${local.resource_prefix}-application" })

  root_block_device {
    encrypted             = true
    volume_type           = "gp3"
    volume_size           = 60
    delete_on_termination = true
  }

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
}

resource "aws_db_subnet_group" "customer" {
  name       = "${local.resource_prefix}-database"
  subnet_ids = aws_subnet.database[*].id
  tags       = local.common_tags
}

resource "random_password" "database" {
  length      = 48
  special     = false
  min_special = 0
}

resource "aws_secretsmanager_secret" "database" {
  name                    = "${local.resource_prefix}/postgres"
  description             = "Customer PostgreSQL runtime credentials for ${var.stack_name}."
  recovery_window_in_days = 7
  tags                    = local.common_tags

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_secretsmanager_secret_version" "database" {
  secret_id = aws_secretsmanager_secret.database.id
  secret_string = jsonencode({
    host     = aws_db_instance.customer.address
    port     = aws_db_instance.customer.port
    database = aws_db_instance.customer.db_name
    username = aws_db_instance.customer.username
    password = random_password.database.result
  })
}

resource "aws_db_instance" "customer" {
  identifier                      = "${local.resource_prefix}-postgres"
  engine                          = "postgres"
  engine_version                  = "16.6"
  instance_class                  = "db.t4g.micro"
  allocated_storage               = var.database_storage_gib
  max_allocated_storage           = min(var.database_storage_gib * 2, 2000)
  storage_type                    = "gp3"
  storage_encrypted               = true
  db_name                         = "developershub"
  username                        = "devhub"
  password                        = random_password.database.result
  db_subnet_group_name            = aws_db_subnet_group.customer.name
  vpc_security_group_ids          = [aws_security_group.database.id]
  publicly_accessible             = false
  multi_az                        = false
  backup_retention_period         = 7
  backup_window                   = "02:00-03:00"
  maintenance_window              = "sun:03:00-sun:04:00"
  deletion_protection             = true
  skip_final_snapshot             = false
  copy_tags_to_snapshot           = true
  auto_minor_version_upgrade      = true
  apply_immediately               = false
  enabled_cloudwatch_logs_exports = ["postgresql", "upgrade"]
  tags                            = merge(local.common_tags, { Name = "${local.resource_prefix}-postgres" })

  lifecycle {
    prevent_destroy = true
  }
}
