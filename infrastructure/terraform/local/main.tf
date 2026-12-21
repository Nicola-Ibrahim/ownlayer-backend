terraform {
  required_version = "= 1.10.5"

  backend "local" {
    path = "terraform.tfstate"
  }

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "= 5.80.0"
    }
  }
}

locals {
  emulator_endpoint = "https://127.0.0.1:9297"
  emulator_files    = "${path.module}/../../../scripts/development/aws-emulator/.local/9297"

  # Nonempty fallback values let validate run offline and prevent ambient
  # credentials from being used when the emulator has not generated its keys.
  credentials = sensitive(try(file("${local.emulator_files}/emulator_credentials"), ""))
  access_key  = try(regex("(?m)^aws_access_key_id[ \t]*=[ \t]*(\\S+)", local.credentials)[0], "missing-emulator-key")
  secret_key  = try(regex("(?m)^aws_secret_access_key[ \t]*=[ \t]*(\\S+)", local.credentials)[0], "missing-emulator-secret")
}

provider "aws" {
  region                   = "us-west-2"
  access_key               = local.access_key
  secret_key               = local.secret_key
  shared_config_files      = ["/dev/null"]
  shared_credentials_files = ["/dev/null"]
  custom_ca_bundle         = "${local.emulator_files}/ca.pem"
  allowed_account_ids      = ["000000000000"]
  skip_metadata_api_check  = true

  endpoints {
    sts = local.emulator_endpoint
    iam = local.emulator_endpoint
  }
}
