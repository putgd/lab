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

variable "nightly_version" {
  description = "The image tag that images/build.sh printed for nightly."
  type        = string
}

variable "desktops" {
  description = "The desktops that are always on the wall."
  type = map(object({
    title = string
    image = string # what images/build.sh printed, as NAME:TAG
    putgd = string # what images/putgd.sh printed
  }))
}

variable "desktops_per_worker" {
  # With 10 on the largest worker, checks finish no faster than with 8, and recordings start to drop pictures (#109).
  description = "How many containers may use one worker's GPU at once."
  type        = number
  default     = 8
  validation {
    condition     = var.desktops_per_worker >= 1 && floor(var.desktops_per_worker) == var.desktops_per_worker
    error_message = "desktops_per_worker must be a whole number, at least 1."
  }
}

variable "workers_without_gpu" {
  # The graphics card of lab69 hung 82 times from Dec 29 to 31, 2026. Each time a desktop there could lose its picture or
  # its whole session. lab70 and lab74 have the same card and kernel, and no hang in their logs of those days (#109).
  description = "Workers that offer neither their GPU nor FUSE, so no desktop starts there. Builds and other jobs still do."
  type        = set(string)
  default     = ["lab69"]
  validation {
    condition     = alltrue([for name in var.workers_without_gpu : can(regex("^lab[0-9]+$", name))])
    error_message = "workers_without_gpu must hold names of workers, such as lab69."
  }
}
