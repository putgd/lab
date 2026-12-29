wall_version    = "5742fbfccc78"
nightly_version = "d9ca789a23de"

# Desktops that always run. None: a test starts its own and it goes when the test ends.
desktops = {}

builders = {
  d69 = {
    name     = "Debian 13 KDE Plasma"
    ip       = "192.168.68.69"
    user     = "patrick"
    vnc      = 5900
    host_key = "AAAAC3NzaC1lZDI1NTE5AAAAIMm75inBQTTvjJW4gQE9a/lEpPtcpE2NQmyvmcGxc+5C"
  }
}
