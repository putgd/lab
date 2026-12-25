# One authoritative copy of the three drive profiles. Neither Terraform nor External Secrets reads it.
resource "aws_secretsmanager_secret" "drives" {
  name                    = "putgd-lab/nightly-drive-sessions"
  description             = "Dedicated nightly keyring and put.gd profiles with exclusive checkout"
  recovery_window_in_days = 30
  lifecycle { prevent_destroy = true }
}

resource "aws_iam_user" "drives" {
  name = "putgd-nightly-drive-sessions"
}

resource "aws_iam_user_policy" "drives" {
  name = "checkout-and-return"
  user = aws_iam_user.drives.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue", "secretsmanager:PutSecretValue", "secretsmanager:UpdateSecretVersionStage", "secretsmanager:DescribeSecret"]
      Resource = aws_secretsmanager_secret.drives.arn
    }]
  })
}

resource "aws_iam_access_key" "drives" {
  user = aws_iam_user.drives.name
}

resource "kubernetes_secret_v1" "drives" {
  metadata {
    name      = "drive-access"
    namespace = kubernetes_namespace_v1.providers.metadata[0].name
  }
  data = {
    id     = aws_iam_access_key.drives.id
    secret = aws_iam_access_key.drives.secret
  }
}

resource "kubernetes_config_map_v1" "drive_transfer" {
  metadata {
    name      = "transfer"
    namespace = kubernetes_namespace_v1.providers.metadata[0].name
  }
  data = { "session.py" = file("${path.module}/../../nightly/providers/session.py") }
}
