# Desktops that always run, if there are any. Tests start their own from the same chart.

resource "kubernetes_namespace_v1" "desktops" {
  metadata { name = "desktops" }
}

resource "helm_release" "desktop" {
  for_each   = var.desktops
  name       = each.key
  namespace  = kubernetes_namespace_v1.desktops.metadata[0].name
  chart      = "${path.module}/../../charts/desktop"
  values     = [yamlencode(each.value)]
  timeout    = 180
  depends_on = [kubernetes_daemon_set_v1.gpu]
}
