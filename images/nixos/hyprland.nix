# NixOS 26.11 Hyprland + Waybar Wayland headless desktop.
{ lib, pkgs, ... }:
let
  labHyprlandOutput = pkgs.writeShellScriptBin "lab-hyprland-output" ''
    # Replace the nested parent's WAYLAND-1 output with a single 1920x1080 headless output LAB.
    set -eu
    eval "$(${pkgs.systemd}/bin/systemctl --user show-environment | ${pkgs.gnugrep}/bin/grep -E '^(WAYLAND_DISPLAY|HYPRLAND_INSTANCE_SIGNATURE)=' | ${pkgs.gnused}/bin/sed 's/^/export /')"
    ${pkgs.hyprland}/bin/hyprctl output create headless LAB
    ${pkgs.hyprland}/bin/hyprctl eval 'hl.monitor({ output = "LAB", mode = "1920x1080@60", position = "0x0", scale = 1 })'
    ${pkgs.hyprland}/bin/hyprctl output remove WAYLAND-1
  '';
in
{
  programs.hyprland = {
    enable = true;
    withUWSM = true;
  };
  xdg.portal.extraPortals = [ pkgs.xdg-desktop-portal-gtk ];

  # Provide hyprpolkitagent's systemd user unit.
  systemd.packages = [ pkgs.hyprpolkitagent ];

  environment.systemPackages = with pkgs; [
    labHyprlandOutput
    kitty
    wofi
    waybar
    mako
    swaybg
    grim
    slurp
    wayvnc
    hyprpolkitagent
    nemo
    adwaita-icon-theme
    hicolor-icon-theme
    kdePackages.kwin
    kdePackages.dolphin
  ];

  fonts.packages = with pkgs; [
    font-awesome
    nerd-fonts.symbols-only
  ];

  # Headless Hyprland session via UWSM on lab.target.
  # Use systemd.units directly so NixOS doesn't inject a stripped PATH over pam_env's /etc/pam/environment.
  systemd.units."lab-hyprland.service" = {
    wantedBy = [ "lab.target" ];
    text = ''
      [Unit]
      Description=Headless Hyprland Wayland session for lab
      After=systemd-user-sessions.service dbus.service

      [Service]
      User=lab
      PAMName=lab-session
      Environment=XDG_SESSION_TYPE=wayland
      Environment=XDG_SESSION_CLASS=user
      Environment=XDG_SEAT=seat0
      Environment=XDG_SESSION_DESKTOP=Hyprland
      Environment=XDG_CURRENT_DESKTOP=Hyprland
      Environment=USER=lab
      ExecStart=${pkgs.bash}/bin/sh -c '${pkgs.systemd}/bin/systemctl --user daemon-reload 2>/dev/null || true; exec ${pkgs.uwsm}/bin/uwsm start -e -D Hyprland hyprland.desktop'
      Restart=always
      RestartSec=1
    '';
  };

  # Hyprland cannot start bare without a DRM master in an unprivileged pod; run it nested under an
  # invisible KWin virtual parent on its own private D-Bus session so no KDE service appears on the user bus.
  systemd.user.units."lab-parent-wayland.service" = {
    text = ''
      [Unit]
      Description=Invisible parent Wayland compositor for headless Hyprland
      PartOf=wayland-session@hyprland.desktop.target
      Before=wayland-wm@hyprland.desktop.service

      [Service]
      UnsetEnvironment=DBUS_SESSION_BUS_ADDRESS XDG_CURRENT_DESKTOP XDG_SESSION_DESKTOP WAYLAND_DISPLAY DISPLAY
      ExecStart=${pkgs.dbus}/bin/dbus-run-session -- ${pkgs.kdePackages.kwin}/bin/kwin_wayland --no-lockscreen --virtual --width 1920 --height 1080 --socket parent-0
      ExecStartPost=${pkgs.coreutils}/bin/timeout 10 ${pkgs.bash}/bin/sh -c 'until [ -S "$XDG_RUNTIME_DIR/parent-0" ]; do sleep 0.05; done'
      TimeoutStopSec=3
      Restart=on-failure
      RestartSec=1
    '';
  };

  systemd.user.units."wayland-wm@hyprland.desktop.service" = {
    overrideStrategy = "asDropin";
    text = ''
      [Unit]
      Requires=lab-parent-wayland.service
      After=lab-parent-wayland.service

      [Service]
      Environment=WAYLAND_DISPLAY=parent-0
    '';
  };

  systemd.user.units."wayland-session-waitenv.service" = {
    overrideStrategy = "asDropin";
    text = ''
      [Service]
      ExecStartPost=${labHyprlandOutput}/bin/lab-hyprland-output
    '';
  };

  # Ensure PipeWire's PulseAudio sink and Hyprland's polkit agent are active at login.
  systemd.user.services.pipewire-pulse.wantedBy = [ "graphical-session.target" ];
  systemd.user.units."hyprpolkitagent.service" = {
    overrideStrategy = "asDropin";
    wantedBy = [ "graphical-session.target" ];
    text = ''
      # Start hyprpolkitagent with the graphical session.
    '';
  };

  systemd.user.units."lab-wallpaper.service" = {
    wantedBy = [ "graphical-session.target" ];
    text = ''
      [Unit]
      Description=NixOS wallpaper for headless Hyprland
      PartOf=graphical-session.target
      After=graphical-session.target

      [Service]
      ExecStart=${pkgs.swaybg}/bin/swaybg -m fill -i /etc/lab/wallpaper.png
      Restart=always
      RestartSec=1
    '';
  };

  systemd.user.units."lab-waybar.service" = {
    wantedBy = [ "graphical-session.target" ];
    text = ''
      [Unit]
      Description=Waybar panel and StatusNotifier tray host
      PartOf=graphical-session.target
      After=graphical-session.target

      [Service]
      ExecStart=${pkgs.waybar}/bin/waybar
      Restart=always
      RestartSec=1
    '';
  };

  systemd.user.units."lab-mako.service" = {
    wantedBy = [ "graphical-session.target" ];
    text = ''
      [Unit]
      Description=Mako Wayland notification daemon
      PartOf=graphical-session.target
      After=graphical-session.target

      [Service]
      ExecStart=${pkgs.mako}/bin/mako
      Restart=always
      RestartSec=1
    '';
  };

  systemd.user.units."lab-vnc.service" = {
    wantedBy = [ "graphical-session.target" ];
    text = ''
      [Unit]
      Description=Serve the headless Hyprland screen on VNC port 5900
      PartOf=graphical-session.target
      After=graphical-session.target lab-wallpaper.service lab-waybar.service
      StartLimitIntervalSec=0

      [Service]
      ExecStart=${pkgs.wayvnc}/bin/wayvnc --output=LAB 0.0.0.0 5900
      ExecStartPost=/usr/local/bin/lab-vnc-check
      Restart=always
      RestartSec=1
    '';
  };

  systemd.user.units."lab-wall-screens.service" = {
    wantedBy = [ "graphical-session.target" ];
    text = ''
      [Unit]
      Description=Serve extra Hyprland screens for the lab wall on ports 5901-5905
      PartOf=graphical-session.target
      After=graphical-session.target lab-vnc.service
      StartLimitIntervalSec=0

      [Service]
      Environment=PATH=${lib.makeBinPath [ pkgs.hyprland pkgs.wayvnc pkgs.systemd pkgs.coreutils ]}
      ExecStart=/usr/bin/python3 /usr/local/bin/lab-wall-screens --primary=LAB
      SuccessExitStatus=78
      RestartPreventExitStatus=78
      Restart=always
      RestartSec=1
    '';
  };

  environment.etc."lab/hyprland.lua".source = ./hyprland.lua;
  environment.etc."lab/wallpaper.png".source =
    "${pkgs.nixos-artwork.wallpapers.nineish-dark-gray}/share/backgrounds/nixos/nix-wallpaper-nineish-dark-gray.png";
  environment.etc."xdg/waybar/config.jsonc".text = builtins.toJSON {
    layer = "top";
    position = "top";
    height = 30;
    spacing = 4;
    modules-left = [ "custom/launcher" "hyprland/workspaces" "hyprland/window" ];
    modules-center = [ "clock" ];
    modules-right = [ "tray" "pulseaudio" "cpu" "memory" "custom/power" ];
    "custom/launcher" = { format = "Apps"; on-click = "wofi --show drun"; tooltip = false; };
    "hyprland/workspaces" = { format = "{id}"; persistent-workspaces = { "*" = 4; }; };
    "hyprland/window" = { max-length = 60; separate-outputs = true; };
    clock = { format = "{:%a %b %d  %H:%M}"; tooltip-format = "<tt>{calendar}</tt>"; };
    tray = { icon-size = 18; spacing = 8; };
    pulseaudio = { format = "{volume}%"; format-muted = "muted"; };
    cpu = { format = "CPU {usage}%"; interval = 5; };
    memory = { format = "MEM {percentage}%"; interval = 5; };
    "custom/power" = {
      format = "Power";
      tooltip = false;
      on-click = "uwsm stop";
    };
  };
  environment.etc."xdg/waybar/style.css".text = ''
    * { font-family: "Noto Sans", "Symbols Nerd Font", "Font Awesome 6 Free"; font-size: 13px; min-height: 0; }
    window#waybar { background: rgba(24, 26, 33, 0.92); color: #d8dee9; border-bottom: 1px solid #3b4252; }
    #custom-launcher { padding: 0 12px; color: #7eb6ff; font-weight: bold; }
    #workspaces button { padding: 0 8px; color: #8a93a6; border-radius: 0; }
    #workspaces button.active { color: #ffffff; background: #3b4a6b; }
    #workspaces button:hover { background: #2e3440; }
    #window { padding: 0 10px; color: #aab3c5; }
    #clock { font-weight: bold; }
    #tray, #pulseaudio, #cpu, #memory, #custom-power { padding: 0 10px; }
  '';

  systemd.tmpfiles.rules = [
    "d /home/lab/.config/hypr 0755 lab lab -"
    "L+ /home/lab/.config/hypr/hyprland.lua - - - - /etc/lab/hyprland.lua"
  ];

  environment.etc."lab/session.env".text = ''
    WAYLAND_DISPLAY=wayland-1
    DISPLAY=:0
    XDG_CURRENT_DESKTOP=Hyprland
    XDG_SESSION_DESKTOP=Hyprland
    XDG_SESSION_TYPE=wayland
  '';
}
