# The test logins that lab pods may need, in AWS Secrets Manager. Terraform makes the secrets and never
# sees their values: set those with "aws secretsmanager put-secret-value" or in the AWS console.

terraform {
  required_version = ">= 1.11"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  backend "s3" {
    bucket       = "putgd-lab-terraform-state"
    key          = "secrets/terraform.tfstate"
    region       = "us-east-2"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = "us-east-2"

  default_tags {
    tags = {
      project    = "putgd-lab"
      managed-by = "terraform"
    }
  }
}

locals {
  secrets = {
    # For pods. Each value is JSON, so a pod can be given single fields.
    "putgd-lab/test/aws"         = "S3 test key that can list (key set 2): accessKeyId, secretAccessKey, bucket, region"
    "putgd-lab/test/aws-no-list" = "S3 test key without ListBucket (key set 1): accessKeyId, secretAccessKey, bucket, region"
    "putgd-lab/test/r2"          = "Cloudflare R2 key for the test bucket: accessKeyId, secretAccessKey, accountId, bucket, publicUrl"
    "putgd-lab/test/b2"          = "Backblaze B2 key for the test bucket: keyId, applicationKey, bucket"
    "putgd-lab/test/imgur"       = "Imgur test account: username, password"

    # Not for pods: the builders' whole creds.txt, which also has keys no test should use.
    "putgd-lab/archive/creds-txt" = "Copy of ~/Documents/creds.txt from the old build machines, kept because those get erased"
  }
}

resource "aws_secretsmanager_secret" "lab" {
  for_each                = local.secrets
  name                    = each.key
  description             = each.value
  recovery_window_in_days = 30

  lifecycle {
    prevent_destroy = true
  }
}
