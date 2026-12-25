variable "builders" {
  description = "The old build machines on the wall. Remove one when it is reinstalled as a cluster machine."
  type = map(object({
    name     = string
    ip       = string
    user     = string
    vnc      = number # the desktop's VNC port on that machine's loopback address
    host_key = string # ssh-ed25519
  }))
}

variable "wall_version" {
  description = "The image tag that images/build.sh printed for wall."
  type        = string
}

variable "gnome_version" {
  description = "The image tag that images/build.sh printed for images/gnome."
  type        = string
}
