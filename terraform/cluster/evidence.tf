# Store only metadata here. Neither the deploy key nor the reader's access key enters Terraform.
resource "aws_secretsmanager_secret" "evidence" {
  name                    = "putgd-lab/nightly-evidence"
  description             = "Repository-only deploy key for nightly evidence"
  recovery_window_in_days = 30
  lifecycle { prevent_destroy = true }
}

resource "aws_iam_user" "evidence" {
  name = "putgd-lab-evidence-reader"
}

resource "aws_iam_user_policy" "evidence" {
  name = "fetch-current-evidence"
  user = aws_iam_user.evidence.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "secretsmanager:GetSecretValue"
      Resource = aws_secretsmanager_secret.evidence.arn
      Condition = {
        StringEquals = { "secretsmanager:VersionStage" = "AWSCURRENT" }
      }
    }]
  })
}

resource "kubernetes_config_map_v1" "evidence" {
  metadata {
    name      = "fetch-evidence-key"
    namespace = kubernetes_namespace_v1.nightly.metadata[0].name
  }
  data = { "fetch_key.py" = file("${path.module}/../../nightly/fetch_key.py") }
}
