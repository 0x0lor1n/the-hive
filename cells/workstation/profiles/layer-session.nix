# Session layer: the NixOS side of any Wayland session (polkit, xdg-portal,
# hardware.graphics, greetd + tuigreet). DWL + home-manager live in
# layer-compositor.nix.
{
  inputs,
  cell,
}: {
  pkgs,
  config,
  lib,
  ...
}: let
  theme = inputs.cells.common.theme;
  tuigreet = lib.concatStringsSep " " [
    "${pkgs.tuigreet}/bin/tuigreet"
    "--time --remember --asterisks"
    # ratatui slot names -> console.colors below. Roles mirror hisilome
    # style.css: white=fujiWhite fg, darkgray=fujiGray muted,
    # blue=crystalBlue link, lightyellow=carpYellow highlight,
    # lightgreen=springGreen accent, magenta=oniViolet hover.
    # (gray is slot 7 = oldWhite, not fujiGray.)
    "--theme 'border=blue;text=white;prompt=lightyellow;time=darkgray;action=lightgreen;button=magenta;container=black;input=white'"
    "--cmd /etc/dwl/session"
  ];
  # The VT's palette for tuigreet's ANSI names; dpi-aware sizes the font per output.
  greeterFoot = (pkgs.formats.ini {}).generate "greeter-foot.ini" {
    main = {
      # greeter has no HM fontconfig, so `monospace` would not be the session's.
      font = "JetBrainsMono Nerd Font:size=11";
      dpi-aware = "yes";
    };
    colors-dark =
      {
        foreground = theme.roles.fg;
        background = theme.roles.bg;
      }
      // builtins.listToAttrs (lib.imap0 (i: c: {
          name =
            if i < 8
            then "regular${toString i}"
            else "bright${toString (i - 8)}";
          value = c;
        })
        theme.ansi);
  };
