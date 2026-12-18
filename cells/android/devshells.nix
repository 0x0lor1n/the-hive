# Android shell: release APKs with a Rust core (gradle, cargo-ndk, Capacitor), signing, adb.
{inputs, ...}: let
  inherit (inputs) pkgs;

  ndkVersion = "27.3.13750724";
  buildTools = "36.0.0";

  sdk =
    ((pkgs.androidenv.override {licenseAccepted = true;}).composeAndroidPackages {
      platformVersions = ["36" "37.0"];
      # 35: Capacitor plugin modules still ask for it, and gradle cannot install into the store.
      buildToolsVersions = ["35.0.0" buildTools];
      includeNDK = true;
      ndkVersions = [ndkVersion];
    }).androidsdk;
  sdkRoot = "${sdk}/libexec/android-sdk";

  rust = (pkgs.extend (import inputs.rust-overlay)).rust-bin.stable."1.95.0".default.override {
    targets = [
      "aarch64-linux-android"
      "armv7-linux-androideabi"
      "x86_64-linux-android"
      "i686-linux-android"
      "wasm32-unknown-unknown"
    ];
  };

  # Build scripts run `rustup target add`; the targets are in the toolchain above.
  rustup = pkgs.writeShellScriptBin "rustup" "exit 0";

  # Same switcher as the repo shell: `cd "$(dev)"` gets back out.
  dev = pkgs.writeShellApplication {
    name = "dev";
    runtimeInputs = with pkgs; [git direnv coreutils];
    text = builtins.readFile "${inputs.self.outPath}/nix/dev.sh";
  };
in {
  android = pkgs.mkShellNoCC {
    name = "android";
    packages = with pkgs; [
      sdk
      jdk21
      rust
      rustup
      cargo-ndk
      wasm-pack
      nodejs_24
      pnpm_10
      dev
    ];

    ANDROID_HOME = sdkRoot;
    ANDROID_SDK_ROOT = sdkRoot;
    ANDROID_NDK_HOME = "${sdkRoot}/ndk/${ndkVersion}";
    JAVA_HOME = pkgs.jdk21.home;
    # AGP's aapt2 from Maven is a generic-linux binary.
    GRADLE_OPTS = "-Dorg.gradle.project.android.aapt2FromMavenOverride=${sdkRoot}/build-tools/${buildTools}/aapt2";

    shellHook = ''
      # apksigner, aapt2, zipalign: the SDK wrapper puts only platform-tools on PATH.
      export PATH="${sdkRoot}/build-tools/${buildTools}:$PATH"
    '';
  };
}
