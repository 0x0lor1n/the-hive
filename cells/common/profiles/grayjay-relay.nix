# Grayjay sync relay. key.txt is the identity every client is built with: losing
# it means rebuilding them all. LAN via trusted br-lan, off-LAN via ygg0, nothing on the WAN.
{inputs, ...}: let
  inherit (import ./__grayjay.nix {inherit inputs;}) packages ports hardening;
  name = "grayjay-relay";
  dataDir = "/var/lib/${name}";
in
  {lib, ...}: {
    # Static user: a DynamicUser's state dir is a symlink, not a mountpoint.
    systemd.services.${name} = {
      description = name;
      wantedBy = ["multi-user.target"];
      after = ["network-online.target"];
      wants = ["network-online.target"];
      unitConfig.RequiresMountsFor = [dataDir];
      serviceConfig =
        hardening
        // {
          ExecStart = lib.getExe packages.${name};
          # key.txt, records.db and deviceTokens.db are read from the working directory.
          WorkingDirectory = dataDir;
          User = "grayjay";
          Group = "grayjay";
          StateDirectory = name;
          StateDirectoryMode = "0700";
          Restart = "on-failure";
          RestrictAddressFamilies = ["AF_INET" "AF_INET6" "AF_UNIX"];
        };
    };

    users.users.grayjay = {
      isSystemUser = true;
      group = "grayjay";
    };
    users.groups.grayjay = {};

    # /persist, not /state: only rpool/safe is snapshotted and pushed to imladris.
    environment.persistence."/persist".directories = [dataDir];

    networking.firewall.interfaces.ygg0.allowedTCPPorts = [ports.${name}];
  }
