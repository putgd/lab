# The idle queue (../../nightly/idle.py): free machines run the checks that have waited longest.
# Everything else in the lab has priority 0, so Kubernetes takes these desktops away when anything needs their place.
# What exists already is named here, not referenced: a targeted apply of the queue then leaves the scheduled runs alone.

resource "kubernetes_priority_class_v1" "idle" {
  metadata { name = "idle" }
  value             = -10
  preemption_policy = "Never"
  description       = "Desktops of the idle queue. They go when anything else needs the place."
}

# It sees which machines are marked as quiet, and whether a scheduled run is on.
resource "kubernetes_service_account_v1" "idle" {
  metadata {
    name      = "idle-queue"
    namespace = "nightly"
  }
  automount_service_account_token = false
}

resource "kubernetes_cluster_role_v1" "idle" {
  metadata { name = "idle-queue" }
  rule {
    api_groups = [""]
    resources  = ["nodes"]
    verbs      = ["list"]
  }
}

resource "kubernetes_cluster_role_binding_v1" "idle" {
  metadata { name = "idle-queue" }
  role_ref {
    api_group = "rbac.authorization.k8s.io"
    kind      = "ClusterRole"
    name      = kubernetes_cluster_role_v1.idle.metadata[0].name
  }
  subject {
    kind      = "ServiceAccount"
    name      = kubernetes_service_account_v1.idle.metadata[0].name
    namespace = "nightly"
  }
}

resource "kubernetes_role_v1" "idle" {
  metadata {
    name      = "idle-queue"
    namespace = "nightly"
  }
  rule {
    api_groups = [""]
    resources  = ["pods"]
    verbs      = ["list"]
  }
}

resource "kubernetes_role_binding_v1" "idle" {
  metadata {
    name      = "idle-queue"
    namespace = "nightly"
  }
  role_ref {
    api_group = "rbac.authorization.k8s.io"
    kind      = "Role"
    name      = kubernetes_role_v1.idle.metadata[0].name
  }
  subject {
    kind      = "ServiceAccount"
    name      = kubernetes_service_account_v1.idle.metadata[0].name
    namespace = "nightly"
  }
}

resource "kubernetes_cron_job_v1" "idle" {
  metadata {
    name      = "idle-queue"
    namespace = "nightly"
  }
  spec {
    schedule                      = "*/10 * * * *" # a round ends within 90 minutes, and the next one follows it
    timezone                      = "Etc/UTC"
    suspend                       = true # nightly/idle.sh turns it on and off
    concurrency_policy            = "Forbid"
    successful_jobs_history_limit = 5
    failed_jobs_history_limit     = 1
    job_template {
      metadata { labels = { app = "idle-queue" } }
      spec {
        backoff_limit              = 0
        active_deadline_seconds    = 7200
        ttl_seconds_after_finished = 21600 # finished runs leave the lab page after 6 hours
        template {
          metadata { labels = { app = "idle-queue" } }
          spec {
            restart_policy                  = "Never"
            service_account_name            = kubernetes_service_account_v1.idle.metadata[0].name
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
              name  = "idle-queue"
              image = "localhost:${local.registry_port}/nightly:${var.nightly_version}"
              # As nightly/start.sh, with a harness version of its own until harness.rev has caught up.
              command = ["bash", "-euo", "pipefail", "-c", <<-SCRIPT
                cd "$(mktemp -d)"
                git clone -q --depth 1 --branch main https://github.com/putgd/lab
                cp lab/nightly/idle-harness.rev lab/nightly/harness.rev
                revision=$(cat lab/nightly/harness.rev)
                [[ $revision =~ ^[a-f0-9]{40}$ ]]
                git init -q test-harness
                cd test-harness
                git fetch -q --no-tags --depth 1 https://github.com/putgd/test-harness.git "$revision"
                git checkout -q --detach "$revision"
                exec python3 -B ../lab/nightly/idle.py
              SCRIPT
              ]
              dynamic "env" {
                for_each = {
                  NIGHTLY       = "/results/idle"
                  IDLE_DESKTOPS = "8" # at once, on all machines
                  IDLE_PUBLISH  = "yes"
                  DOCKER_CONFIG = "/secrets"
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
              config_map { name = "fetch-evidence-key" }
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
                secret_name  = "nightly"
                default_mode = "0440"
              }
            }
            volume {
              name = "results"
              persistent_volume_claim { claim_name = "matrix" }
            }
          }
        }
      }
    }
  }
  lifecycle { ignore_changes = [spec[0].suspend] }
  # So a targeted apply of the CronJob brings what it needs.
  depends_on = [kubernetes_priority_class_v1.idle, kubernetes_cluster_role_binding_v1.idle, kubernetes_role_binding_v1.idle]
}
