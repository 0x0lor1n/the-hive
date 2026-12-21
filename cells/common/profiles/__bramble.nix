# Shared by the bramble-*.nix profiles: upstream packages, ports, unit hardening.
{inputs}: let
  inherit (inputs) bramble;
  # Cell pkgs, not the host's: host overlays would rebuild all three.
  build = path: inputs.pkgs.callPackage "${bramble}/${path}" {src = bramble;};
in {
  packages = {
    # nixpkgs' cargo hook sets AWS_LC_SYS_USE_SYSTEM=1; aws-lc-sys then needs aws-lc's headers.
    bramble = (build "clients/desktop/nix/package.nix").overrideAttrs (old: {
      buildInputs = old.buildInputs ++ [inputs.pkgs.aws-lc];
    });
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
