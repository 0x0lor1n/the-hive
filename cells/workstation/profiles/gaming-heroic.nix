# penrose-only. Muxless PRIME: i915 keeps scanout, Heroic's runtime gets the
# offload variables so every game renders on the Quadro. Heroic downloads
# GE-Proton and umu into ~/.config/heroic itself. All of it lives in /state:
# re-downloadable, so out of backups.
{
  inputs,
  cell,
}: {
  pkgs,
  host,
  ...
}: {
  environment.systemPackages = [
    (pkgs.heroic.override {
      extraEnv = {
        __NV_PRIME_RENDER_OFFLOAD = "1";
        __NV_PRIME_RENDER_OFFLOAD_PROVIDER = "NVIDIA-G0";
        __GLX_VENDOR_LIBRARY_NAME = "nvidia";
        __VK_LAYER_NV_optimus = "NVIDIA_only";
        # Mesa's device_select layer runs after NV_optimus and puts the i915
        # back at index 0, where DXVK picks.
        NODEVICE_SELECT = "1";
      };
    })
    pkgs.mangohud_git
  ];

  hardware.graphics = {
    enable32Bit = true;
    # Inert until a game is launched with LOW_LATENCY_LAYER=1.
    extraPackages = [pkgs.low-latency-layer];
  };

  services.ananicy = {
    enable = true;
    package = pkgs.ananicy-cpp;
    rulesProvider = pkgs.ananicy-rules-cachyos_git;
  };

  # `users` form, unlike host-elster.nix: the account is in users.users
  # (layer-users-local), not NSS-only.
  environment.persistence."/state".users.${host.userName}.directories =
    map (directory: {
      inherit directory;
      mode = "0700";
    }) [
      ".config/heroic"
      ".config/legendary"
      ".local/share/umu"
      "Games"
    ];
}
