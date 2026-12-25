{
  description = "NixOS 26.11 headless desktop containers for put.gd lab";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

  outputs = { nixpkgs, ... }:
    let
      system = "x86_64-linux";
      mkDesktop = desktopModule:
        let
          cfg = nixpkgs.lib.nixosSystem {
            inherit system;
            modules = [
              ./common.nix
              desktopModule
            ];
          };
        in {
          config = cfg;
          # Build an uncompressed tarball without stdenv so the Containerfile
          # can unpack it straight into FROM scratch without wasting minutes on xz.
          tarball = cfg.config.system.build.tarball.override {
            compressCommand = "cat";
            compressionExtension = "";
            extraInputs = [ ];
            storeContents = [
              {
                object = cfg.config.system.build.toplevel;
                symlink = "none";
              }
            ];
          };
        };
      plasma = mkDesktop ./plasma.nix;
    in {
      nixosConfigurations = {
        plasma = plasma.config;
      };
      packages.${system} = {
        plasma = plasma.tarball;
      };
    };
}
