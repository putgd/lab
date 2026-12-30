# The test logins that lab pods may need, in AWS Secrets Manager. Terraform makes the secret and never
# sees its value: set that in the AWS console.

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

# One secret, because each one costs $0.40 a month. External Secrets can hand a pod single fields, such as
# aws.accessKeyId. The cluster can read all of it, so it holds only logins made for tests.
resource "aws_secretsmanager_secret" "test_logins" {
  name                    = "putgd-lab/test-logins"
  description             = "JSON with aws (can list), awsNoList, r2, b2, gcs and imgur"
  recovery_window_in_days = 30

  lifecycle {
    prevent_destroy = true
  }
}
