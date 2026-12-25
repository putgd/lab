{
  description = "NixOS 26.11 headless desktop containers for put.gd lab";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

  outputs = { nixpkgs, ... }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      mkDesktop = desktopModule:
        let
          cfg = nixpkgs.lib.nixosSystem {
            inherit system;
            modules = [
              ./common.nix
              desktopModule
            ];
          };
          toplevel = cfg.config.system.build.toplevel;
        in {
          config = cfg;
          closure = pkgs.closureInfo { rootPaths = [ toplevel ]; };
        };
      plasma = mkDesktop ./plasma.nix;
      hyprland = mkDesktop ./hyprland.nix;
    in {
      nixosConfigurations = {
        plasma = plasma.config;
        hyprland = hyprland.config;
      };
      packages.${system} = {
        plasma = plasma.config.config.system.build.toplevel;
        plasma-closure = plasma.closure;
        hyprland = hyprland.config.config.system.build.toplevel;
        hyprland-closure = hyprland.closure;
      };
    };
}
