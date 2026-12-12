# Bramble password manager: the desktop app on workstations. Hosts import the
# part they run (`common.bramble.client`).
{inputs, ...}: let
  inherit (inputs) bramble;
  # Cell pkgs, not the host's: host overlays would rebuild all three.
  build = path: inputs.pkgs.callPackage "${bramble}/${path}" {src = bramble;};
  packages = {
    bramble = build "clients/desktop/nix/package.nix";
    bramble-relay = build "services/nostr-relay/node/package.nix";
    bramble-mailbox = build "services/mailbox/package.nix";
  };
in {
  inherit packages;

  client = {
    lib,
    config,
    globals,
    ...
  }: let
    users = lib.filter (a: a.desktop) config.hive.accounts;
    # The vault and its sync state; window.json.
    dirs = [".local/share/app.bramble.desktop" ".config/app.bramble.desktop"];
  in {
    environment.systemPackages = [packages.bramble];

    environment.persistence."/persist" = lib.mkMerge (map (a:
      if a.auth == "local"
      then {
        users.${a.name}.directories =
          map (directory: {
            inherit directory;
            mode = "0700";
          })
          dirs;
      }
      else {
        directories =
          map (d: {
            directory = "/home/${globals.entra.user.upn}/${d}";
            user = a.owner;
            group = a.owner;
            mode = "0700";
          })
          dirs;
      })
    users);
  };
}
