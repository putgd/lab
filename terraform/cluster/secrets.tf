# External Secrets copies the lab's test logins from AWS Secrets Manager into Kubernetes secrets, for the
# namespaces listed in secret-store/. A namespace asks for the fields it needs with an ExternalSecret.
# The login itself is made in terraform/secrets.

data "aws_secretsmanager_secret" "test_logins" {
  name = "putgd-lab/test-logins"
}

# This key can read that one secret and do nothing else in AWS.
resource "aws_iam_user" "external_secrets" {
  name = "putgd-lab-external-secrets"
}

resource "aws_iam_user_policy" "external_secrets" {
  name = "read-test-logins"
  user = aws_iam_user.external_secrets.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "secretsmanager:GetSecretValue"
      Resource = data.aws_secretsmanager_secret.test_logins.arn
    }]
  })
}

resource "aws_iam_access_key" "external_secrets" {
  user = aws_iam_user.external_secrets.name
}

resource "kubernetes_namespace_v1" "external_secrets" {
  metadata { name = "external-secrets" }
}

resource "kubernetes_secret_v1" "aws_key" {
  metadata {
    name      = "aws-key"
    namespace = kubernetes_namespace_v1.external_secrets.metadata[0].name
  }
  data = {
    id     = aws_iam_access_key.external_secrets.id
    secret = aws_iam_access_key.external_secrets.secret
  }
}

resource "helm_release" "external_secrets" {
  name       = "external-secrets"
  namespace  = kubernetes_namespace_v1.external_secrets.metadata[0].name
  repository = "https://charts.external-secrets.io"
  chart      = "external-secrets"
  version    = "3.0.0"

  values = [yamlencode({
    global = {
      nodeSelector = local.on_server.node_selector
      tolerations  = [{ key = local.on_server.toleration, operator = "Exists", effect = "NoSchedule" }]
    }
    # Only reading is used here, so the parts that write to AWS or make passwords stay off.
    crds = {
      createClusterExternalSecret = false
      createClusterGenerator      = false
      createClusterPushSecret     = false
      createPushSecret            = false
    }
    processClusterExternalSecret = false
    processClusterGenerator      = false
    processClusterPushSecret     = false
    processPushSecret            = false
  })]
}

# A chart of our own, because Terraform can't plan a store before External Secrets has added that type.
resource "helm_release" "secret_store" {
  name       = "secret-store"
  namespace  = kubernetes_namespace_v1.external_secrets.metadata[0].name
  chart      = "${path.module}/secret-store"
  version    = yamldecode(file("${path.module}/secret-store/Chart.yaml")).version
  depends_on = [helm_release.external_secrets, kubernetes_secret_v1.aws_key, kubernetes_namespace_v1.nightly, kubernetes_namespace_v1.providers]
}
