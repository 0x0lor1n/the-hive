# Shared by the bramble-*.nix profiles: packages from the fork, ports, unit hardening.
{inputs}: let
  inherit (inputs) bramble;
  # Cell pkgs, not the host's: host overlays would rebuild all three.
  build = path: inputs.pkgs.callPackage "${bramble}/${path}" {src = bramble;};
in {
  packages = {
    bramble = build "clients/desktop/nix/package.nix";
    bramble-relay = build "services/nostr-relay/node/package.nix";
    bramble-mailbox = build "services/mailbox/package.nix";
  };
  ports = {
    bramble-relay = 7400;
    bramble-mailbox = 7401;
  };
  hardening = {
    PrivateTmp = true;
    ProtectSystem = "strict";
    ProtectHome = true;
    NoNewPrivileges = true;
  };
}
