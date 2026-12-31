variable "aws_region" {
  type     = string
  nullable = false
}

variable "stack_id" {
  type     = string
  nullable = false
  validation {
    condition     = can(regex("^[0-9a-f-]{36}$", var.stack_id))
    error_message = "stack_id must be a UUID."
  }
}

variable "stack_name" {
  type     = string
  nullable = false
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,38}$", var.stack_name))
    error_message = "stack_name must be a lowercase DNS label."
  }
}

variable "vpc_cidr" {
  type     = string
  nullable = false
  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0)) && can(regex("^10\\.|^172\\.(1[6-9]|2[0-9]|3[01])\\.|^192\\.168\\.", var.vpc_cidr))
    error_message = "vpc_cidr must be an RFC1918 IPv4 range."
  }
}

variable "management_cidr" {
  type     = string
  nullable = false
  validation {
    condition     = can(cidrhost(var.management_cidr, 0)) && var.management_cidr != "0.0.0.0/0"
    error_message = "management_cidr must be a restricted IPv4 network."
  }
}

variable "instance_type" {
  type     = string
  nullable = false
  validation {
    condition     = contains(["t3.small", "t3.medium", "t3.large", "t4g.small", "t4g.medium"], var.instance_type)
    error_message = "instance_type is not supported by this blueprint."
  }
}

variable "database_storage_gib" {
  type     = number
  nullable = false
  validation {
    condition     = var.database_storage_gib >= 20 && var.database_storage_gib <= 1000
    error_message = "database_storage_gib must be between 20 and 1000."
  }
}

variable "ssh_public_key" {
  type      = string
  sensitive = true
  nullable  = false
  validation {
    condition     = length(var.ssh_public_key) >= 32 && !strcontains(var.ssh_public_key, "\n")
    error_message = "ssh_public_key must contain one public key."
  }
}

