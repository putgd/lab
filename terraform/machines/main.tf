# Everything a machine needs to install itself and join the cluster. Nothing here talks to a machine:
# it renders files into build/usb, and usb/build.sh puts them on the stick.

terraform {
  required_version = ">= 1.11"

  required_providers {
    butane = {
      source  = "poseidon/butane"
      version = "0.15.0"
    }
    local = {
      source  = "hashicorp/local"
      version = "~> 2.5"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
  }

  backend "s3" {
    bucket       = "putgd-lab-terraform-state"
    key          = "machines/terraform.tfstate"
    region       = "us-east-2"
    encrypt      = true
    use_lockfile = true
  }
}

locals {
  machine_ips = { for name, machine in var.machines : name => machine.ip != null ? machine.ip : lookup(var.reserved_ips, name, null) }
  server_ip   = one([for name, machine in var.machines : local.machine_ips[name] if machine.role == "server"])
  k3s_url     = "https://github.com/k3s-io/k3s/releases/download/${urlencode(var.k3s.version)}/k3s"

  # The stick finds a machine by its network card: aa:bb:cc:dd:ee:ff is the file aa-bb-cc-dd-ee-ff.
  card = { for name, mac in var.macs : name => replace(lower(mac), ":", "-") }

  k3s_config = {
    for name, m in var.machines : name => {
      server = yamlencode({
        token       = random_password.token["server"].result
        agent-token = random_password.token["agent"].result
        node-ip     = local.machine_ips[name]
        node-taint  = ["node-role.kubernetes.io/control-plane:NoSchedule"]
        disable     = ["traefik", "servicelb"]
      })
      agent = yamlencode({
        server  = "https://${local.server_ip}:6443"
        token   = random_password.token["agent"].result
        node-ip = local.machine_ips[name]
      })
    }[m.role]
  }
}

resource "random_password" "token" {
  for_each = toset(["server", "agent"])
  length   = 48
  special  = false
}

resource "tls_private_key" "host" {
  for_each  = var.machines
  algorithm = "ED25519"
}

data "butane_config" "machine" {
  for_each = var.machines
  strict   = true

  content = templatefile("${path.module}/machine.bu", {
    name       = each.key
    role       = each.value.role
    update_day = each.value.update_day
    ssh_key    = var.ssh_key
    host_key   = tls_private_key.host[each.key].private_key_openssh
    k3s_url    = local.k3s_url
    k3s_sha256 = var.k3s.sha256
    k3s_config = local.k3s_config[each.key]
  })
}

data "butane_config" "stick" {
  strict = true

  content = templatefile("${path.module}/stick.bu", {
    machines = {
      for name, m in var.machines : local.card[name] => {
        disk   = m.disk
        config = data.butane_config.machine[name].rendered
      } if contains(var.stick, name)
    }
  })
}

resource "local_sensitive_file" "stick" {
  filename        = "${path.root}/../../build/usb/stick.ign"
  file_permission = "0600"
  content         = data.butane_config.stick.rendered
}

resource "local_file" "known_hosts" {
  filename        = "${path.root}/../../build/known_hosts"
  file_permission = "0644"
  content = join("", [
    for name, ip in local.machine_ips : "${name},${ip} ${tls_private_key.host[name].public_key_openssh}"
  ])
}
