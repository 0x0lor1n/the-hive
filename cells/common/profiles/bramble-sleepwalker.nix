# Bramble member that never sleeps: the desktop app headless on imladris,
# unlocked from agenix, vault on a dataset (sanoid + warm1: the vault's backup).
# Dataset, once, before the first deploy:
#   zfs create -o mountpoint=legacy fast/services/bramble-sleepwalker
{inputs, ...}: let
  inherit (import ./__bramble.nix {inherit inputs;}) packages hardening;
in
  {
    lib,
    pkgs,
    config,
    ...
  }: let
    homeDir = "/var/lib/bramble-sleepwalker";
    display = ":1";
    # gnome-keyring keeps the sync key across reboots (the kernel keyring does not).
    session = pkgs.writeShellScript "bramble-sleepwalker-session" ''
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
    screen = pkgs.writeShellScriptBin "bramble-sleepwalker-screen" ''
      # A launch without --hidden in the app's own session makes the running copy show its window.
      app=$(${pkgs.procps}/bin/pgrep -u bramble -n -f 'bin/bramble-desktop --hidden')
      mapfile -t env < <(tr '\0' '\n' <"/proc/$app/environ" |
        grep -E '^(DBUS_SESSION_BUS_ADDRESS|DISPLAY|HOME|XDG_RUNTIME_DIR|GDK_BACKEND|LIBGL_ALWAYS_SOFTWARE|WEBKIT_[A-Z_]+)=')
      systemd-run --wait --quiet --collect -p User=bramble -p PrivateTmp=yes \
        -p JoinsNamespaceOf=bramble-sleepwalker.service "''${env[@]/#/--setenv=}" \
        ${lib.getExe packages.bramble}
      # -nosel: a clipboard pushed by the viewer segfaults WebKitGTK under Xvfb.
      exec systemd-run --pty --collect -p User=bramble -p PrivateTmp=yes \
        -p JoinsNamespaceOf=bramble-sleepwalker.service \
        ${lib.getExe pkgs.x11vnc} -display ${display} -localhost -rfbport 5901 -forever -shared -nosel
    '';
    # Types stdin into the focused field as keystrokes: the X clipboard crashes the app.
    typeCode = pkgs.writeShellScriptBin "bramble-sleepwalker-type" ''
      exec systemd-run --pipe --wait --quiet --collect -p User=bramble -p PrivateTmp=yes \
        -p JoinsNamespaceOf=bramble-sleepwalker.service -E DISPLAY=${display} \
        ${lib.getExe pkgs.xdotool} type --delay 20 --file -
    '';
    # The second launch exits 0 either way; only the app's log says whether it took.
    checkUnlocked = pkgs.writeShellScript "bramble-sleepwalker-unlocked" ''
      if ! ls ${homeDir}/.local/share/app.bramble.desktop/vaults/*.vlt >/dev/null 2>&1; then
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
  in {
    age.secrets.bramble-master-password.rekeyFile = "${inputs.self.outPath}/secrets/imladris/bramble-master-password.age";
    environment.systemPackages = [screen typeCode];

    systemd.services.bramble-sleepwalker = {
      description = "bramble-sleepwalker";
      wantedBy = ["multi-user.target"];
      after = ["network-online.target"];
      wants = ["network-online.target"];
      unitConfig.RequiresMountsFor = [homeDir];
      environment = {
        HOME = homeDir;
        XDG_RUNTIME_DIR = "/run/bramble-sleepwalker";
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
          StateDirectory = "bramble-sleepwalker";
          StateDirectoryMode = "0700";
          RuntimeDirectory = "bramble-sleepwalker";
          LoadCredential = "password:${config.age.secrets.bramble-master-password.path}";
          ExecStart = "${pkgs.dbus}/bin/dbus-run-session --dbus-daemon=${pkgs.dbus}/bin/dbus-daemon -- ${session}";
          ExecStartPost = "+${checkUnlocked}";
          Restart = "on-failure";
          RestartSec = 30;
        };
    };

    users.users.bramble = {
      isSystemUser = true;
      group = "bramble";
    };
    users.groups.bramble = {};

    fileSystems.${homeDir} = {
      device = "fast/services/bramble-sleepwalker";
      fsType = "zfs";
    };
  }
