# Where the lab command (../../lab) builds put.gd and tests it, and the login it uses.

resource "kubernetes_namespace_v1" "runs" {
  metadata { name = "runs" }
}

resource "random_password" "package_push" {
  length  = 32
  special = false
}

# Builds may push packages under dev/ and nothing else: see registry.tf.
resource "kubernetes_secret_v1" "package_push" {
  metadata {
    name      = "package-push"
    namespace = kubernetes_namespace_v1.runs.metadata[0].name
  }
  type = "kubernetes.io/dockerconfigjson"
  data = {
    ".dockerconfigjson" = jsonencode({
      auths = {
        "registry.registry.svc:5000" = { username = "builder", password = random_password.package_push.result }
      }
    })
  }
}

# The login: it starts and removes jobs in this namespace and reads what they print. It sees no secrets, and
# nothing of the rest of the cluster.
resource "kubernetes_service_account_v1" "agent" {
  metadata {
    name      = "agent"
    namespace = kubernetes_namespace_v1.runs.metadata[0].name
  }
  automount_service_account_token = false
}

resource "kubernetes_role_v1" "agent" {
  metadata {
    name      = "agent"
    namespace = kubernetes_namespace_v1.runs.metadata[0].name
  }
  rule {
    api_groups = ["batch"]
    resources  = ["jobs"]
    verbs      = ["create", "get", "list", "watch", "delete"]
  }
  rule {
    api_groups = [""]
    resources  = ["configmaps"]
    verbs      = ["create", "get", "delete"]
  }
  rule {
    api_groups = [""]
    resources  = ["pods", "pods/log"]
    verbs      = ["get", "list", "watch"]
  }
  rule {
    api_groups = [""]
    resources  = ["pods/exec"]
    verbs      = ["create"]
  }
}

resource "kubernetes_role_binding_v1" "agent" {
  metadata {
    name      = "agent"
    namespace = kubernetes_namespace_v1.runs.metadata[0].name
  }
  role_ref {
    api_group = "rbac.authorization.k8s.io"
    kind      = "Role"
    name      = kubernetes_role_v1.agent.metadata[0].name
  }
  subject {
    kind      = "ServiceAccount"
    name      = kubernetes_service_account_v1.agent.metadata[0].name
    namespace = kubernetes_namespace_v1.runs.metadata[0].name
  }
}

resource "kubernetes_secret_v1" "agent" {
  metadata {
    name        = "agent"
    namespace   = kubernetes_namespace_v1.runs.metadata[0].name
    annotations = { "kubernetes.io/service-account.name" = kubernetes_service_account_v1.agent.metadata[0].name }
  }
  type = "kubernetes.io/service-account-token"
}

locals {
  agent_kubeconfig = yamlencode({
    apiVersion      = "v1"
    kind            = "Config"
    current-context = "lab-agent"
    clusters = [{
      name = "lab"
      cluster = {
        server                     = "https://192.168.68.72:6443"
        certificate-authority-data = base64encode(kubernetes_secret_v1.agent.data["ca.crt"])
      }
    }]
    users    = [{ name = "agent", user = { token = kubernetes_secret_v1.agent.data["token"] } }]
    contexts = [{ name = "lab-agent", context = { cluster = "lab", user = "agent", namespace = "runs" } }]
  })
}

# Written on the computer that runs Terraform. The lab command reads it. The nightly has it too: see nightly.tf.
resource "local_sensitive_file" "agent" {
  filename             = pathexpand("~/.kube/lab-agent")
  file_permission      = "0600"
  directory_permission = "0700"
  content              = local.agent_kubeconfig
}

# A pod here may not reach the machine it runs on.
resource "kubernetes_manifest" "runs_policy" {
  manifest = {
    apiVersion = "admissionregistration.k8s.io/v1"
    kind       = "ValidatingAdmissionPolicy"
    metadata   = { name = "runs" }
    spec = {
      failurePolicy = "Fail"
      matchConstraints = {
        resourceRules = [{ apiGroups = [""], apiVersions = ["v1"], operations = ["CREATE", "UPDATE"], resources = ["pods"] }]
      }
      validations = [
        {
          expression = "!object.spec.?hostNetwork.orValue(false) && !object.spec.?hostPID.orValue(false) && !object.spec.?hostIPC.orValue(false)"
          message    = "The machine's own network and processes are off limits in this namespace."
        },
        {
          # The one exception: what builds keep for the next build on the same machine.
          expression = "!object.spec.?volumes.orValue([]).exists(v, has(v.hostPath) && v.hostPath.path != '/var/lib/lab/build-cache')"
          message    = "The machine's own folders are off limits in this namespace, except the build cache."
        },
        {
          expression = "(object.spec.containers + object.spec.?initContainers.orValue([])).all(c, !c.?securityContext.?privileged.orValue(false))"
          message    = "Privileged containers are off limits in this namespace."
        },
      ]
    }
  }
}

resource "kubernetes_manifest" "runs_policy_binding" {
  manifest = {
    apiVersion = "admissionregistration.k8s.io/v1"
    kind       = "ValidatingAdmissionPolicyBinding"
    metadata   = { name = "runs" }
    spec = {
      policyName        = kubernetes_manifest.runs_policy.manifest.metadata.name
      validationActions = ["Deny"]
      matchResources = {
        namespaceSelector = {
          matchLabels = { "kubernetes.io/metadata.name" = kubernetes_namespace_v1.runs.metadata[0].name }
        }
      }
    }
  }
}
