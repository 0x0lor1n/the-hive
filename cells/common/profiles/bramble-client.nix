# Bramble password manager, desktop app: vault dirs persisted per desktop
# account, yggdrasil up at boot (the relay is reached over ygg only).
{inputs, ...}: let
  inherit (import ./__bramble.nix {inherit inputs;}) packages;
in
  {
    lib,
    pkgs,
    config,
    globals,
    ...
  }: let
    users = lib.filter (a: a.desktop) config.hive.accounts;
    # The vault and its sync state; window.json; the sync key (kernel keyring loses it on reboot);
    # the keystore our Android builds are signed with.
    dirs = [".local/share/app.bramble.desktop" ".config/app.bramble.desktop" ".local/share/keyrings" ".config/bramble"];
    home = a:
      if a.auth == "local"
      then a.home
      else "/home/${globals.entra.user.upn}";
    # Passwordless: anyone with the disk can join the sync group as this laptop; entries stay sealed.
    loginKeyring = pkgs.writeText "login.keyring" ''
      [keyring]
      display-name=Login
      ctime=0
      mtime=0
      lock-on-idle=false
      lock-after=false
    '';
    # imladris's window: tunnel + its screen helper over one ssh, the viewer once x11vnc answers.
    sleepwalkerView = pkgs.writeShellApplication {
      name = "bramble-sleepwalker-view";
      runtimeInputs = [pkgs.tigervnc];
      text = ''
        # The tunnel accepts before x11vnc listens; wait for its RFB greeting instead.
        rfb() { local g; { read -r -t 2 -N 3 g <&3 && [ "$g" = RFB ]; } 3<>/dev/tcp/127.0.0.1/5901; }
        (
          while kill -0 "$$"; do
            if rfb; then
              vncviewer localhost:5901 >/dev/null 2>&1 || true
              kill "$$"
              break
            fi
            sleep 1
          done
        ) 2>/dev/null &
        exec ssh -t -o ExitOnForwardFailure=yes -L 5901:localhost:5901 imladris sudo bramble-sleepwalker-screen
      '';
    };
    # imladris's clipboard into this one. Two ssh: under -t the sudo prompt would land in the pipe.
    sleepwalkerPaste = pkgs.writeShellApplication {
      name = "bramble-sleepwalker-paste";
      runtimeInputs = [pkgs.wl-clipboard];
      text = ''
        ssh -t imladris 'umask 077; sudo bramble-sleepwalker-clip > /dev/shm/bramble-clip'
        ssh imladris 'cat /dev/shm/bramble-clip; rm -f /dev/shm/bramble-clip' | wl-copy
        echo "bramble-sleepwalker-paste: copied, Ctrl+V"
      '';
    };
  in {
    environment.systemPackages = [packages.bramble sleepwalkerView sleepwalkerPaste];

    # Secret Service by D-Bus activation; no PAM, whose password sync would encrypt the keyring.
    services.gnome.gnome-keyring.enable = true;
    security.pam.services.login.enableGnomeKeyring = lib.mkForce false;

    # Seeded once in /persist (C skips an existing file); a missing keyring would need a prompter.
    systemd.tmpfiles.rules =
      lib.concatMap (a: let
        dir = "/persist${home a}/.local/share/keyrings";
        # Local accounts have no group of their own; tmpfiles drops a rule with an unknown one.
        group =
          if a.auth == "local"
          then config.users.users.${a.owner}.group
          else a.owner;
      in [
        "d ${dir} 0700 ${a.owner} ${group} -"
        "C ${dir}/login.keyring 0600 ${a.owner} ${group} - ${loginKeyring}"
        "f ${dir}/default 0600 ${a.owner} ${group} - login"
      ])
      users;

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
