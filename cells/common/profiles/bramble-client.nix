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
    # The vault and its sync state; window.json.
    dirs = [".local/share/app.bramble.desktop" ".config/app.bramble.desktop"];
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
  in {
    environment.systemPackages = [packages.bramble sleepwalkerView];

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
