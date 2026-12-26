# Store only metadata here. Neither the signing material nor the reader's access key enters Terraform.
resource "aws_secretsmanager_secret" "signer" {
  name                    = "putgd-lab/nightly-package-signer"
  description             = "Nightly signing keys, signer settings and the package publisher profile"
  recovery_window_in_days = 30
  lifecycle { prevent_destroy = true }
}

resource "aws_iam_user" "signer" {
  name = "putgd-lab-package-signer-reader"
}

resource "aws_iam_user_policy" "signer" {
  name = "fetch-current-signer"
  user = aws_iam_user.signer.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "secretsmanager:GetSecretValue"
      Resource = aws_secretsmanager_secret.signer.arn
      Condition = {
        StringEquals = { "secretsmanager:VersionStage" = "AWSCURRENT" }
      }
    }]
  })
}

# Test jobs can supply their own pod specs. Keep direct assignments and tolerations
# for the control plane out of all three desktop namespaces.
resource "kubernetes_manifest" "worker_only" {
  manifest = {
    apiVersion = "admissionregistration.k8s.io/v1"
    kind       = "ValidatingAdmissionPolicy"
    metadata   = { name = "lab-workers-only" }
    spec = {
      failurePolicy = "Fail"
      matchConstraints = {
        resourceRules = [{ apiGroups = [""], apiVersions = ["v1"], operations = ["CREATE", "UPDATE"], resources = ["pods"] }]
      }
      validations = [
        {
          expression = "object.spec.?nodeName.orValue('') != 'lab72' && !object.spec.?tolerations.orValue([]).exists(t, t.?key.orValue('') in ['', 'node-role.kubernetes.io/control-plane'])"
          message    = "Test pods must stay on the workers. Control plane and blanket tolerations are reserved."
        }
      ]
    }
  }
}

resource "kubernetes_manifest" "worker_only_binding" {
  manifest = {
    apiVersion = "admissionregistration.k8s.io/v1"
    kind       = "ValidatingAdmissionPolicyBinding"
    metadata   = { name = "lab-workers-only" }
    spec = {
      policyName        = kubernetes_manifest.worker_only.manifest.metadata.name
      validationActions = ["Deny"]
      matchResources = {
        namespaceSelector = {
          matchExpressions = [{ key = "kubernetes.io/metadata.name", operator = "In", values = ["runs", "desktops", "nightly-providers"] }]
        }
      }
    }
  }
}