in {
  # wlroots takes the seat from logind. Enabling seatd as well would contend
  # for seat0.
  security.polkit.enable = true;

  # pipewire arrives implicitly (greetd -> displayManager -> graphical-desktop),
  # but that chain does not pull rtkit: without it pipewire and wireplumber log
  # "RTKit error: ServiceUnknown" and fall back to MaxRealtimePriority 1,
  # leaving the audio graph without realtime scheduling.
  security.rtkit.enable = true;

  # pipewire 1.6.9 segfaults in mod.x11-bell when Xwayland goes away (wlroots
  # starts it with -terminate); clients that don't reconnect (Chromium/Electron:
  # Teams, Slack) are left with no audio devices. Nothing here needs the X bell.
  services.pipewire.extraConfig.pipewire."90-no-x11-bell"."context.properties"."module.x11.bell" = false;

  # Any local active session may power off / reboot / suspend without the
  # admin password. The default is active=yes only for the single-session
  # case; with the local user's SSH session or a second seat open, logind
  # switches to the *-multiple-sessions actions, which want auth_admin, and
  # the Entra user (no wheel) cannot satisfy that.
  security.polkit.extraConfig = ''
    polkit.addRule(function(action, subject) {
      if (subject.local && subject.active &&
          action.id.match(/^org\.freedesktop\.login1\.(power-off|reboot|suspend|hibernate)(-multiple-sessions)?$/)) {
        return polkit.Result.YES;
      }
    });
  '';

  # GPU-independent session environment. NixOS-level, not home.sessionVariables:
  # tuigreet's `--cmd` never sources ~/.profile, so HM vars are invisible to the
  # compositor greetd execs.
  environment.variables.LIBSEAT_BACKEND = "logind";

  # XKB reaches dwl only through compositorEnvironment (environment.variables
  # does not survive greetd's PAM-clean env). mkDefault: a platform profile
  # overrides the toggle where the host steals the chord.
  session.compositorEnvironment = {
    XKB_DEFAULT_RULES = lib.mkDefault "evdev";
    XKB_DEFAULT_MODEL = lib.mkDefault "pc105";
    XKB_DEFAULT_LAYOUT = lib.mkDefault "us,ru";
    XKB_DEFAULT_OPTIONS = lib.mkDefault "grp:alt_shift_toggle";
  };

  # Screen sharing, file pickers. "*" keeps the pre-1.17 behaviour (first
  # implementation found) now that 1.17+ wants explicit config.
  xdg.portal.enable = true;
  xdg.portal.wlr.enable = true;
  xdg.portal.extraPortals = [pkgs.xdg-desktop-portal-gtk];
  xdg.portal.config.common.default = "*";

  hardware.graphics.enable = true;
  programs.dconf.enable = true;
  services.dbus.enable = true;

  # No autologin: the password is the last auth boundary once the TPM unlocks
  # the pool silently.
  #
  # XDG_SESSION_TYPE=wayland matters: pam_systemd reads it when opening the
  # session. Without it logind opens a Type=tty session and may revoke the
  # keyboard FDs before wlroots upgrades the type -> dead keyboard in the
  # compositor. Only the session type belongs here: XDG_CURRENT_DESKTOP set
  # this way does not survive into the user session — layer-compositor's
  # dwl-session exports it right before exec dwl.
  systemd.services.greetd.environment = {
    XDG_SESSION_TYPE = "wayland";
  };

  # Kanagawa Wave on the kernel VT: tuigreet only names ANSI colours (--theme
  # below), so the actual hexes come from the console palette — theme.ansi's
  # 16 slots: black red green yellow blue magenta cyan white, then bright.
  console.colors = theme.ansi;
  console.earlySetup = true;

  # tuigreet reads /etc/tuigreet/config.toml; CLI flags below win over it.
  environment.etc."tuigreet/config.toml".text = ''
    [display]
    show_time = true
    greeting = "NixOS ${config.networking.hostName} (nix-rensa)"
    align_greeting = "center"

    [remember]
    username = true
    session = false
    user_session = true
  '';

  services.greetd = {
    enable = true;
    settings.default_session = {
      # /etc/dwl/session (layer-compositor.nix) runs `dwl -s <startup>`; dwl's
      # own pipe feeds dwl-status, so nothing here may sit between them.
      # cage -m last: the dock's monitor alone when present, else the panel.
      command =
        if config.session.render10bpc
        then "${cell.packages.cage-10bpc}/bin/cage -s -m last -- ${pkgs.foot}/bin/foot -c ${greeterFoot} ${tuigreet}"
        else tuigreet;
      user = "greeter";
    };
  };

  # `--remember` writes /var/cache/tuigreet/lastuser; keep it across @blank
  # so the greeter is prefilled with the last login.
  environment.persistence."/persist".directories = [
    {
      directory = "/var/cache/tuigreet";
      user = "greeter";
      group = "greeter";
      mode = "0755";
    }
  ];

  fonts.packages = with pkgs; [
    nerd-fonts.jetbrains-mono
    nerd-fonts.symbols-only
    inter
    noto-fonts
    noto-fonts-color-emoji
  ];

  # Nerd Font icons live in the Private Use Area, and Firefox refuses system
  # font fallback for PUA codepoints (gfxTextRun.cpp: "we only support such
  # codepoints when used with an explicitly-specified font"). So any page whose
  # font-family names a font we don't have (Consolas, Menlo, ...) renders the
  # icons as tofu, while foot/Chromium are fine. The one hook Firefox gives us:
  # it asks fontconfig to substitute "<family>, -moz-sentinel" and treats every
  # family fontconfig inserts *before* the sentinel as explicitly named.
  # Appending Symbols Nerd Font to every non-sentinel pattern lands it in that
  # list; for everyone else it's just a symbols font at the tail of fallback.
  fonts.fontconfig.localConf = ''
    <match target="pattern">
      <test name="family" compare="not_eq"><string>-moz-sentinel</string></test>
      <edit name="family" mode="append"><string>Symbols Nerd Font</string></edit>
    </match>
  '';

  # Only the PAM file; HM configures swaylock itself (programs.swaylock).
  security.pam.services.swaylock = {};

  # Qt apps read their palette from qt5ct/qt6ct (home/desktop/qt.nix); the
  # "qt5ct" platform theme installs both plugins, qt6ct answers to either key.
  qt = {
    enable = true;
    platformTheme = "qt5ct";
  };

  # Chromium-based apps (microsoft-edge) run Wayland-native, not XWayland.
  environment.sessionVariables.NIXOS_OZONE_WL = "1";

  # Claude Code keeps ~/.claude.json (onboarding, oauth account, per-project
  # state) outside ~/.claude unless told otherwise. Pointing it inside makes
  # one persisted directory cover both users (layer-users-local, auth-entra).
  # $HOME is rewritten to @{HOME} for pam_env, so this reaches the greetd
  # session too.
  environment.sessionVariables.CLAUDE_CONFIG_DIR = "$HOME/.claude";
}
