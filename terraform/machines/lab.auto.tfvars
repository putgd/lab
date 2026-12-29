machines = {
  lab72 = {
    role       = "server"
    ip         = "192.168.68.72"
    disk       = "/dev/disk/by-path/pci-0000:00:17.0-ata-1"
    update_day = "Sat"
  }
  lab66 = {
    role       = "agent"
    ip         = "192.168.68.66"
    disk       = "/dev/disk/by-path/pci-0000:03:00.0-nvme-1"
    update_day = "Sun"
  }
  lab71 = {
    role       = "agent"
    ip         = "192.168.68.71"
    disk       = "/dev/disk/by-path/pci-0000:01:00.0-nvme-1"
    update_day = "Fri"
  }
  lab74 = {
    role       = "agent"
    ip         = "192.168.68.74"
    disk       = "/dev/disk/by-path/pci-0000:00:17.0-ata-1"
    update_day = "Thu"
  }
  lab69 = {
    role       = "agent"
    disk       = "/dev/disk/by-path/pci-0000:00:17.0-ata-1"
    update_day = "Tue"
  }
  lab70 = {
    role       = "agent"
    disk       = "/dev/disk/by-path/pci-0000:00:17.0-ata-1"
    update_day = "Wed"
  }
}

# Cleared for erasing right now. Empty between installs; a stick made then erases nothing.
stick = []

k3s = {
  version = "v1.37.4+k3s1"
  sha256  = "ad6b0a993104a25431e33689048daa021c446e0dbe084da22ab3efe4cea65107"
}

ssh_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMKCkxU9o2HXhQOrNaHtQMBQQk8Dqe5I2njpIcX/list"
