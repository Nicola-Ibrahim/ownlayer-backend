data "aws_availability_zones" "available" {
  state = "available"
}

resource "aws_vpc" "platform" {
  cidr_block           = "10.42.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = merge(local.common_tags, { Name = "${var.name_prefix}-vpc" })
}

resource "aws_internet_gateway" "platform" {
  vpc_id = aws_vpc.platform.id
  tags   = merge(local.common_tags, { Name = "${var.name_prefix}-igw" })
}

resource "aws_subnet" "platform" {
  vpc_id                  = aws_vpc.platform.id
  cidr_block              = "10.42.1.0/24"
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = true
  tags                    = merge(local.common_tags, { Name = "${var.name_prefix}-public" })
}

resource "aws_route_table" "platform" {
  vpc_id = aws_vpc.platform.id
  tags   = merge(local.common_tags, { Name = "${var.name_prefix}-public" })
}

resource "aws_route" "internet" {
  route_table_id         = aws_route_table.platform.id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.platform.id
}

resource "aws_route_table_association" "platform" {
  subnet_id      = aws_subnet.platform.id
  route_table_id = aws_route_table.platform.id
}

resource "aws_security_group" "platform" {
  name        = "${var.name_prefix}-host"
  description = "HTTPS/HTTP ingress; optional restricted SSH. No database ingress."
  vpc_id      = aws_vpc.platform.id
  tags        = local.common_tags

  ingress {
    description = "HTTPS through Nginx"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    description = "HTTP ACME challenge and redirect only"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  dynamic "ingress" {
    for_each = var.ssh_ingress_cidrs
    content {
      description = "SSH only from operator-approved network"
      from_port   = 22
      to_port     = 22
      protocol    = "tcp"
      cidr_blocks = [ingress.value]
    }
  }

  egress {
    description = "Outbound package, image, SSM and certificate connections"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_subnet" "managed_services_private" {
  for_each = var.enable_managed_services ? {
    primary = {
      availability_zone = data.aws_availability_zones.available.names[0]
      cidr_block        = "10.42.10.0/24"
    }
    secondary = {
      availability_zone = data.aws_availability_zones.available.names[1]
      cidr_block        = "10.42.11.0/24"
    }
  } : {}

  vpc_id                  = aws_vpc.platform.id
  cidr_block              = each.value.cidr_block
  availability_zone       = each.value.availability_zone
  map_public_ip_on_launch = false
  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-managed-services-${each.key}"
    Tier = "private-managed-services"
  })
}

resource "aws_route_table" "managed_services_private" {
  count  = var.enable_managed_services ? 1 : 0
  vpc_id = aws_vpc.platform.id
  tags   = merge(local.common_tags, { Name = "${var.name_prefix}-managed-services-private" })
}

resource "aws_route_table_association" "managed_services_private" {
  for_each       = aws_subnet.managed_services_private
  subnet_id      = each.value.id
  route_table_id = aws_route_table.managed_services_private[0].id
}

resource "aws_security_group" "managed_database" {
  count       = var.enable_managed_services ? 1 : 0
  name        = "${var.name_prefix}-managed-database"
  description = "PostgreSQL reachable only from the platform host security group."
  vpc_id      = aws_vpc.platform.id
  tags        = local.common_tags

  ingress {
    description     = "PostgreSQL from the platform host only"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.platform.id]
  }
}

resource "aws_security_group" "managed_redis" {
  count       = var.enable_managed_services ? 1 : 0
  name        = "${var.name_prefix}-managed-redis"
  description = "TLS Redis reachable only from the platform host security group."
  vpc_id      = aws_vpc.platform.id
  tags        = local.common_tags

  ingress {
    description     = "TLS Redis from the platform host only"
    from_port       = 6379
    to_port         = 6379
    protocol        = "tcp"
    security_groups = [aws_security_group.platform.id]
  }

  ingress {
    description = "Redis replication within the managed Redis security group"
    from_port   = 6379
    to_port     = 6379
    protocol    = "tcp"
    self        = true
  }
}
