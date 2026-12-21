# Shared by the grayjay-*.nix profiles: packages built from the grayjay-desktop input, ports, unit hardening.
{inputs}: let
  inherit (inputs) pkgs grayjay-desktop;
  inherit (pkgs) lib;
  # Upstream's release number; App.Version is the AssemblyVersion minor.
  version = lib.pipe "${grayjay-desktop}/app.grayjay.Grayjay.metainfo.xml" [
    builtins.readFile
    (lib.splitString "\n")
    (map (builtins.match " *<release version=\"([0-9]+)\".*"))
    (lib.findFirst (m: m != null) (throw "grayjay: no release in metainfo"))
    lib.head
  ];
  # frontend and libcurlshim take version and src from this argument.
  base = {
    inherit (pkgs.grayjay) pname meta;
    inherit version;
    src = grayjay-desktop;
  };
in {
  packages = {
    grayjay =
      (pkgs.grayjay.override {
        grayjay-frontend = pkgs.grayjay-frontend.override {grayjay = base;};
        grayjay-libcurlshim = pkgs.grayjay-libcurlshim.override {grayjay = base;};
      }).overrideAttrs (old: {
        inherit version;
        src = grayjay-desktop;
        patches = (old.patches or []) ++ [./grayjay-relay-env.patch];
        versionForDotnet = "${version}.0.0.0";
        dotnetBuildFlags = ["-p:AssemblyVersion=1.${version}.0.0"];
      });
    grayjay-relay = pkgs.buildDotnetModule {
      pname = "grayjay-relay";
      # Passed to NuGet as Version, which must be SemVer.
      version = "0.0.0-g${grayjay-desktop.shortRev}";
      src = "${grayjay-desktop}/SyncServer";
      projectFile = "SyncServer/SyncServer.csproj";
      nugetDeps = ./grayjay-relay-deps.json;
      # SyncShared targets net8.0: its ref packs come from sdk_8_0, not NuGet.
      dotnet-sdk = with pkgs.dotnetCorePackages; combinePackages [sdk_9_0 sdk_8_0];
      dotnet-runtime = pkgs.dotnetCorePackages.aspnetcore_9_0;
      # Metrics are hard-coded to every interface; br-lan is trusted on the router.
      postPatch = ''
        substituteInPlace SyncServer/Program.cs \
          --replace-fail 'http://0.0.0.0:3131' 'http://127.0.0.1:3131'
      '';
      runtimeDeps = [pkgs.openssl pkgs.libsodium];
      executables = ["SyncServer"];
      meta.mainProgram = "SyncServer";
    };
  };
  ports = {
    # Hard-coded upstream on both the relay and the clients.
    grayjay-relay = 9000;
    grayjay-relay-metrics = 3131;
  };
  # Public half of key.txt on minas-tirith; clients refuse any other relay.
  relayPublicKey = "AX8BuFjcL3GaqiiG37OqHokJiQPrbdTZ7J52x9SWPkk=";
  hardening = {
    PrivateTmp = true;
    ProtectSystem = "strict";
    ProtectHome = true;
    NoNewPrivileges = true;
  };
}
