# Shared NixOS 26.11 headless container configuration for put.gd lab desktops.
# Reuses scripts and configs from images/common/files and images/kde/files (copied into ./common and ./kde).
{ config, lib, pkgs, modulesPath, ... }:
let
  pythonEnv = pkgs.python3.withPackages (p: [
    p.pygobject3
    p.pyatspi
    p.dbus-python
    p.pillow
    p.pyqt6
    p.pycairo
    p.zxing-cpp
  ]);

  gstGood = pkgs.gst_all_1.gst-plugins-good.override { gtkSupport = true; };
  gstPlugins = with pkgs.gst_all_1; [
    (lib.getLib gstreamer)
    gst-plugins-base
    gstGood
    gst-plugins-bad
    gst-plugins-ugly
    gst-libav
    pkgs.pipewire
  ];

  giTypelibPath = lib.makeSearchPath "lib/girepository-1.0" [
    (lib.getLib pkgs.glib)
    pkgs.gobject-introspection
    pkgs.at-spi2-core
    (lib.getLib pkgs.at-spi2-core)
    pkgs.gtk3
    pkgs.gtk4
    pkgs.pango.out
    pkgs.gdk-pixbuf
    pkgs.harfbuzz
    pkgs.graphene
    pkgs.gst_all_1.gstreamer.out
    pkgs.gst_all_1.gst-plugins-base.out
  ];
  gstPluginPath = lib.makeSearchPath "lib/gstreamer-1.0" gstPlugins;

  tesseractLangs = pkgs.tesseract.override {
    enableLanguages = [ "eng" "deu" "fra" ];
  };

  firefoxPolicy = builtins.fromJSON (builtins.readFile ./common/etc/firefox/policies/policies.json);

  labInit = pkgs.runCommand "lab-init" { } ''
    install -Dm755 ${./common/usr/local/sbin/lab-init} $out/bin/lab-init
  '';

  labPutgd = pkgs.runCommand "lab-putgd" { } ''
    install -Dm755 ${./common/usr/local/bin/lab-putgd} $out/bin/lab-putgd
  '';

  labVncCheck = pkgs.runCommand "lab-vnc-check" { } ''
    install -Dm755 ${./kde/usr/local/bin/lab-vnc-check} $out/bin/lab-vnc-check
  '';

  labWallScreens = pkgs.runCommand "lab-wall-screens" { } ''
    install -Dm755 ${./common/usr/local/bin/lab-wall-screens} $out/bin/lab-wall-screens
  '';
