variable "machines" {
  description = "Every machine in the lab. Supply its card and any omitted IP in macs.auto.tfvars."

  type = map(object({
    role       = string           # server or agent
    ip         = optional(string) # router reservation, or supplied in reserved_ips
    disk       = string           # erased by the stick; never /dev/sdX, because a stick can take that name
    update_day = string           # when CoreOS may update and reboot, 20:00 to 22:00 UTC
  }))

  validation {
    condition     = length([for m in var.machines : m if m.role == "server"]) == 1
    error_message = "Exactly one machine must have the role server."
  }

  validation {
    condition     = alltrue([for m in var.machines : contains(["server", "agent"], m.role)])
    error_message = "A role is server or agent."
  }

  validation {
    condition     = alltrue([for machine in var.machines : machine.ip == null || can(cidrnetmask("${machine.ip}/32"))])
    error_message = "Each inline IP must be an IPv4 address."
  }
}

variable "reserved_ips" {
  description = "Router reservations for entries without an inline IP. Keep them in macs.auto.tfvars."
  type        = map(string)
  default     = {}

  validation {
    condition     = toset(keys(var.reserved_ips)) == toset([for name, machine in var.machines : name if machine.ip == null])
    error_message = "Supply a reserved IP for each machine that has no inline IP."
  }

  validation {
    condition     = alltrue([for ip in var.reserved_ips : can(cidrnetmask("${ip}/32"))])
    error_message = "Each reserved IP must be an IPv4 address."
  }

  validation {
    condition     = length(distinct(concat([for machine in var.machines : machine.ip if machine.ip != null], values(var.reserved_ips)))) == length(var.machines)
    error_message = "Every machine must have a distinct reserved IP."
  }
}

variable "macs" {
  description = "Network card of each machine, by name. In macs.auto.tfvars, which is not committed: this repository is public."
  type        = map(string)

  validation {
    condition     = alltrue([for mac in var.macs : can(regex("^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$", mac))])
    error_message = "Write a card as aa:bb:cc:dd:ee:ff."
  }

  validation {
    condition     = toset(keys(var.macs)) == toset(keys(var.machines))
    error_message = "Every machine needs exactly one entry here, under the same name."
  }

  validation {
    condition     = length(distinct([for mac in values(var.macs) : lower(mac)])) == length(var.macs)
    error_message = "Every machine must have a distinct network card address."
  }
}

variable "stick" {
  description = "The machines that the USB stick may erase and install. It refuses every other one. Empty between installs."
  type        = set(string)

  validation {
    condition     = length(setsubtract(var.stick, keys(var.machines))) == 0
    error_message = "Name only machines from the list."
  }
}

variable "k3s" {
  description = "The k3s release, and the SHA-256 of its k3s file from sha256sum-amd64.txt."

  type = object({
    version = string
    sha256  = string
  })
}

variable "ssh_key" {
  description = "The public key that may log in as core."
  type        = string
}
