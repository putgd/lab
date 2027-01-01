# The nightly: ../../nightly tests put.gd's newest nightly release on fresh desktops in the runs namespace.
# It has a namespace of its own, because whoever starts pods in runs could read the secrets there.

resource "kubernetes_namespace_v1" "nightly" {
  metadata { name = "nightly" }
}

resource "kubernetes_secret_v1" "nightly" {
  metadata {
    name      = "nightly"
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
  data = {
    kubeconfig = local.agent_kubeconfig
    "config.json" = jsonencode({ # it puts each release's packages into the registry
      auths = { "192.168.68.72:${local.registry_port}" = { username = "lab", password = random_password.registry.result } }
    })
  }
}

resource "kubernetes_persistent_volume_claim_v1" "nightly" {
  metadata {
    name      = "results"
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
  spec {
    access_modes = ["ReadWriteOnce"]
    resources { requests = { storage = "10Gi" } }
  }
  wait_until_bound = false # it binds when the first pod starts
}

resource "kubernetes_cron_job_v1" "nightly" {
  metadata {
    name      = "nightly"
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
  spec {
    schedule                      = "30 12 * * *" # UTC, after GitHub has published the release
    suspend                       = false
    concurrency_policy            = "Forbid"
    starting_deadline_seconds     = 3600
    successful_jobs_history_limit = 3
    failed_jobs_history_limit     = 1
    job_template {
      metadata {}
      spec {
        backoff_limit              = 0
        active_deadline_seconds    = 14400
        ttl_seconds_after_finished = 21600 # finished runs leave the lab page after 6 hours
        template {
          metadata { labels = { app = "nightly" } }
          spec {
            restart_policy                  = "Never"
            service_account_name            = kubernetes_service_account_v1.nightly.metadata[0].name
            automount_service_account_token = true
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
              image   = "localhost:${local.registry_port}/session-store:54c6874a2124"
              command = ["python3", "-B", "/runner/fetch_key.py"]
              security_context {
                allow_privilege_escalation = false
                capabilities { drop = ["ALL"] }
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
              volume_mount {
                name       = "publisher"
                mount_path = "/publisher"
                read_only  = true
              }
              name  = "nightly"
              image = "localhost:${local.registry_port}/nightly:${var.nightly_version}"
              env {
                name  = "NIGHTLY_LIVE"
                value = "yes"
              }
              env {
                name  = "NIGHTLY_PUBLISH"
                value = "yes"
              }
              env {
                name  = "NIGHTLY"
                value = "/results/cluster"
              }
              env {
                name  = "DOCKER_CONFIG"
                value = "/secrets"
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
              dynamic "env" {
                for_each = var.enable_daily_cut ? [1] : []
                content {
                  name  = "WAIT_FOR_DAILY_CUT"
                  value = "yes"
                }
              }
              resources {
                requests = { cpu = "200m", memory = "256Mi" }
                limits   = { memory = "2Gi" }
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
              persistent_volume_claim { claim_name = kubernetes_persistent_volume_claim_v1.nightly.metadata[0].name }
            }
          }
        }
      }
    }
  }
}
