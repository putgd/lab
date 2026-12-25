# The lab's image registry, with a web page on the same port. Everyone on the network may look and pull; pushing
# needs a password.
# Pods name images as localhost:30500/NAME: every machine answers on that port, and containerd
# needs no extra settings for localhost.

locals {
  registry_port  = 30500
  registry_owner = { users = ["lab"], actions = ["read", "create", "update", "delete"] }
  registry_config = jsonencode({
    distSpecVersion = "1.1.1"
    storage = {
      rootDirectory = "/var/lib/registry"
      gc            = true
      gcDelay       = "1h"
      gcInterval    = "24h"
      retention = {
        delay = "24h"
        policies = [
          # Packages built from somebody's working folder go after a week without use.
          { repositories = ["dev/**"], keepTags = [{ patterns = [".*"], pushedWithin = "168h", pulledWithin = "168h" }] },
          { repositories = ["**"], keepTags = [{ patterns = [".*"] }] }, # everything else stays
        ]
      }
    }
    log = { level = "warn" }
    extensions = { # its own web page, with the size, age and downloads of every image
      search = { enable = true }
      ui     = { enable = true }
    }
    http = {
      # Zot stops a transfer after 60 seconds by default, too short for a big layer.
      readTimeout  = "1h"
      writeTimeout = "1h"
      address      = "0.0.0.0"
      port         = "5000"
      auth         = { htpasswd = { path = "/etc/zot/htpasswd" } }
      accessControl = {
        repositories = {
          "**" = { anonymousPolicy = ["read"], policies = [local.registry_owner] }
          "dev/**" = {
            anonymousPolicy = ["read"]
            policies        = [local.registry_owner, { users = ["builder"], actions = ["read", "create", "update"] }]
          }
        }
      }
    }
  })
}

resource "random_password" "registry" {
  length  = 32
  special = false
}

resource "kubernetes_namespace_v1" "registry" {
  metadata { name = "registry" }
}

resource "kubernetes_secret_v1" "registry" {
  metadata {
    name      = "registry"
    namespace = kubernetes_namespace_v1.registry.metadata[0].name
  }
  data = {
    "config.json" = local.registry_config
    htpasswd      = "lab:${random_password.registry.bcrypt_hash}\nbuilder:${random_password.package_push.bcrypt_hash}\n"
    password      = random_password.registry.result # read by images/build.sh
  }
}

resource "kubernetes_persistent_volume_claim_v1" "registry" {
  metadata {
    name      = "images"
    namespace = kubernetes_namespace_v1.registry.metadata[0].name
  }
  spec {
    access_modes = ["ReadWriteOnce"]
    resources { requests = { storage = "80Gi" } }
  }
  wait_until_bound = false # it binds when the pod starts
}

resource "kubernetes_deployment_v1" "registry" {
  metadata {
    name      = "registry"
    namespace = kubernetes_namespace_v1.registry.metadata[0].name
  }
  spec {
    replicas = 1
    strategy { type = "Recreate" }
    selector { match_labels = { app = "registry" } }
    template {
      metadata {
        labels      = { app = "registry" }
        annotations = { "lab.put.gd/config" = sha256("${local.registry_config}${random_password.registry.result}${random_password.package_push.result}") }
      }
      spec {
        node_selector                   = local.on_server.node_selector
        automount_service_account_token = false
        toleration {
          key      = local.on_server.toleration
          operator = "Exists"
          effect   = "NoSchedule"
        }
        security_context {
          run_as_non_root = true
          run_as_user     = 1000
          fs_group        = 1000
          seccomp_profile { type = "RuntimeDefault" }
        }
        container {
          name  = "zot"
          image = "ghcr.io/project-zot/zot:v2.1.24@sha256:d8e106547699efc16c0267d7ff29efd7b17d93ecfc8c3b4d76437c2a690d9030"
          args  = ["serve", "/etc/zot/config.json"]
          port {
            name           = "http"
            container_port = 5000
          }
          resources {
            requests = { cpu = "50m", memory = "128Mi" }
            limits   = { memory = "2Gi" }
          }
          security_context {
            allow_privilege_escalation = false
            read_only_root_filesystem  = true
            capabilities { drop = ["ALL"] }
          }
          readiness_probe {
            http_get {
              path = "/readyz"
              port = "http"
            }
          }
          volume_mount {
            name       = "config"
            mount_path = "/etc/zot"
            read_only  = true
          }
          volume_mount {
            name       = "images"
            mount_path = "/var/lib/registry"
          }
          volume_mount {
            name       = "tmp"
            mount_path = "/tmp"
          }
        }
        volume {
          name = "config"
          secret {
            secret_name  = kubernetes_secret_v1.registry.metadata[0].name
            default_mode = "0440"
          }
        }
        volume {
          name = "images"
          persistent_volume_claim { claim_name = kubernetes_persistent_volume_claim_v1.registry.metadata[0].name }
        }
        volume {
          name = "tmp"
          empty_dir {}
        }
      }
    }
  }
}

resource "kubernetes_service_v1" "registry" {
  metadata {
    name      = "registry"
    namespace = kubernetes_namespace_v1.registry.metadata[0].name
  }
  spec {
    type     = "NodePort"
    selector = { app = "registry" }
    port {
      port        = 5000
      target_port = "http"
      node_port   = local.registry_port
    }
  }
}
