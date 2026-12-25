# Desktops that are always on the wall. Tests will start their own from the same images.

resource "kubernetes_namespace_v1" "desktops" {
  metadata { name = "desktops" }
}

resource "kubernetes_deployment_v1" "gnome" {
  metadata {
    name      = "gnome"
    namespace = kubernetes_namespace_v1.desktops.metadata[0].name
  }
  spec {
    replicas = 1
    strategy { type = "Recreate" }
    selector { match_labels = { app = "gnome" } }
    template {
      metadata {
        labels      = { app = "gnome" }
        annotations = { "lab.put.gd/name" = "GNOME on Fedora 45" }
      }
      spec {
        automount_service_account_token  = false
        enable_service_links             = false
        termination_grace_period_seconds = 15
        container {
          name  = "desktop"
          image = "localhost:${local.registry_port}/gnome:${var.gnome_version}"
          port {
            name           = "vnc"
            container_port = 5900
          }
          resources {
            requests = { cpu = "1", memory = "2Gi", "lab.put.gd/gpu" = "1" }
            limits   = { memory = "6Gi", "lab.put.gd/gpu" = "1" }
          }
          security_context {
            capabilities { add = ["SYS_ADMIN", "SYS_NICE"] } # systemd needs the first, GNOME Shell the second
          }
          readiness_probe {
            exec { command = ["sh", "-c", "ss -Hltn | grep -q :5900"] }
            period_seconds = 3
          }
          volume_mount {
            name       = "shm"
            mount_path = "/dev/shm"
          }
        }
        volume {
          name = "shm"
          empty_dir {
            medium     = "Memory"
            size_limit = "1Gi"
          }
        }
      }
    }
  }
}
