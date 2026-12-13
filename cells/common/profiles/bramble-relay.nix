# Bramble relay: signalling for pairing and sync, no STUN/TURN (ICE list is
# empty). LAN via trusted br-lan, off-LAN via ygg0, nothing on the WAN.
{inputs, ...}: let
  inherit (import ./__bramble.nix {inherit inputs;}) packages ports hardening;
  name = "bramble-relay";
in
  {
    lib,
    config,
    ...
  }: {
    age.secrets."${name}-token".generator.script = "alnum";

    systemd.services.${name} = {
      description = name;
      wantedBy = ["multi-user.target"];
      after = ["network-online.target"];
      wants = ["network-online.target"];
      environment = {
        PORT = toString ports.${name};
        RELAY_TOKEN_FILE = "%d/token";
      };
      serviceConfig =
        hardening
        // {
          ExecStart = lib.getExe' packages.${name} name;
          LoadCredential = "token:${config.age.secrets."${name}-token".path}";
          DynamicUser = true;
          Restart = "on-failure";
          RestrictAddressFamilies = ["AF_INET" "AF_INET6" "AF_UNIX"];
        };
    };

    networking.firewall.interfaces.ygg0.allowedTCPPorts = [ports.${name}];
  }
