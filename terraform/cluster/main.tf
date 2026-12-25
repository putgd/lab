# What runs on the cluster. Uses the "lab" context of ~/.kube/config.

terraform {
  required_version = ">= 1.11"

  required_providers {
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 3.6"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
  }

  backend "s3" {
    bucket       = "putgd-lab-terraform-state"
    key          = "cluster/terraform.tfstate"
    region       = "us-east-2"
    encrypt      = true
    use_lockfile = true
  }
}

provider "kubernetes" {
  config_path    = "~/.kube/config"
  config_context = "lab"
}

# The lab's own services run on the server, away from the test jobs on the workers.
locals {
  on_server = {
    node_selector = { "node-role.kubernetes.io/control-plane" = "true" }
    toleration    = "node-role.kubernetes.io/control-plane"
  }
}
