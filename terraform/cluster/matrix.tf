# Keep the map controller off the nightly results claim and out of the private
# provider service account. Only its compact summaries survive the pod.
resource "kubernetes_persistent_volume_claim_v1" "matrix" {
  metadata {
    name      = "matrix"
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
  spec {
    access_modes = ["ReadWriteOnce"]
    resources { requests = { storage = "64Mi" } }
  }
  wait_until_bound = false
}

locals {
  # Share the pinned runner and key fetcher images, without inheriting live
  # credentials, publication flags or permission to start provider desktops.
  nightly_pod = kubernetes_cron_job_v1.nightly.spec[0].job_template[0].spec[0].template[0].spec[0]
}

resource "kubernetes_cron_job_v1" "matrix" {
  for_each = {
    # UTC. The daily one runs at night in the US and is over before the nightly controller starts at 12:30. The weekly one
    # took 83 minutes on December 27. If it ever still runs at 07:00, the daily one stops at their shared lock.
    nightly = { schedule = "0 7 * * *", hours = 5 }
    weekly  = { schedule = "30 0 * * 0", hours = 10 }
  }
  metadata {
    name      = "matrix-${each.key}"
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
  spec {
    schedule                      = each.value.schedule
    timezone                      = "Etc/UTC"
    suspend                       = false
    concurrency_policy            = "Forbid"
    starting_deadline_seconds     = 600
    successful_jobs_history_limit = 2
    failed_jobs_history_limit     = 1
    job_template {
      metadata {}
      spec {
        backoff_limit              = 0
        active_deadline_seconds    = each.value.hours * 3600
        ttl_seconds_after_finished = 21600 # finished runs leave the lab page after 6 hours
        template {
          metadata { labels = { app = "matrix", tier = each.key } }
          spec {
            restart_policy                  = "Never"
            automount_service_account_token = false
            node_selector                   = local.on_server.node_selector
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
            init_container {
              name    = "fetch-evidence-key"
              image   = local.nightly_pod.init_container[0].image
              command = ["python3", "-B", "/runner/fetch_key.py"]
              security_context {
                allow_privilege_escalation = false
                capabilities { drop = ["ALL"] }
              }
              resources {
                requests = { cpu = "50m", memory = "64Mi" }
                limits   = { cpu = "500m", memory = "256Mi" }
              }
              volume_mount {
                name       = "reader"
                mount_path = "/reader"
                read_only  = true
              }
              volume_mount {
                name       = "fetch"
                mount_path = "/runner"
                read_only  = true
              }
              volume_mount {
                name       = "publisher"
                mount_path = "/publisher"
              }
            }
            container {
              name  = "matrix"
              image = local.nightly_pod.container[0].image
              dynamic "env" {
                for_each = {
                  E2E_TIER        = each.key
                  NIGHTLY         = "/results/matrix"
                  NIGHTLY_LIVE    = "no"
                  NIGHTLY_PUBLISH = "no"
                  DOCKER_CONFIG   = "/secrets"
                }
                content {
                  name  = env.key
                  value = env.value
                }
              }
              env {
                name = "GH_TOKEN"
                value_from {
                  secret_key_ref {
                    name = "github-token"
                    key  = "token"
                  }
                }
              }
              resources {
                requests = { cpu = "250m", memory = "512Mi", ephemeral-storage = "4Gi" }
                limits   = { cpu = "2", memory = "4Gi", ephemeral-storage = "24Gi" }
              }
              security_context {
                allow_privilege_escalation = false
                capabilities { drop = ["ALL"] }
              }
              volume_mount {
                name       = "secrets"
                mount_path = "/secrets"
                read_only  = true
              }
              volume_mount {
                name       = "secrets"
                mount_path = "/home/lab/.kube/lab-agent"
                sub_path   = "kubeconfig"
                read_only  = true
              }
              volume_mount {
                name       = "publisher"
                mount_path = "/publisher"
                read_only  = true
              }
              volume_mount {
                name       = "results"
                mount_path = "/results"
              }
            }
            volume {
              name = "reader"
              secret {
                secret_name  = "evidence-access"
                default_mode = "0440"
              }
            }
            volume {
              name = "fetch"
              config_map { name = kubernetes_config_map_v1.evidence.metadata[0].name }
            }
            volume {
              name = "publisher"
              empty_dir {
                medium     = "Memory"
                size_limit = "1Mi"
              }
            }
            volume {
              name = "secrets"
              secret {
                secret_name  = kubernetes_secret_v1.nightly.metadata[0].name
                default_mode = "0440"
              }
            }
            volume {
              name = "results"
              persistent_volume_claim { claim_name = kubernetes_persistent_volume_claim_v1.matrix.metadata[0].name }
            }
          }
        }
      }
    }
  }
}
