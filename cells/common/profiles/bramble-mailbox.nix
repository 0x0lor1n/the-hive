# Bramble mailbox: holds changes for offline devices; each message is deleted
# once every device has it, so its data is not a backup. LAN via trusted
# br-lan, off-LAN via ygg0, nothing on the WAN.
{inputs, ...}: let
  inherit (import ./__bramble.nix {inherit inputs;}) packages ports hardening;
  name = "bramble-mailbox";
  dataDir = "/var/lib/bramble-mailbox";
in
  {
    lib,
    config,
    ...
  }: {
    age.secrets."${name}-token".generator.script = "alnum";

    # Static user: a DynamicUser's state dir is a symlink, not a mountpoint.
    systemd.services.${name} = {
      description = name;
      wantedBy = ["multi-user.target"];
      after = ["network-online.target"];
      wants = ["network-online.target"];
      environment = {
        PORT = toString ports.${name};
        MAILBOX_TOKEN_FILE = "%d/token";
        DATA_DIR = dataDir;
      };
      unitConfig.RequiresMountsFor = [dataDir];
      serviceConfig =
        hardening
        // {
          ExecStart = lib.getExe' packages.${name} name;
          LoadCredential = "token:${config.age.secrets."${name}-token".path}";
          User = "bramble";
          Group = "bramble";
          StateDirectory = name;
          StateDirectoryMode = "0700";
          Restart = "on-failure";
          RestrictAddressFamilies = ["AF_INET" "AF_INET6" "AF_UNIX"];
        };
    };

    users.users.bramble = {
      isSystemUser = true;
      group = "bramble";
    };
    users.groups.bramble = {};

    # StateDirectory chowns the bind mount to the static user.
    environment.persistence."/state".directories = [dataDir];

    networking.firewall.interfaces.ygg0.allowedTCPPorts = [ports.${name}];
  }
