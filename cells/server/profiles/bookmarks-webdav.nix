# WebDAV for floccus: the browsers' shared bookmarks as one XBEL file (sanoid + warm1).
# Reached at the router's ygg address (ygg-relay.nix), at home too: basic auth over plain HTTP.
# Dataset, once, before the first deploy:
#   zfs create -o mountpoint=legacy fast/services/bookmarks-webdav
{
  inputs,
  cell,
}: {
  config,
  lib,
  ...
}: let
  router = "192.168.10.1";
  port = 5000;
  stateDir = "/var/lib/dufs";
  rule = "nixos-fw -p tcp -s ${router} --dport ${toString port} -j nixos-fw-accept";
in {
  age.secrets = {
    # Repo-only: typed into floccus by hand.
    bookmarks-webdav-password = {
      generator.script = "alnum";
      intermediary = true;
    };
    bookmarks-webdav-env.generator = {
      dependencies = [config.age.secrets.bookmarks-webdav-password];
      script = {
        decrypt,
        deps,
        lib,
        pkgs,
        ...
      }: ''
        pw=$(${decrypt} ${lib.escapeShellArg (lib.head deps).file})
        ${pkgs.coreutils}/bin/printf 'DUFS_AUTH=floccus:%s@/:rw\n' "$pw"
      '';
    };
  };

  services.dufs = {
    enable = true;
    inherit port;
    bindAddresses = ["0.0.0.0"];
    servePath = stateDir;
    environmentFile = config.age.secrets.bookmarks-webdav-env.path;
    settings = {
      allow-upload = true;
      # floccus replaces the file with MOVE and removes its lock.
      allow-delete = true;
    };
  };
  systemd.services.dufs.unitConfig.RequiresMountsFor = [stateDir];

  fileSystems.${stateDir} = {
    device = "fast/services/bookmarks-webdav";
    fsType = "zfs";
  };

  networking.firewall = {
    extraCommands = "iptables -A ${rule}";
    extraStopCommands = "iptables -D ${rule} || true";
  };
}
