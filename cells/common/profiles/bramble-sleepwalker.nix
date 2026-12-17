# Bramble member that never sleeps: the desktop app headless on imladris, vault on a
# dataset (sanoid + warm1: the vault's backup), unlocked by hand over VNC after each start.
# The keyring has no password: a copy of the dataset joins the sync group as imladris.
# Dataset, once, before the first deploy:
#   zfs create -o mountpoint=legacy fast/services/bramble-sleepwalker
{inputs, ...}: let
  inherit (import ./__bramble.nix {inherit inputs;}) packages hardening;
in
  {
    lib,
    pkgs,
    ...
  }: let
    homeDir = "/var/lib/bramble-sleepwalker";
    display = ":1";
    # gnome-keyring keeps the sync key across reboots (the kernel keyring does not).
    session = pkgs.writeShellScript "bramble-sleepwalker-session" ''
      ${pkgs.gnome-keyring}/bin/gnome-keyring-daemon --start --components=secrets >/dev/null
      mkdir -m 1777 -p /tmp/.X11-unix
      # No abstract socket: only the unit's PrivateTmp reaches the display.
      ${pkgs.xvfb}/bin/Xvfb ${display} -nolisten tcp -nolisten local -ac -screen 0 1100x900x24 &
      for _ in $(seq 100); do [ -S /tmp/.X11-unix/X${lib.removePrefix ":" display} ] && break; sleep 0.1; done
      exec ${lib.getExe packages.bramble} --hidden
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
    # Prints the app's clipboard (a pairing code copied with Ctrl+C). Reading it does not crash it.
    clip = pkgs.writeShellScriptBin "bramble-sleepwalker-clip" ''
      exec systemd-run --pipe --wait --quiet --collect -p User=bramble -p PrivateTmp=yes \
        -p JoinsNamespaceOf=bramble-sleepwalker.service -E DISPLAY=${display} \
        ${lib.getExe pkgs.xclip} -o -selection clipboard
    '';
  in {
    environment.systemPackages = [screen typeCode clip];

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
          ExecStart = "${pkgs.dbus}/bin/dbus-run-session --dbus-daemon=${pkgs.dbus}/bin/dbus-daemon -- ${session}";
          # Closing its window over VNC ends the app with status 0.
          Restart = "always";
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