in
{
  imports = [
    "${modulesPath}/virtualisation/docker-image.nix"
  ];

  # Run inside an unprivileged pod with SYS_ADMIN and SYS_NICE:
  # - Skip read-only bind-remount of /nix/store so lab-init can install Nix packages at start.
  # - Leave kubelet's bind-mounted /etc/resolv.conf, /etc/hosts and /etc/hostname alone.
  boot.nixStoreMountOpts = [ ];
  boot.postBootCommands = lib.mkForce ''
    mkdir -p /run/systemd /var/log
    echo kubernetes > /run/systemd/container
  '';
  boot.systemdExecutable = "${labInit}/bin/lab-init";

  networking.hostName = "nixos-lab";
  networking.firewall.enable = false;
  networking.useDHCP = false;
  networking.useNetworkd = false;
  networking.resolvconf.enable = false;
  environment.etc."hosts".enable = false;
  environment.etc."hostname".enable = false;
  system.installer.channel.enable = false;

  i18n.defaultLocale = "en_US.UTF-8";
  time.timeZone = "UTC";

  # docker-image.nix imports profiles/minimal.nix which turns XDG support off.
  xdg.autostart.enable = true;
  xdg.icons.enable = true;
  xdg.mime.enable = true;
  xdg.sounds.enable = true;

  hardware.graphics = {
    enable = true;
    extraPackages = with pkgs; [ intel-media-driver ];
  };
  programs.fuse.enable = true;
  programs.firefox = {
    enable = true;
    policies = firefoxPolicy.policies;
  };

  qt.enable = true;
  security.polkit.enable = true;
  services.dbus.enable = true;
  services.pipewire = {
    enable = true;
    pulse.enable = true;
    alsa.enable = true;
  };
  services.gnome.gnome-keyring.enable = true;
  services.gnome.at-spi2-core.enable = true;

  # Drop gnome-keyring's cap_ipc_lock capability: the pod doesn't grant CAP_IPC_LOCK, so executing
  # a file-capability wrapper with it fails with EPERM. Keep the wrapper path itself because NixOS's
  # org.freedesktop.secrets D-Bus service executes /run/wrappers/bin/gnome-keyring-daemon.
  security.wrappers.gnome-keyring-daemon.capabilities = lib.mkForce "";

  # Never sleep or blank.
  systemd.targets.sleep.enable = false;
  systemd.targets.suspend.enable = false;
  systemd.targets.hibernate.enable = false;
  systemd.targets.hybrid-sleep.enable = false;

  # AppImage support (matching put.gd's packaging/nix/appimage.nix) plus GI/GStreamer/VA-API paths.
  environment.sessionVariables = {
    XKB_CONFIG_ROOT = "${pkgs.xkeyboard-config}/share/X11/xkb";
    GI_TYPELIB_PATH = giTypelibPath;
    GST_PLUGIN_SYSTEM_PATH_1_0 = gstPluginPath;
    LIBVA_DRIVERS_PATH = "/run/opengl-driver/lib/dri";
  };
  programs.nix-ld = {
    enable = true;
    libraries = with pkgs; [
      libglvnd libx11 libxcb wayland
      libdrm libgbm libva pipewire
      fontconfig freetype fribidi harfbuzz
      e2fsprogs gmp libgpg-error
      glib libsecret
    ];
  };

  nix.settings = {
    sandbox = false;
    experimental-features = [ "nix-command" "flakes" ];
    substituters = [ "https://cache.nixos.org" "https://putgd.cachix.org" ];
    trusted-public-keys = [
      "cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY="
      "putgd.cachix.org-1:+oejJEmBvrMmbYFKuDmumlKjeWm3P3+AWiiFTr7Y0oI="
    ];
  };

  users.mutableUsers = true;
  users.groups.lab = { gid = 1000; };
  users.users.lab = {
    isNormalUser = true;
    uid = 1000;
    group = "lab";
    extraGroups = [ "video" "render" "audio" "input" ];
    home = "/home/lab";
    createHome = true;
    initialPassword = "lab";
  };

  # Real PAM login for headless desktop sessions, loading NixOS's /etc/pam/environment.
  security.pam.services.lab-session.text = ''
    auth      sufficient ${pkgs.pam}/lib/security/pam_permit.so
    account   required   ${pkgs.pam}/lib/security/pam_permit.so
    session   required   ${pkgs.pam}/lib/security/pam_env.so conffile=/etc/pam/environment readenv=0
    session   required   ${pkgs.pam}/lib/security/pam_unix.so
    session   required   ${config.systemd.package}/lib/security/pam_systemd.so
  '';

  # Reuse common lab systemd units and autostart entry directly.
  systemd.defaultUnit = lib.mkForce "lab.target";
  systemd.units."lab.target".text = builtins.readFile ./common/etc/systemd/system/lab.target;
  systemd.units."lab-test.service".text = (builtins.readFile ./common/etc/systemd/system/lab-test.service) + ''

    [Service]
    Environment=PATH=/home/lab/.local/bin:/home/lab/.nix-profile/bin:/nix/var/nix/profiles/default/bin:/run/wrappers/bin:/run/current-system/sw/bin:/usr/local/bin:/usr/bin PYTHONUNBUFFERED=1
  '';
  systemd.units."lab-network-files.service".text = (builtins.readFile ./common/etc/systemd/system/lab-network-files.service) + ''

    [Service]
    Environment=PATH=/run/current-system/sw/bin
  '';
  environment.etc."environment.d/60-lab.conf".source = ./common/etc/environment.d/60-lab.conf;
  environment.etc."xdg/autostart/putgd-lab.desktop".source = ./common/etc/xdg/autostart/putgd-lab.desktop;

  # Wait until the desktop owns the StatusNotifier tray host so put.gd starts quietly in the tray
  # instead of opening its Settings window on startup.
  systemd.user.units."app-putgd\\x2dlab@autostart.service" = {
    overrideStrategy = "asDropin";
    text = ''
      [Service]
      ExecStartPre=${pkgs.coreutils}/bin/timeout 20 ${pkgs.bash}/bin/sh -c 'until ${pkgs.systemd}/bin/busctl --user status org.kde.StatusNotifierWatcher >/dev/null 2>&1; do sleep 0.1; done'
    '';
  };

  # Disable/mask services that don't apply in a container.
  systemd.oomd.enable = false;
  services.resolved.enable = false;
  security.rtkit.enable = lib.mkForce false;
  services.colord.enable = lib.mkForce false;
  systemd.units."systemd-oomd.service".enable = lib.mkForce false;
  systemd.units."systemd-resolved.service".enable = lib.mkForce false;
  systemd.units."systemd-networkd.service".enable = lib.mkForce false;

  # Unlocked default keyring (writable copy so secret-tool store works),
  # /usr/bin/python3 for test scripts (#!/usr/bin/python3), and /usr/local/bin/lab-vnc-check.
  systemd.tmpfiles.rules = [
    "d /usr/bin 0755 root root -"
    "L+ /usr/bin/python3 - - - - ${pythonEnv}/bin/python3"
    "d /usr/local/bin 0755 root root -"
    "L+ /usr/local/bin/lab-vnc-check - - - - ${labVncCheck}/bin/lab-vnc-check"
    "L+ /usr/local/bin/lab-wall-screens - - - - ${labWallScreens}/bin/lab-wall-screens"
    "d /home/lab/.config 0755 lab lab -"
    "d /home/lab/.local 0700 lab lab -"
    "d /home/lab/.local/share 0700 lab lab -"
    "d /home/lab/.local/share/keyrings 0700 lab lab -"
    "C+ /home/lab/.local/share/keyrings/default 0600 lab lab - ${./kde/etc/skel/.local/share/keyrings/default}"
    "C+ /home/lab/.local/share/keyrings/login.keyring 0600 lab lab - ${./kde/etc/skel/.local/share/keyrings/login.keyring}"
  ];

  # Shared session environment for tests running beside the desktop.
  environment.etc."lab/session.env".text = ''
    LANG=en_US.UTF-8
    GI_TYPELIB_PATH=${giTypelibPath}
    GST_PLUGIN_SYSTEM_PATH_1_0=${gstPluginPath}
    XKB_CONFIG_ROOT=${pkgs.xkeyboard-config}/share/X11/xkb
    LD_LIBRARY_PATH=${lib.makeLibraryPath [ pkgs.libei pkgs.libxkbcommon ]}
  '';

  environment.systemPackages = with pkgs; [
    labPutgd
    labVncCheck
    labWallScreens
    pythonEnv
    libsecret
    chromium
    glib
    dbus
    libnotify
    iproute2
    procps
    mesa-demos
    libva-utils
    pipewire
    wireplumber
    pulseaudio
    ffmpeg
    gst_all_1.gstreamer
    gst_all_1.gst-plugins-base
    gstGood
    gst_all_1.gst-plugins-bad
    gst_all_1.gst-plugins-ugly
    gst_all_1.gst-libav
    at-spi2-core
    wl-clipboard
    xclip
    zbar
    zxing-cpp
    tesseractLangs
    gtk3
    gtk4
    kdePackages.qtkeychain
    xdotool
    xprop
    xwininfo
    xrandr
    xdg-utils
    xdg-user-dirs
    curl
    jq
    libei
    libxkbcommon
  ];

  fonts.packages = with pkgs; [
    noto-fonts
    noto-fonts-color-emoji
  ];

  system.stateVersion = "26.11";
}
