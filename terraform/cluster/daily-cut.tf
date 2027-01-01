variable "enable_daily_cut" {
  description = "Schedule the cut and let the desktop nightly wait for publication."
  type        = bool
  default     = false
}

# The dedicated SecretStore must already exist in nightly. The shared store
# has no access to the dispatch token.
resource "kubernetes_manifest" "daily_cut_github" {
  count      = var.enable_daily_cut ? 1 : 0
  depends_on = [helm_release.external_secrets]

  manifest = {
    apiVersion = "external-secrets.io/v1"
    kind       = "ExternalSecret"
    metadata = {
      name      = "daily-cut-github"
      namespace = kubernetes_namespace_v1.nightly.metadata[0].name
    }
    spec = {
      refreshInterval = "1h"
      secretStoreRef  = { kind = "SecretStore", name = "daily-cut-github" }
      target          = { name = "daily-cut-github", creationPolicy = "Owner" }
      data = [{
        secretKey = "token"
        remoteRef = { key = "putgd-lab/daily-cut-github", property = "token" }
      }]
    }
  }
}

locals {
  daily_cut_script = file("${path.module}/../../nightly/daily_cut.py")
}

resource "kubernetes_config_map_v1" "daily_cut" {
  metadata {
    name      = "daily-cut-${substr(sha256(local.daily_cut_script), 0, 16)}"
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
  immutable = true
  data      = { "daily_cut.py" = local.daily_cut_script }

  lifecycle { create_before_destroy = true }
}

resource "kubernetes_cron_job_v1" "daily_cut" {
  depends_on = [kubernetes_manifest.daily_cut_github]

  metadata {
    name      = "daily-cut"
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
  spec {
    schedule                      = "45 11 * * *"
    timezone                      = "Etc/UTC"
    suspend                       = !var.enable_daily_cut
    concurrency_policy            = "Forbid"
    starting_deadline_seconds     = 300
    successful_jobs_history_limit = 2
    failed_jobs_history_limit     = 1
    job_template {
      metadata {}
      spec {
        backoff_limit              = 0
        active_deadline_seconds    = 7200
        ttl_seconds_after_finished = 21600 # finished runs leave the lab page after 6 hours
        template {
          metadata { labels = { app = "daily-cut" } }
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
              seccomp_profile { type = "RuntimeDefault" }
            }
            container {
              name    = "daily-cut"
              image   = local.nightly_pod.container[0].image
              command = ["python3", "-I", "-B", "/runner/daily_cut.py"]
              env {
                name = "DISPATCH_TOKEN"
                value_from {
                  secret_key_ref {
                    name     = "daily-cut-github"
                    key      = "token"
                    optional = true
                  }
                }
              }
              resources {
                requests = { cpu = "50m", memory = "64Mi" }
                limits   = { cpu = "500m", memory = "256Mi" }
              }
              security_context {
                allow_privilege_escalation = false
                capabilities { drop = ["ALL"] }
              }
              volume_mount {
                name       = "runner"
                mount_path = "/runner"
                read_only  = true
              }
            }
            volume {
              name = "runner"
              config_map { name = kubernetes_config_map_v1.daily_cut.metadata[0].name }
            }
          }
        }
      }
    }
  }
}

# The desktop controller needs only status.active on this one schedule.
resource "kubernetes_role_v1" "cut_reader" {
  count = var.enable_daily_cut ? 1 : 0
  metadata {
    name      = "cut-reader"
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
  rule {
    api_groups     = ["batch"]
    resources      = ["cronjobs"]
    resource_names = ["daily-cut"]
    verbs          = ["get"]
  }
}

resource "kubernetes_role_binding_v1" "cut_reader" {
  count = var.enable_daily_cut ? 1 : 0
  metadata {
    name      = "cut-reader"
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
  role_ref {
    api_group = "rbac.authorization.k8s.io"
    kind      = "Role"
    name      = kubernetes_role_v1.cut_reader[0].metadata[0].name
  }
  subject {
    kind      = "ServiceAccount"
    name      = kubernetes_service_account_v1.nightly.metadata[0].name
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
}
