{ self }:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  inherit (lib) mkIf mkOption mkEnableOption types literalExpression;
  cfg = config.services.ytmpvClient;
  system = pkgs.stdenv.hostPlatform.system;

  wrapWithBaseUrl = pkg: bin: pkgs.runCommand "${bin}-with-base-url" {
    nativeBuildInputs = [ pkgs.makeWrapper ];
  } ''
    mkdir -p $out/bin
    makeWrapper ${pkg}/bin/${bin} $out/bin/${bin} \
      --set-default YTMPV_BASE_URL_FILE ${lib.escapeShellArg cfg.baseUrlFile}
  '';

  player = wrapWithBaseUrl cfg.playerPackage "ytmpv-player";
  cookieSync = wrapWithBaseUrl cfg.syncPackage "ytmpv_sync";

  desktopItem = pkgs.writeTextDir "share/applications/ytmpv-player.desktop" ''
    [Desktop Entry]
    Type=Application
    Name=ytmpv Player
    Comment=Play a ytmpv server stream in local mpv or VLC
    Exec=${player}/bin/ytmpv-player %u
    Terminal=false
    NoDisplay=true
    Categories=AudioVideo;Player;
    MimeType=x-scheme-handler/ytmpv;
  '';
in
{
  options.services.ytmpvClient = {
    enable = mkEnableOption "the ytmpv desktop client helpers and ytmpv:// protocol handler";

    playerPackage = mkOption {
      type = types.package;
      default = self.packages.${system}.ytmpv-player;
      defaultText = literalExpression "ytmpv.packages.${system}.ytmpv-player";
      description = "Package providing the ytmpv-player executable.";
    };

    syncPackage = mkOption {
      type = types.package;
      default = self.packages.${system}.ytmpv-sync;
      defaultText = literalExpression "ytmpv.packages.${system}.ytmpv-sync";
      description = "Package providing the ytmpv_sync executable.";
    };

    baseUrlFile = mkOption {
      type = types.str;
      default = "/run/secrets/rendered/ytmpv-base-url";
      description = ''
        Runtime file containing the ytmpv HTTPS origin (for example a
        sops-rendered template). Avoid a Nix store path so the server hostname
        stays out of the world-readable store.
      '';
    };
  };

  config = mkIf cfg.enable {
    environment.systemPackages = [ player cookieSync desktopItem ];

    xdg.mime.addedAssociations."x-scheme-handler/ytmpv" = "ytmpv-player.desktop";
    xdg.mime.defaultApplications."x-scheme-handler/ytmpv" = "ytmpv-player.desktop";
  };
}
