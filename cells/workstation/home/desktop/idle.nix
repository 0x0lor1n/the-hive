# swayidle — idle management daemon for Wayland.
# Vanilla dwl has no dwl-msg IPC binary, so the DPMS toggle uses wlopm.
{
  pkgs,
  lib,
  idleLock,
  ...
}: let
  # swaylock never tells logind, so apps that watch LockedHint (Bramble) miss the lock.
  lockscreen = pkgs.writeShellApplication {
    name = "lockscreen";
    runtimeInputs = with pkgs; [swaylock systemd procps coreutils];
    text = ''
      hint() {
        busctl call org.freedesktop.login1 /org/freedesktop/login1/session/auto \
          org.freedesktop.login1.Session SetLockedHint b "$1" || true
      }
      # A second swaylock fails on ext-session-lock and would clear the hint under the first.
      pgrep -xu "$(id -u)" swaylock >/dev/null && exit 0
      hint true
      ready=$(mktemp -u)
      mkfifo "$ready"
      (swaylock -F -R 3 3>"$ready" || true; hint false) &
      # Returns once the screen is locked, as swaylock -f did: before-sleep relies on it.
      read -r _ <"$ready" || true
      rm -f "$ready"
    '';
  };
  lock = "${lockscreen}/bin/lockscreen";
in {
  home.packages = [lockscreen];

  services.swayidle = {
    enable = true;
    events = lib.optionalAttrs idleLock {
      before-sleep = lock;
      lock = lock;
    };
    timeouts =
      lib.optional idleLock {
        timeout = 300;
        command = lock;
      }
      ++ [
        {
          timeout = 600;
          command = "${pkgs.wlopm}/bin/wlopm --off '*'";
          resumeCommand = "${pkgs.wlopm}/bin/wlopm --on '*'";
        }
      ]
      ++ lib.optional idleLock {
        timeout = 1800;
        command = "${pkgs.systemd}/bin/systemctl suspend";
      };
  };
}
