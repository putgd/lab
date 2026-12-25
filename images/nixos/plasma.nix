# NixOS 26.11 KDE Plasma 6 Wayland headless desktop.
{ lib, pkgs, ... }:
let
  w0vncDesktop = pkgs.writeTextDir "share/applications/org.tigervnc.w0vncserver.desktop" ''
    [Desktop Entry]
    Type=Application
    Name=put.gd lab VNC server
    Exec=${pkgs.tigervnc}/bin/w0vncserver
    Icon=preferences-desktop-remote-desktop
    NoDisplay=true
  '';
in
{
  services.desktopManager.plasma6 = {
    enable = true;
    enableQt5Integration = false;
  };
  services.orca.enable = false;
  powerManagement.enable = false;

  environment.plasma6.excludePackages = with pkgs.kdePackages; [
    elisa gwenview okular ark khelpcenter spectacle krdp
    plasma-keyboard qtvirtualkeyboard plasma-browser-integration
    kate baloo-widgets dolphin-plugins
  ];

  # Drop wrappers that ask for capabilities the lab pod doesn't grant (CAP_PERFMON, CAP_NET_RAW).
  security.wrappers.ksystemstats_intel_helper.enable = lib.mkForce false;
  security.wrappers.ksgrd_network_helper.enable = lib.mkForce false;

  environment.systemPackages = with pkgs; [
    tigervnc
    w0vncDesktop
    libei
  ];

  # Headless Plasma 6 session for lab on lab.target.
  # Use systemd.units directly so NixOS doesn't inject a stripped PATH over pam_env's /etc/pam/environment.
  systemd.units."lab-plasma.service" = {
    wantedBy = [ "lab.target" ];
    text = ''
      [Unit]
      Description=Headless KDE Plasma Wayland session for lab
      After=systemd-user-sessions.service dbus.service

      [Service]
      User=lab
      PAMName=lab-session
      Environment=XDG_SESSION_TYPE=wayland
      Environment=XDG_SESSION_CLASS=user
      Environment=XDG_SESSION_DESKTOP=KDE
      Environment=XDG_CURRENT_DESKTOP=KDE
      Environment=DESKTOP_SESSION=plasma
      Environment=USER=lab
      ExecStart=${pkgs.kdePackages.plasma-workspace}/bin/startplasma-wayland
      Restart=always
      RestartSec=1
    '';
  };

  # Give KWin one 1920x1080 virtual screen with no physical monitor.
  # Pure drop-in via systemd.user.units so KWin keeps the session's PATH (/run/wrappers/bin, /run/current-system/sw/bin).
  systemd.user.units."plasma-kwin_wayland.service" = {
    overrideStrategy = "asDropin";
    text = ''
      [Service]
      ExecStart=
      ExecStart=${pkgs.kdePackages.kwin}/bin/kwin_wayland_wrapper --xwayland --virtual --width 1920 --height 1080
    '';
  };

  # Serve the Plasma Wayland screen on VNC port 5900 without a password, for any number of viewers.
  # Unit name matches the .desktop app id so KDE's RemoteDesktop portal accepts the pre-authorized permission.
  systemd.user.services."app-org.tigervnc.w0vncserver" = {
    description = "Serve the Plasma Wayland screen on VNC port 5900";
    partOf = [ "graphical-session.target" ];
    after = [ "graphical-session.target" "plasma-kwin_wayland.service" ];
    wantedBy = [ "graphical-session.target" ];
    unitConfig.StartLimitIntervalSec = 0;
    serviceConfig = {
      ExecStartPre = "${pkgs.glib.bin}/bin/gdbus call --session --dest org.freedesktop.impl.portal.PermissionStore"
        + " --object-path /org/freedesktop/impl/portal/PermissionStore"
        + " --method org.freedesktop.impl.portal.PermissionStore.SetPermission"
        + " kde-authorized true remote-desktop org.tigervnc.w0vncserver \"['yes']\"";
      ExecStart = "${pkgs.tigervnc}/bin/w0vncserver -interface=0.0.0.0 -UseIPv6=0"
        + " -rfbport=5900 -SecurityTypes=None -AlwaysShared -DisconnectClients=0 -RememberDisplayChoice=Always";
      ExecStartPost = "/usr/local/bin/lab-vnc-check";
      Restart = "always";
      RestartSec = 1;
    };
  };

  # Disable lock screen, KWallet wizard, session restore, welcome app, and crash dialogs.
  systemd.user.units."plasma-powerdevil.service".enable = lib.mkForce false;
  systemd.user.units."plasma-restoresession.service".enable = lib.mkForce false;
  systemd.user.units."plasma-startupsound.service".enable = lib.mkForce false;
  systemd.user.units."drkonqi-coredump-launcher.socket".enable = lib.mkForce false;
  systemd.user.units."drkonqi-coredump-pickup.service".enable = lib.mkForce false;

  systemd.tmpfiles.rules = [
    "C+ /home/lab/.config/kscreenlockerrc 0644 lab lab - ${./kde/etc/skel/.config/kscreenlockerrc}"
    "C+ /home/lab/.config/ksmserverrc 0644 lab lab - ${./kde/etc/skel/.config/ksmserverrc}"
    "C+ /home/lab/.config/kwalletrc 0644 lab lab - ${./kde/etc/skel/.config/kwalletrc}"
    "C+ /home/lab/.config/plasma-welcomerc 0644 lab lab - ${./kde/etc/skel/.config/plasma-welcomerc}"
  ];

  environment.etc."lab/session.env".text = ''
    # The test runs beside the desktop, not in it, and needs to find it.
    # KWin's kwin_wayland_wrapper skips wayland-0 and creates wayland-1.
    WAYLAND_DISPLAY=wayland-1
    DISPLAY=:0
    XDG_CURRENT_DESKTOP=KDE
    XDG_SESSION_TYPE=wayland
    GI_TYPELIB_PATH=${lib.getLib pkgs.glib}/lib/girepository-1.0
    LD_LIBRARY_PATH=${pkgs.libei}/lib
    XKB_CONFIG_ROOT=${pkgs.xkeyboard-config}/share/X11/xkb
  '';
}
