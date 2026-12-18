{
  # Android app builds. Tooling only: read by no host.
  inputs = {
    # Non-flake: only its overlay is imported, so no second nixpkgs gets locked.
    rust-overlay = {
      url = "github:oxalica/rust-overlay/89e26eeaafa88a2ede4778734acc794ff0299beb";
      flake = false;
    };
  };
  outputs = i: i;
}
