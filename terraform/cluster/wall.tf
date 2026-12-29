# The wall: live desktops, machine health and cluster state on port 30080 of every machine.
# It only reads the cluster, and shows every running pod that has a container port named "vnc".

resource "random_password" "wall" {
  length  = 20
  special = false
}

# This key can do two things on an old build machine: run the health script and reach VNC on loopback.
resource "tls_private_key" "wall" {
  algorithm = "ED25519"
}

locals {
  wall_config = {
    "builders.json" = jsonencode([for id, b in var.builders : { id = id, name = b.name, host = b.ip, user = b.user, vnc = b.vnc }])
    "desktops.json" = jsonencode(jsondecode(file("${path.module}/../../lab.json")).desktops)
    known_hosts     = join("", [for b in var.builders : "${b.ip} ssh-ed25519 ${b.host_key}\n"])
  }
}

resource "kubernetes_namespace_v1" "wall" {
  metadata { name = "wall" }
}

resource "kubernetes_config_map_v1" "wall" {
  metadata {
    name      = "wall"
    namespace = kubernetes_namespace_v1.wall.metadata[0].name
  }
  data = local.wall_config
}

resource "kubernetes_secret_v1" "wall" {
  metadata {
    name      = "wall"
    namespace = kubernetes_namespace_v1.wall.metadata[0].name
  }
  data = {
    password = random_password.wall.result
    key      = tls_private_key.wall.private_key_openssh
  }
}

resource "kubernetes_service_account_v1" "wall" {
  metadata {
    name      = "wall"
    namespace = kubernetes_namespace_v1.wall.metadata[0].name
  }
}

resource "kubernetes_cluster_role_v1" "wall" {
  metadata { name = "wall" }
  rule {
    api_groups = [""]
    resources  = ["nodes", "events"]
    verbs      = ["get", "list"]
  }
  rule {
    api_groups = [""]
    resources  = ["pods"]
    verbs      = ["get", "list", "watch"]
  }
  rule {
    api_groups = [""]
    resources  = ["nodes/stats"]
    verbs      = ["get"]
  }
}

resource "kubernetes_cluster_role_binding_v1" "wall" {
  metadata { name = "wall" }
  role_ref {
    api_group = "rbac.authorization.k8s.io"
    kind      = "ClusterRole"
    name      = kubernetes_cluster_role_v1.wall.metadata[0].name
  }
  subject {
    kind      = "ServiceAccount"
    name      = kubernetes_service_account_v1.wall.metadata[0].name
    namespace = kubernetes_namespace_v1.wall.metadata[0].name
  }
}

resource "kubernetes_persistent_volume_claim_v1" "wall_history" {
  metadata {
    name      = "history"
    namespace = kubernetes_namespace_v1.wall.metadata[0].name
  }
  spec {
    access_modes = ["ReadWriteOnce"]
    resources { requests = { storage = "1Gi" } }
  }
  wait_until_bound = false # it binds when the pod starts
}

resource "kubernetes_deployment_v1" "wall" {
  metadata {
    name      = "wall"
    namespace = kubernetes_namespace_v1.wall.metadata[0].name
  }
  spec {
    replicas = 1
    strategy { type = "Recreate" }
    selector { match_labels = { app = "wall" } }
    template {
      metadata {
        labels      = { app = "wall" }
        annotations = { "lab.put.gd/config" = sha256(jsonencode([local.wall_config, tls_private_key.wall.public_key_openssh, sha256(random_password.wall.result)])) }
      }
      spec {
        service_account_name = kubernetes_service_account_v1.wall.metadata[0].name
        node_selector        = local.on_server.node_selector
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
          name  = "wall"
          image = "localhost:${local.registry_port}/wall:${var.wall_version}"
          port {
            name           = "http"
            container_port = 8080
          }
          env {
            name = "WALL_PASSWORD"
            value_from {
              secret_key_ref {
                name = kubernetes_secret_v1.wall.metadata[0].name
                key  = "password"
              }
            }
          }
          resources {
            requests = { cpu = "200m", memory = "128Mi" }
            limits   = { memory = "1Gi" }
          }
          security_context {
            allow_privilege_escalation = false
            read_only_root_filesystem  = true
            capabilities { drop = ["ALL"] }
          }
          readiness_probe {
            http_get {
              path = "/healthz"
              port = "http"
            }
          }
          liveness_probe {
            http_get {
              path = "/healthz"
              port = "http"
            }
            timeout_seconds   = 5
            failure_threshold = 6
          }
          volume_mount {
            name       = "config"
            mount_path = "/etc/wall"
            read_only  = true
          }
          volume_mount {
            name       = "ssh"
            mount_path = "/etc/wall-ssh"
            read_only  = true
          }
          volume_mount {
            name       = "tmp"
            mount_path = "/tmp"
          }
          volume_mount {
            name       = "history"
            mount_path = "/var/lib/wall"
          }
        }
        volume {
          name = "config"
          config_map { name = kubernetes_config_map_v1.wall.metadata[0].name }
        }
        volume {
          name = "ssh"
          secret {
            secret_name  = kubernetes_secret_v1.wall.metadata[0].name
            default_mode = "0440"
            items {
              key  = "key"
              path = "key"
            }
          }
        }
        volume {
          name = "tmp"
          empty_dir {}
        }
        volume {
          name = "history"
          persistent_volume_claim { claim_name = kubernetes_persistent_volume_claim_v1.wall_history.metadata[0].name }
        }
      }
    }
  }
}

resource "kubernetes_service_v1" "wall" {
  metadata {
    name      = "wall"
    namespace = kubernetes_namespace_v1.wall.metadata[0].name
  }
  spec {
    type     = "NodePort"
    selector = { app = "wall" }
    port {
      port        = 80
      target_port = "http"
      node_port   = 30080
    }
  }
}

output "wall_authorized_key" {
  description = "The line each old build machine needs in ~/.ssh/authorized_keys. See wall/README.md."
  value = join(" ", [
    join(",", concat(
      ["restrict", "port-forwarding", "command=\"exec python3 -u .local/share/lab-wall/collector.py 2\""],
      [for port in range(5900, 6000) : "permitopen=\"127.0.0.1:${port}\""],
    )),
    trimspace(tls_private_key.wall.public_key_openssh), "lab-wall",
  ])
}
