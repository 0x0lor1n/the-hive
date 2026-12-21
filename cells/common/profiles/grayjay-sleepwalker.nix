# Grayjay member that never sleeps: headless on imladris, a full copy of subscriptions,
# groups and playlists on a dataset (sanoid + warm1). A new device pairs with it to restore.
# Web UI: `ssh -L 11338:localhost:11338 imladris`.
# Dataset, once, before the first deploy:
#   zfs create -o mountpoint=legacy fast/services/grayjay-sleepwalker
{inputs, ...}: let
  inherit (import ./__grayjay.nix {inherit inputs;}) packages relayPublicKey hardening;
  name = "grayjay-sleepwalker";
  homeDir = "/var/lib/${name}";
  # The router's LAN address: imladris has no ygg node.
  relay = "192.168.10.1";
in
  {lib, ...}: {
    systemd.services.${name} = {
      description = name;
      wantedBy = ["multi-user.target"];
      after = ["network-online.target"];
      wants = ["network-online.target"];
      unitConfig.RequiresMountsFor = [homeDir];
      environment = {
        HOME = homeDir;
        XDG_DATA_HOME = homeDir;
        GRAYJAY_RELAY_SERVER = relay;
        GRAYJAY_RELAY_PUBLIC_KEY = relayPublicKey;
      };
      serviceConfig =
        hardening
        // {
          # --server refuses to start without --ignore-security, which drops the UI's token check.
          ExecStart = "${lib.getExe packages.grayjay} --server --ignore-security";
          # The UI binds 0.0.0.0:11338 unauthenticated: the unit talks to loopback and the relay only.
          IPAddressDeny = "any";
          IPAddressAllow = ["localhost" relay];
          WorkingDirectory = homeDir;
          User = "grayjay";
          Group = "grayjay";
          StateDirectory = name;
          StateDirectoryMode = "0700";
          Restart = "always";
          RestartSec = 30;
        };
    };

    users.users.grayjay = {
      isSystemUser = true;
      group = "grayjay";
    };
    users.groups.grayjay = {};

    fileSystems.${homeDir} = {
      device = "fast/services/${name}";
      fsType = "zfs";
    };
  }
