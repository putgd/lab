# Lets a container use a worker's GPU without being privileged. Ask for it with the limit
# "lab.put.gd/gpu" = 1. The GPU is shared, not split: up to desktops_per_worker containers can use it at once.
# A desktop also asks for 1 CPU and 2 GiB, so a smaller worker is full before it reaches that number.
# "lab.put.gd/fuse" = 1 is the same for /dev/fuse, which an AppImage needs to start.
# A worker in workers_without_gpu offers neither, so no desktop starts there.

resource "kubernetes_namespace_v1" "gpu" {
  metadata { name = "gpu" }
}

resource "kubernetes_daemon_set_v1" "gpu" {
  metadata {
    name      = "gpu"
    namespace = kubernetes_namespace_v1.gpu.metadata[0].name
  }
  wait_for_rollout = false # nothing rolls out by itself
  spec {
    selector { match_labels = { app = "gpu" } }
    # Until this pod answers again, its worker refuses every desktop that starts. So an apply restarts none. For each
    # worker that is not in workers_without_gpu (this pod would not come back there):
    # 1. Cordon it, and wait until none of its desktops is still starting. Running ones can stay.
    # 2. Delete its gpu pod, and wait until the new one is ready and the node's allocatable has the right numbers for
    #    both lab.put.gd/gpu and lab.put.gd/fuse.
    # 3. Uncordon it.
    strategy { type = "OnDelete" }
    template {
      metadata { labels = { app = "gpu" } }
      spec {
        automount_service_account_token = false
        priority_class_name             = "system-node-critical"
        # Also on a worker with a quiet mark: whoever set it may need desktops there, and a deleted pod has to come back.
        toleration {
          key      = "lab.put.gd/quiet"
          operator = "Exists"
        }
        # To add a worker to workers_without_gpu, without a desktop being refused there:
        # 1. Cordon it, and wait until none of its desktops is still starting. Running ones can stay.
        # 2. Apply. Its gpu pod then ends by itself.
        # 3. Wait until that pod is gone and the node's allocatable has 0 or nothing for lab.put.gd/gpu and lab.put.gd/fuse.
        # 4. Uncordon it, so that builds can use it again.
        dynamic "affinity" {
          for_each = length(var.workers_without_gpu) > 0 ? [var.workers_without_gpu] : []
          content {
            node_affinity {
              required_during_scheduling_ignored_during_execution {
                node_selector_term {
                  match_expressions {
                    key      = "kubernetes.io/hostname"
                    operator = "NotIn"
                    values   = affinity.value
                  }
                }
              }
            }
          }
        }
        container {
          name  = "plugin"
          image = "ghcr.io/squat/generic-device-plugin@sha256:80bb979734d44e73c1a1905c93c9d84a41dcfd1713b71de16650c66188ae6d55"
          args = [
            "--domain=lab.put.gd", "--log-level=warn",
            "--device", jsonencode({ name = "gpu", groups = [{ count = var.desktops_per_worker, paths = [{ path = "/dev/dri/renderD128" }] }] }),
            "--device", jsonencode({ name = "fuse", groups = [{ count = 100, paths = [{ path = "/dev/fuse" }] }] }),
          ]
          resources {
            requests = { cpu = "10m", memory = "20Mi" }
            limits   = { memory = "64Mi" }
          }
          security_context { privileged = true } # it hands host devices to other containers
          volume_mount {
            name       = "plugins"
            mount_path = "/var/lib/kubelet/device-plugins"
          }
          volume_mount {
            name       = "dev"
            mount_path = "/dev"
          }
        }
        volume {
          name = "plugins"
          host_path { path = "/var/lib/kubelet/device-plugins" }
        }
        volume {
          name = "dev"
          host_path { path = "/dev" }
        }
      }
    }
  }
}
