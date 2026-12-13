# Bramble password manager, desktop app: vault dirs persisted per desktop
# account, yggdrasil up at boot (the relay is reached over ygg only).
{inputs, ...}: let
  inherit (import ./__bramble.nix {inherit inputs;}) packages;
in
  {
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

    # The relay is reached over ygg only, at home too; `vpn down yggdrasil` still stops it.
    systemd.services.yggdrasil = lib.mkIf config.services.yggdrasil.enable {
      wantedBy = lib.mkOverride 40 ["multi-user.target"];
    };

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
  }
