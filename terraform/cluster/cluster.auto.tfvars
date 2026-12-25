wall_version = "1eaa9792f6a9"

desktops = {
  gnome-rpm = {
    title = "GNOME on Fedora 45, RPM"
    image = "gnome:219d61539c69"
    putgd = "putgd:26.1224.11720-nightly-fedora45"
  }
  gnome-appimage = {
    title = "GNOME on Fedora 45, AppImage"
    image = "gnome:219d61539c69"
    putgd = "putgd:26.1224.11720-nightly-appimage"
  }
  kde-rpm = {
    title = "KDE Plasma on Fedora 45, RPM"
    image = "kde:92924831f672"
    putgd = "putgd:26.1224.11720-nightly-fedora45"
  }
  ubuntu-deb = {
    title = "GNOME on Ubuntu 26.04, DEB"
    image = "ubuntu:5570a3368309"
    putgd = "putgd:26.1224.11720-nightly-ubuntu26.04"
  }
  mint-deb = {
    title = "Cinnamon on Linux Mint 22.3, DEB"
    image = "mint:b24c43a5f913"
    putgd = "putgd:26.1224.11720-nightly-ubuntu24.04"
  }
}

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
}
