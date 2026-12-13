# Bramble password manager: the desktop app on workstations, relay + mailbox
# on imladris, reached off-LAN through the router's ygg0. Hosts import the
# part they run (`common.bramble.<part>`).
# Datasets, once, before the first imladris deploy:
#   zfs create -o mountpoint=legacy fast/services/bramble-mailbox
#   zfs create -o mountpoint=legacy fast/services/bramble-client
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
  };

  server = {
    lib,
    pkgs,
    config,
    ...
  }: let
    lan = "192.168.10.0/24";
    clientDir = "/var/lib/bramble-client";
    display = ":1";
    # gnome-keyring keeps the sync key across reboots (the kernel keyring does not).
    clientSession = pkgs.writeShellScript "bramble-client-session" ''
      # The keyring reads stdin verbatim; the app drops the file's trailing newline.
      printf %s "$(<"$CREDENTIALS_DIRECTORY/password")" |
        ${pkgs.gnome-keyring}/bin/gnome-keyring-daemon --unlock --components=secrets >/dev/null
      mkdir -m 1777 -p /tmp/.X11-unix
      # No abstract socket: only the unit's PrivateTmp reaches the display.
      ${pkgs.xvfb}/bin/Xvfb ${display} -nolisten tcp -nolisten local -ac -screen 0 1100x900x24 &
      for _ in $(seq 100); do [ -S /tmp/.X11-unix/X${lib.removePrefix ":" display} ] && break; sleep 0.1; done
      exec ${lib.getExe packages.bramble} --hidden --unlock-password-file "$CREDENTIALS_DIRECTORY/password"
    '';
    # Pairing and settings need the window: VNC on imladris's loopback, `ssh -L 5901:localhost:5901`.
    clientScreen = pkgs.writeShellScriptBin "bramble-client-screen" ''
      # A launch without --hidden in the app's own session makes the running copy show its window.
      app=$(${pkgs.procps}/bin/pgrep -u bramble -n -f 'bin/bramble-desktop --hidden')
      mapfile -t env < <(tr '\0' '\n' <"/proc/$app/environ" |
        grep -E '^(DBUS_SESSION_BUS_ADDRESS|DISPLAY|HOME|XDG_RUNTIME_DIR|GDK_BACKEND|LIBGL_ALWAYS_SOFTWARE|WEBKIT_[A-Z_]+)=')
      systemd-run --wait --quiet --collect -p User=bramble -p PrivateTmp=yes \
        -p JoinsNamespaceOf=bramble-client.service "''${env[@]/#/--setenv=}" \
        ${lib.getExe packages.bramble}
      # -nosel: a clipboard pushed by the viewer segfaults WebKitGTK under Xvfb.
      exec systemd-run --pty --collect -p User=bramble -p PrivateTmp=yes \
        -p JoinsNamespaceOf=bramble-client.service \
        ${lib.getExe pkgs.x11vnc} -display ${display} -localhost -rfbport 5901 -forever -shared -nosel
    '';
    # Types stdin into the focused field as keystrokes: the X clipboard crashes the app.
    clientType = pkgs.writeShellScriptBin "bramble-client-type" ''
      exec systemd-run --pipe --wait --quiet --collect -p User=bramble -p PrivateTmp=yes \
        -p JoinsNamespaceOf=bramble-client.service -E DISPLAY=${display} \
        ${lib.getExe pkgs.xdotool} type --delay 20 --file -
    '';
    # The second launch exits 0 either way; only the app's log says whether it took.
    clientUnlocked = pkgs.writeShellScript "bramble-client-unlocked" ''
      if ! ls ${clientDir}/.local/share/app.bramble.desktop/vaults/*.vlt >/dev/null 2>&1; then
        echo "no vault yet"; exit 0
      fi
      for _ in $(seq 60); do
        line=$(${pkgs.systemd}/bin/journalctl -o cat _SYSTEMD_INVOCATION_ID="$INVOCATION_ID" |
          grep -m1 -E 'cli unlock: (unlocked|refused)') && break
        sleep 1
      done
      echo "''${line:-cli unlock: no answer}"
      [[ $line == *unlocked ]]
    '';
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

    age.secrets.bramble-master-password.rekeyFile = "${inputs.self.outPath}/secrets/imladris/bramble-master-password.age";
    environment.systemPackages = [clientScreen clientType];

    systemd.services.bramble-client = {
      description = "bramble-client";
      wantedBy = ["multi-user.target"];
      after = ["network-online.target" "bramble-relay.service" "bramble-mailbox.service"];
      wants = ["network-online.target"];
      unitConfig.RequiresMountsFor = [clientDir];
      environment = {
        HOME = clientDir;
        XDG_RUNTIME_DIR = "/run/bramble-client";
        DISPLAY = display;
        GDK_BACKEND = "x11";
        LIBGL_ALWAYS_SOFTWARE = "1";
        WEBKIT_DISABLE_DMABUF_RENDERER = "1";
        WEBKIT_DISABLE_COMPOSITING_MODE = "1";
      };
      serviceConfig =
        hardening
        // {
          User = "bramble";
          Group = "bramble";
          StateDirectory = "bramble-client";
          StateDirectoryMode = "0700";
          RuntimeDirectory = "bramble-client";
          LoadCredential = "password:${config.age.secrets.bramble-master-password.path}";
          ExecStart = "${pkgs.dbus}/bin/dbus-run-session --dbus-daemon=${pkgs.dbus}/bin/dbus-daemon -- ${clientSession}";
          ExecStartPost = "+${clientUnlocked}";
          Restart = "on-failure";
          RestartSec = 30;
        };
    };

    users.users.bramble = {
      isSystemUser = true;
      group = "bramble";
    };
    users.groups.bramble = {};

    fileSystems = {
      ${mailboxDir} = {
        device = "fast/services/bramble-mailbox";
        fsType = "zfs";
      };
      ${clientDir} = {
        device = "fast/services/bramble-client";
        fsType = "zfs";
      };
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
