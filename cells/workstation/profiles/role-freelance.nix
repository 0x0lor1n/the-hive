# freelance: client work under the user's own name. System side is vpn-w
# (openvpn) and the w ssh keys (secrets.nix). Only on hosts where some
# account holds the role; the `vpn` wrapper and its polkit rule are vpn.nix.
{
  inputs,
  cell,
}: {
  lib,
  config,
  globals,
  ...
}: let
  vpn = import ./__vpn-lib.nix {inherit inputs config;};
in
  lib.mkIf (config.hive.roleHolders.freelance != []) {
    hive.tunnels.vpn-w = "openvpn-w.service";

    age.secrets = {
      vpn-w-ovpn = vpn.secret "w.ovpn";
      vpn-w-auth = vpn.secret "w-auth";
      # A client's MCP server token, one `KODEL_PAT=` line in .env shape.
      # hermes-seed-proxy (agent-proxy.nix) copies it into ~/.hermes/.env; the
      # config.yaml side holds only `${env:KODEL_PAT}`.
      mcp-kodel = {
        rekeyFile = "${inputs.self.outPath}/secrets/mcp/kodel.env.age";
        owner = lib.head config.hive.roleHolders.freelance;
        mode = "0400";
      };
    };

    # Split tunnel: only the client's networks go into w, the pushed
    # redirect-gateway is refused. The pushed resolver stays (internal names).
    # Their list overlaps the home LAN: those hosts go in as /32s and are
    # unreachable at home while w is up.
    services.openvpn.servers.w = let
      nets = globals.freelance.vpnRoutes;
      mask = len: let
        octet = i: lib.elemAt [0 128 192 224 240 248 252 254 255] (lib.max 0 (lib.min 8 (len - 8 * i)));
      in
        lib.concatMapStringsSep "." (i: toString (octet i)) [0 1 2 3];
      route = cidr: let
        p = lib.splitString "/" cidr;
      in "route ${lib.head p} ${mask (lib.toInt (lib.last p))} vpn_gateway";
    in
      vpn.ovpn "w" true ''
        pull-filter ignore "redirect-gateway"
        ${lib.concatMapStringsSep "\n" route nets}
      '';

    # AUTH_FAILED (MFA push not yet approved) exits 0; Restart=always turned
    # that into a push storm. Link drops are handled in-process by ping-restart.
    systemd.services.openvpn-w.serviceConfig.Restart = lib.mkForce "on-failure";
  }
