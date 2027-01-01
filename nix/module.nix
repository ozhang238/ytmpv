{ self }:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  inherit (lib) mkIf mkOption mkEnableOption types literalExpression optionalAttrs;
  cfg = config.services.ytmpv;
  system = pkgs.stdenv.hostPlatform.system;
  downloadUsersDir = "${cfg.downloadDir}/users";

  commonSandbox = {
    User = cfg.user;
    Group = cfg.group;
    Restart = "on-failure";
    RestartSec = 5;
    CacheDirectory = "ytmpv";
    CacheDirectoryMode = "0700";
    ProtectSystem = "strict";
    ProtectHome = "strict";
    PrivateTmp = true;
    PrivateDevices = true;
    NoNewPrivileges = true;
    ProtectKernelTunables = true;
    ProtectKernelModules = true;
    ProtectControlGroups = true;
    RestrictSUIDSGID = true;
    LockPersonality = true;
    RestrictAddressFamilies = [ "AF_INET" "AF_INET6" "AF_UNIX" ];
    ReadWritePaths = [ cfg.dataDir downloadUsersDir ];
  };

  appEnvironment = {
    HOME = cfg.dataDir;
    XDG_CACHE_HOME = "/var/cache/ytmpv";
    PYTHONDONTWRITEBYTECODE = "1";
    YTMPV_DATA_DIR = cfg.dataDir;
  };

  environmentFileConfig = optionalAttrs (cfg.environmentFile != null) {
    EnvironmentFile = cfg.environmentFile;
  };
in
{
  options.services.ytmpv = {
    enable = mkEnableOption "the ytmpv headless YouTube feed, download, and streaming server";

    package = mkOption {
      type = types.package;
      default = self.packages.${system}.default;
      defaultText = literalExpression "ytmpv.packages.${system}.default";
      description = "The ytmpv package to use.";
    };

    user = mkOption {
      type = types.str;
      default = "ytmpv";
      description = "System user that runs the ytmpv services.";
    };

    group = mkOption {
      type = types.str;
      default = "ytmpv";
      description = "Group that runs the ytmpv services and owns the data/download directories.";
    };

    dataDir = mkOption {
      type = types.path;
      default = "/var/lib/ytmpv";
      description = "Directory for the SQLite database, secret key, and per-user cookie files.";
    };

    downloadDir = mkOption {
      type = types.path;
      default = "/media/Youtube";
      description = "Base directory for downloaded media. User files live under users/<id>.";
    };

    tmpfilesRules = mkOption {
      type = types.listOf types.str;
      default = [
        "d ${cfg.dataDir} 0700 ${cfg.user} ${cfg.group} -"
        "d ${cfg.downloadDir} 0755 root root -"
        "d ${downloadUsersDir} 0755 ${cfg.user} ${cfg.group} -"
      ];
      description = ''
        systemd-tmpfiles rules for the ytmpv directories. Override this list to
        stop managing the base download directory (for example when downloadDir
        is a mountpoint managed elsewhere) or to change ownership and modes.
      '';
      example = literalExpression ''
        [
          "d /var/lib/ytmpv 0700 ytmpv ytmpv -"
          "d /media/Youtube/users 0755 ytmpv ytmpv -"
        ]
      '';
    };

    host = mkOption {
      type = types.str;
      default = "127.0.0.1";
      description = "Bind address for the web server.";
    };

    port = mkOption {
      type = types.port;
      default = 8765;
      description = "HTTP port for the web server.";
    };

    feedLimit = mkOption {
      type = types.ints.positive;
      default = 50;
      description = "Maximum number of videos returned per feed request.";
    };

    maxWorkers = mkOption {
      type = types.ints.positive;
      default = 2;
      description = "Maximum number of concurrent downloads.";
    };

    pollInterval = mkOption {
      type = types.float;
      default = 0.5;
      description = "Queue poll interval in seconds for the download worker.";
    };

    secureCookies = mkOption {
      type = types.bool;
      default = true;
      description = "Require secure session cookies. Disable only for plain HTTP local development.";
    };

    environmentFile = mkOption {
      type = types.nullOr types.str;
      default = null;
      example = "/run/secrets/rendered/ytmpv.env";
      description = ''
        Optional environment file containing YTMPV_SECRET_KEY (and any other
        overrides). Use a runtime path such as a sops-rendered file, not a Nix
        store path, so secrets stay out of the store.
      '';
    };

    extraEnvironment = mkOption {
      type = types.attrsOf types.str;
      default = { };
      description = "Additional environment variables for both ytmpv services.";
    };

    extraPackages = mkOption {
      type = types.listOf types.package;
      default = [ ];
      description = "Extra packages added to the PATH of both ytmpv services.";
    };

    openFirewall = mkOption {
      type = types.bool;
      default = false;
      description = "Open the ytmpv port in the firewall.";
    };
  };

  config = mkIf cfg.enable {
    users.groups.${cfg.group} = { };
    users.users.${cfg.user} = {
      isSystemUser = true;
      group = cfg.group;
      home = cfg.dataDir;
      description = "ytmpv service user";
    };

    environment.systemPackages = [ cfg.package ];

    systemd.tmpfiles.rules = cfg.tmpfilesRules;

    networking.firewall.allowedTCPPorts = lib.optionals cfg.openFirewall [ cfg.port ];

    systemd.services.ytmpv = {
      description = "ytmpv web server";
      wantedBy = [ "multi-user.target" ];
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      unitConfig.RequiresMountsFor = [ cfg.downloadDir ];
      path = cfg.extraPackages;
      environment = appEnvironment // cfg.extraEnvironment;

      serviceConfig = commonSandbox // environmentFileConfig // {
        ExecStart = "${cfg.package}/bin/ytmpv serve --host ${cfg.host} --port ${toString cfg.port} --download-dir ${cfg.downloadDir} --data-dir ${cfg.dataDir} --feed-limit ${toString cfg.feedLimit}${lib.optionalString (!cfg.secureCookies) " --no-secure-cookies"}";
      };
    };

    systemd.services.ytmpv-worker = {
      description = "ytmpv download worker";
      wantedBy = [ "multi-user.target" ];
      after = [ "network-online.target" "ytmpv.service" ];
      wants = [ "network-online.target" ];
      unitConfig.RequiresMountsFor = [ cfg.downloadDir ];
      path = cfg.extraPackages;
      environment = appEnvironment // cfg.extraEnvironment;

      serviceConfig = commonSandbox // environmentFileConfig // {
        ExecStart = "${cfg.package}/bin/ytmpv worker --download-dir ${cfg.downloadDir} --data-dir ${cfg.dataDir} --max-workers ${toString cfg.maxWorkers} --poll-interval ${toString cfg.pollInterval}";
      };
    };
  };
}
