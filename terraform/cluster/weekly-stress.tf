# Like a private branch check, only the controller can start jobs in runs.
# The application builds and runs in a separate credential-free pod.
resource "kubernetes_cron_job_v1" "weekly_stress" {
  metadata {
    name      = "weekly-stress"
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
  spec {
    schedule                      = "0 3 * * 3"
    timezone                      = "Etc/UTC"
    suspend                       = true
    concurrency_policy            = "Forbid"
    starting_deadline_seconds     = 600
    successful_jobs_history_limit = 1
    failed_jobs_history_limit     = 1
    job_template {
      metadata {}
      spec {
        backoff_limit              = 0
        active_deadline_seconds    = 5400
        ttl_seconds_after_finished = 21600 # finished runs leave the lab page after 6 hours
        template {
          metadata { labels = { app = "weekly-stress" } }
          spec {
            restart_policy                  = "Never"
            automount_service_account_token = false
            security_context {
              run_as_non_root = true
              run_as_user     = 1000
              fs_group        = 1000
              seccomp_profile { type = "RuntimeDefault" }
            }
            container {
              name  = "verify"
              image = local.nightly_pod.container[0].image
              # Keep all commit ancestry for CalVer, without historical blobs.
              command = ["bash", "-ec", <<-SCRIPT
                cd "$(mktemp -d)"
                git clone -q --depth 1 --branch main https://github.com/putgd/lab.git lab
                git clone -q --single-branch --branch nightly --no-tags --filter=blob:none https://github.com/putgd/put.gd-desktop.git app
                cd app
                export LAB_WEEKLY_STRESS=1
                exec python3 -I -B ../lab/lab verify stress --commit "$(git rev-parse refs/remotes/origin/nightly)"
              SCRIPT
              ]
              resources {
                requests = { cpu = "100m", memory = "256Mi" }
                limits   = { cpu = "1", memory = "1Gi" }
              }
              security_context {
                allow_privilege_escalation = false
                capabilities { drop = ["ALL"] }
              }
              volume_mount {
                name       = "agent"
                mount_path = "/home/lab/.kube/lab-agent"
                sub_path   = "kubeconfig"
                read_only  = true
              }
            }
            volume {
              name = "agent"
              secret {
                secret_name  = kubernetes_secret_v1.nightly.metadata[0].name
                default_mode = "0440"
                items {
                  key  = "kubeconfig"
                  path = "kubeconfig"
                }
              }
            }
          }
        }
      }
    }
  }
}
