{
  description = "ytmpv: self-hosted YouTube feed, download, and streaming app";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f (nixpkgs.legacyPackages.${system}));

      mkPackages = pkgs: let
        ytmpv = pkgs.callPackage ./nix/package.nix { };
        ytmpv-player = pkgs.writeShellApplication {
          name = "ytmpv-player";
          runtimeInputs = [ pkgs.python3 pkgs.mpv pkgs.vlc ];
          text = ''
            exec python3 ${./client/ytmpv-player.py} "$@"
          '';
        };
        ytmpv-sync = pkgs.writeShellApplication {
          name = "ytmpv_sync";
          runtimeInputs = [ pkgs.python3 pkgs.yt-dlp ];
          text = ''
            exec python3 ${./client/ytmpv-sync.py} "$@"
          '';
        };
      in {
        inherit ytmpv ytmpv-player ytmpv-sync;
      };

      nixosModule = import ./nix/module.nix { inherit self; };
      clientModule = import ./nix/client-module.nix { inherit self; };
    in
    {
      packages = forAllSystems (pkgs: (mkPackages pkgs) // {
        default = (mkPackages pkgs).ytmpv;
      });

      apps = forAllSystems (pkgs: {
        default = {
          type = "app";
          program = "${self.packages.${pkgs.stdenv.hostPlatform.system}.default}/bin/ytmpv";
          meta.description = "Run the ytmpv CLI";
        };
      });

      overlays.default = final: prev: mkPackages final;

      nixosModules = {
        default = nixosModule;
        ytmpv = nixosModule;
        ytmpvServer = nixosModule;
        ytmpvClient = clientModule;
      };

      checks = forAllSystems (pkgs: {
        ytmpv = self.packages.${pkgs.stdenv.hostPlatform.system}.ytmpv;
        ytmpv-player = self.packages.${pkgs.stdenv.hostPlatform.system}.ytmpv-player;
        ytmpv-sync = self.packages.${pkgs.stdenv.hostPlatform.system}.ytmpv-sync;
      });
    };
}
