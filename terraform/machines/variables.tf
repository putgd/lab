variable "machines" {
  description = "Every machine in the lab. Adding one means a new entry here and its card in macs.auto.tfvars."

  type = map(object({
    role       = string # server or agent
    ip         = string # reserved for this machine in the router
    disk       = string # erased by the stick; never /dev/sdX, because a stick can take that name
    update_day = string # when CoreOS may update and reboot, 20:00 to 22:00 UTC
  }))

  validation {
    condition     = length([for m in var.machines : m if m.role == "server"]) == 1
    error_message = "Exactly one machine must have the role server."
  }

  validation {
    condition     = alltrue([for m in var.machines : contains(["server", "agent"], m.role)])
    error_message = "A role is server or agent."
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
}

variable "stick" {
  description = "The machines that the USB stick may erase and install. It refuses every other one."
  type        = set(string)

  validation {
    condition     = length(var.stick) > 0 && length(setsubtract(var.stick, keys(var.machines))) == 0
    error_message = "Name at least one machine, and only machines from the list."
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
