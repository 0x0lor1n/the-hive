# Grayjay desktop: sync through our relay on minas-tirith over ygg, at home too.
# The package is per account (workstation packages.nix); this sets where it syncs.
{inputs, ...}: let
  inherit (import ./__grayjay.nix {inherit inputs;}) relayPublicKey;
in
  {
    lib,
    config,
    globals,
    ...
  }: {
    # pam_env: environment.variables does not survive greetd's clean env.
    environment.sessionVariables = {
      GRAYJAY_RELAY_SERVER = globals.hosts.minas-tirith.yggAddress;
      GRAYJAY_RELAY_PUBLIC_KEY = relayPublicKey;
    };

    systemd.services.yggdrasil = lib.mkIf config.services.yggdrasil.enable {
      wantedBy = lib.mkOverride 40 ["multi-user.target"];
    };
  }
