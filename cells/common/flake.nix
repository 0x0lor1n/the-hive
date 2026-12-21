{
  # Shared by every machine class. Workstation-only inputs belong in their own
  # cell: a root or common input is fetched by every host.
  inputs = {
    impermanence.url = "github:nix-community/impermanence/fa627f4c8b8e92f58f58a73d99ee4e1304e64eb2";
    utils.url = "gitlab:rensa-nix/utils/v0.1.2?dir=lib";
    # Upstream, pinned to a desktop release commit; consumed only by
    # profiles/*bramble*.nix.
    bramble.url = "github:bramble-sh/bramble/271dea337cdecf086ac88f1dda07d23c2547133b";
    # Upstream master, rev in flake.lock; consumed only by profiles/*grayjay*.nix.
    grayjay-desktop = {
      url = "git+https://gitlab.futo.org/videostreaming/Grayjay.Desktop.git?submodules=1&lfs=1";
      flake = false;
    };
  };

  outputs = i:
    i
    // {
      utilsLib = i.utils.lib {inherit (i.parent.pkgs) lib;};
    };
}
