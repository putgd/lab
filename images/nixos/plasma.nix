# NixOS 26.11 KDE Plasma 6 Wayland headless desktop.
{ lib, pkgs, krfbWholeScreen, ... }:
{
  # What this adds to krfb is explained in the file itself.
  _module.args.krfbWholeScreen = pkgs.runCommandCC "krfb-whole-screen.so" { } "cc -shared -fPIC -O2 -o $out ${./krfb-whole-screen.c}";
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
    kdePackages.krfb
    x11vnc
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

  # Ensure PipeWire's PulseAudio sink is active at login before tests connect.
  systemd.user.services.pipewire-pulse.wantedBy = [ "graphical-session.target" ];

  # Serve the Plasma Wayland screen on VNC port 5900 via krfb + x11vnc (same stack as images/kde,
  # keeping KWin's virtual output at 1920x1080 instead of resizing it to 1280x720 as w0vncserver did).
  systemd.user.units."lab-vnc.service" = {
    wantedBy = [ "graphical-session.target" ];
    text = ''
      [Unit]
      Description=KDE's own VNC server, for one local client
      PartOf=graphical-session.target
      After=graphical-session.target
      StartLimitIntervalSec=0

      [Service]
      ExecStartPre=${pkgs.glib.bin}/bin/gdbus call --session --dest org.freedesktop.impl.portal.PermissionStore --object-path /org/freedesktop/impl/portal/PermissionStore --method org.freedesktop.impl.portal.PermissionStore.SetPermission kde-authorized true remote-desktop org.kde.krfb "['yes']"
      ExecStartPre=${pkgs.glib.bin}/bin/gdbus call --session --dest org.freedesktop.impl.portal.PermissionStore --object-path /org/freedesktop/impl/portal/PermissionStore --method org.freedesktop.impl.portal.PermissionStore.SetPermission kde-authorized true remote-desktop "" "['yes']"
      ExecStart=${pkgs.coreutils}/bin/env LD_PRELOAD=${krfbWholeScreen} ${pkgs.kdePackages.krfb}/bin/krfb --nodialog
      ExecStartPost=${pkgs.coreutils}/bin/timeout 3 ${pkgs.bash}/bin/sh -c "until ${pkgs.pipewire}/bin/pw-cli ls Node | ${pkgs.gnugrep}/bin/grep -q 'krfb'; do sleep 0.2; done"
      TimeoutStopSec=5
      Restart=always
      RestartSec=1
    '';
  };

  systemd.user.units."lab-vnc-share.service" = {
    wantedBy = [ "graphical-session.target" ];
    text = ''
      [Unit]
      Description=Pass the screen on to any number of viewers, on port 5900
      PartOf=graphical-session.target
      After=graphical-session.target lab-vnc.service
      StartLimitIntervalSec=0

      [Service]
      Environment=X11VNC_REFLECT_PASSWORD=lab
      ExecStartPre=${pkgs.bash}/bin/sh -c "until ${pkgs.pipewire}/bin/pw-cli ls Node | ${pkgs.gnugrep}/bin/grep -q 'krfb'; do sleep 0.2; done"
      Environment=PATH=${lib.makeBinPath [ pkgs.x11vnc pkgs.glibc.bin pkgs.coreutils pkgs.gnused pkgs.gnugrep ]}
      ExecStart=${pkgs.bash}/bin/bash ${./common/usr/local/bin/lab-lossless-vnc} -reflect 127.0.0.1:5901 -rfbport 5900 -shared -forever -nopw -quiet
      ExecStartPost=/usr/local/bin/lab-vnc-check
      TimeoutStopSec=5
      Restart=always
      RestartSec=1
    '';
  };

  # Disable lock screen, KWallet wizard, session restore, welcome app, and crash dialogs.
  systemd.user.units."plasma-powerdevil.service".enable = lib.mkForce false;
  systemd.user.units."plasma-restoresession.service".enable = lib.mkForce false;
  systemd.user.units."plasma-startupsound.service".enable = lib.mkForce false;
  systemd.user.units."drkonqi-coredump-launcher.socket".enable = lib.mkForce false;
  systemd.user.units."drkonqi-coredump-pickup.service".enable = lib.mkForce false;

  systemd.tmpfiles.rules = [
    "C+ /home/lab/.config/krfbrc 0600 lab lab - ${./kde/etc/skel/.config/krfbrc}"
    "C+ /home/lab/.config/kscreenlockerrc 0644 lab lab - ${./kde/etc/skel/.config/kscreenlockerrc}"
    "C+ /home/lab/.config/ksmserverrc 0644 lab lab - ${./kde/etc/skel/.config/ksmserverrc}"
    "C+ /home/lab/.config/ksplashrc 0644 lab lab - ${./kde/etc/skel/.config/ksplashrc}"
    "C+ /home/lab/.config/kwalletrc 0644 lab lab - ${./kde/etc/skel/.config/kwalletrc}"
    "C+ /home/lab/.config/plasma-welcomerc 0644 lab lab - ${./kde/etc/skel/.config/plasma-welcomerc}"
    "C+ /home/lab/.config/kded6rc 0644 lab lab - ${pkgs.writeText "kded6rc" ''
      [General]
      CheckUpdates=false

      [Module-smart]
      autoload=false

      [Module-freespacenotifier]
      autoload=false

      [Module-kded_plasma_welcome]
      autoload=false
    ''}"
  ];

  environment.etc."lab/session.env".text = ''
    WAYLAND_DISPLAY=wayland-1
    DISPLAY=:0
    XDG_CURRENT_DESKTOP=KDE
    XDG_SESSION_TYPE=wayland
  '';
}
