# Signing our own Android builds: apksigner, and the keystore dir kept across reboots.
{
  lib,
  config,
  globals,
  pkgs,
  ...
}: let
  devs = lib.filter (a: lib.elem "dev" a.roles) config.hive.accounts;
  # Named after the first app; the one key in it signs all of them.
  keystore = ".config/bramble";
in
  lib.mkIf (devs != []) {
    environment.systemPackages = [pkgs.apksigner];

    environment.persistence."/persist" = lib.mkMerge (map (a:
        if a.auth == "local"
        then {
          users.${a.name}.directories = [
            {
              directory = keystore;
              mode = "0700";
            }
          ];
        }
        else {
          directories = [
            {
              directory = "/home/${globals.entra.user.upn}/${keystore}";
              user = a.owner;
              group = a.owner;
              mode = "0700";
            }
          ];
        })
      devs);
  }
