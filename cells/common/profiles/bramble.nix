# Bramble password manager: the desktop app on workstations, relay + mailbox
# on imladris, reached off-LAN through the router's ygg0. Hosts import the
# part they run (`common.bramble.<part>`).
# Dataset, once, before the first imladris deploy:
#   zfs create -o mountpoint=legacy fast/services/bramble-mailbox
{inputs, ...}: let
  inherit (inputs) bramble;
  # Cell pkgs, not the host's: host overlays would rebuild all three.
  build = path: inputs.pkgs.callPackage "${bramble}/${path}" {src = bramble;};
  packages = {
    bramble = build "clients/desktop/nix/package.nix";
    bramble-relay = build "services/nostr-relay/node/package.nix";
    bramble-mailbox = build "services/mailbox/package.nix";
  };
  ports = {
    bramble-relay = 7400;
    bramble-mailbox = 7401;
  };
  mailboxDir = "/var/lib/bramble-mailbox";
  hardening = {
    PrivateTmp = true;
    ProtectSystem = "strict";
    ProtectHome = true;
    NoNewPrivileges = true;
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

  server = {
    lib,
    config,
    ...
  }: let
    lan = "192.168.10.0/24";
    service = name: extra:
      lib.recursiveUpdate {
        description = name;
        wantedBy = ["multi-user.target"];
        after = ["network-online.target"];
        wants = ["network-online.target"];
        environment.PORT = toString ports.${name};
        serviceConfig =
          hardening
          // {
            ExecStart = lib.getExe' packages.${name} name;
            LoadCredential = "token:${config.age.secrets."${name}-token".path}";
            Restart = "on-failure";
            RestrictAddressFamilies = ["AF_INET" "AF_INET6" "AF_UNIX"];
          };
      }
      extra;
  in {
    age.secrets = {
      bramble-relay-token.generator.script = "alnum";
      bramble-mailbox-token.generator.script = "alnum";
    };

    systemd.services.bramble-relay = service "bramble-relay" {
      environment.RELAY_TOKEN_FILE = "%d/token";
      serviceConfig.DynamicUser = true;
    };

    # Static user: a DynamicUser's state dir is a symlink, not a mountpoint.
    systemd.services.bramble-mailbox = service "bramble-mailbox" {
      environment = {
        MAILBOX_TOKEN_FILE = "%d/token";
        DATA_DIR = mailboxDir;
      };
      unitConfig.RequiresMountsFor = [mailboxDir];
      serviceConfig = {
        User = "bramble";
        Group = "bramble";
        StateDirectory = "bramble-mailbox";
        StateDirectoryMode = "0700";
      };
    };

    users.users.bramble = {
      isSystemUser = true;
      group = "bramble";
    };
    users.groups.bramble = {};

    fileSystems.${mailboxDir} = {
      device = "fast/services/bramble-mailbox";
      fsType = "zfs";
    };

    networking.firewall = let
      rule = op: port: "iptables -${op} nixos-fw -p tcp -s ${lan} --dport ${toString port} -j nixos-fw-accept";
    in {
      extraCommands = lib.concatMapStringsSep "\n" (rule "A") (lib.attrValues ports);
      extraStopCommands = lib.concatMapStringsSep "\n" (p: "${rule "D" p} || true") (lib.attrValues ports);
    };
  };

  # ygg0:<port> -> imladris:<port>, as ygg-relay.nix does for Immich.
  router = {
    lib,
    pkgs,
    ...
  }: let
    proxied = lib.mapAttrs' (n: lib.nameValuePair "${n}-ygg-proxy") ports;
  in {
    systemd.sockets =
      lib.mapAttrs (unit: port: {
        description = "${unit} (socket)";
        wantedBy = ["sockets.target"];
        listenStreams = ["[::]:${toString port}"];
        socketConfig = {
          BindIPv6Only = "both";
          NoDelay = true;
        };
      })
      proxied;

    systemd.services =
      lib.mapAttrs (unit: port: {
        description = unit;
        after = ["network-online.target"];
        wants = ["network-online.target"];
        serviceConfig =
          hardening
          // {
            ExecStart = "${pkgs.systemd}/lib/systemd/systemd-socket-proxyd --exit-idle-time=10min 192.168.10.10:${toString port}";
            DynamicUser = true;
            RestrictAddressFamilies = ["AF_INET" "AF_INET6"];
          };
      })
      proxied;

    networking.firewall.interfaces.ygg0.allowedTCPPorts = lib.attrValues ports;
  };
}
