# Only the scheduled controller can start a private desktop. A user of "lab checks" can create
# arbitrary jobs in runs, so neither these mounts nor this permission belong to that namespace.
resource "kubernetes_namespace_v1" "providers" {
  metadata { name = "nightly-providers" }
}

resource "kubernetes_network_policy_v1" "providers" {
  metadata {
    name      = "private"
    namespace = kubernetes_namespace_v1.providers.metadata[0].name
  }
  spec {
    pod_selector {}
    ingress {
      from {
        namespace_selector { match_labels = { "kubernetes.io/metadata.name" = "wall" } }
        pod_selector { match_labels = { app = "wall" } }
      }
      ports {
        protocol = "TCP"
        port     = "5900"
      }
    }
    policy_types = ["Ingress"]
  }
}

resource "kubernetes_persistent_volume_claim_v1" "providers" {
  metadata {
    name      = "sessions"
    namespace = kubernetes_namespace_v1.providers.metadata[0].name
  }
  spec {
    access_modes = ["ReadWriteOnce"]
    resources { requests = { storage = "2Gi" } }
  }
  wait_until_bound = false
  lifecycle { prevent_destroy = true }
}

resource "kubernetes_service_account_v1" "nightly" {
  metadata {
    name      = "nightly"
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
  automount_service_account_token = false
}

resource "kubernetes_role_v1" "providers" {
  metadata {
    name      = "launch"
    namespace = kubernetes_namespace_v1.providers.metadata[0].name
  }
  rule {
    api_groups = [""]
    resources  = ["pods"]
    verbs      = ["create"]
  }
  rule {
    api_groups     = [""]
    resources      = ["pods"]
    resource_names = ["providers", "stores", "imgur", "b2", "gcs"]
    verbs          = ["get", "delete"]
  }
}

resource "kubernetes_role_binding_v1" "providers" {
  metadata {
    name      = "launch"
    namespace = kubernetes_namespace_v1.providers.metadata[0].name
  }
  role_ref {
    api_group = "rbac.authorization.k8s.io"
    kind      = "Role"
    name      = kubernetes_role_v1.providers.metadata[0].name
  }
  subject {
    kind      = "ServiceAccount"
    name      = kubernetes_service_account_v1.nightly.metadata[0].name
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
}

resource "kubernetes_config_map_v1" "providers" {
  metadata {
    name      = "runner"
    namespace = kubernetes_namespace_v1.providers.metadata[0].name
  }
  data = { for name in ["prepare", "start", "run", "drives.py", "recipient.py"] : name => file("${path.module}/../../nightly/providers/${name}") }
}

# The tests keep their own History for recovery, never the drive sessions or each other's logins.
resource "kubernetes_persistent_volume_claim_v1" "recovery" {
  for_each = toset(["stores", "imgur", "b2", "gcs"])
  metadata {
    name      = each.key
    namespace = kubernetes_namespace_v1.providers.metadata[0].name
  }
  spec {
    access_modes = ["ReadWriteOnce"]
    resources { requests = { storage = "1Gi" } }
  }
  wait_until_bound = false
  lifecycle { prevent_destroy = true }
}
