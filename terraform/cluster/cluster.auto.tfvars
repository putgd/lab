wall_version  = "1eaa9792f6a9"
gnome_version = "6436f042ed45"

builders = {
  f44 = {
    name     = "Fedora 44 GNOME"
    ip       = "192.168.68.70"
    user     = "patrick"
    vnc      = 5901
    host_key = "AAAAC3NzaC1lZDI1NTE5AAAAINDKwVAXWrKxYV79XfKwdg7Vnuus6sCMW7iuF+jQ9yJv"
  }
  d69 = {
    name     = "Debian 13 KDE Plasma"
    ip       = "192.168.68.69"
    user     = "patrick"
    vnc      = 5900
    host_key = "AAAAC3NzaC1lZDI1NTE5AAAAIMm75inBQTTvjJW4gQE9a/lEpPtcpE2NQmyvmcGxc+5C"
  }
  m74 = {
    name     = "Linux Mint 22.3 Cinnamon"
    ip       = "192.168.68.74"
    user     = "patrick"
    vnc      = 5900
    host_key = "AAAAC3NzaC1lZDI1NTE5AAAAIO8ynGOK9vXHqu9fZ1qMzxKxIL5ghkPATvMIhLjevx/0"
  }
  aurora-amd = {
    name     = "Aurora KDE Plasma"
    ip       = "192.168.68.71"
    user     = "patrick"
    vnc      = 5900
    host_key = "AAAAC3NzaC1lZDI1NTE5AAAAINiNf1Q72c7CeiVuNlEkk4jO+MecQkRi+BUOd0d5A8Pt"
  }
}
