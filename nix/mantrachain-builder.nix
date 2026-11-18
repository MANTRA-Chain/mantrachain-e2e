{
  lib,
  stdenv,
  buildGo125Module,
  buildGo126Module,
  fetchFromGitHub,
  fetchurl,
  pkgsStatic,
}:
{
  version ? "v7.0.0",
  # must satisfy the go directive in the release's go.mod
  goVersion ? "1.25",
  pname ? "mantrachain",
  owner ? "MANTRA-Chain",
  repo ? "mantrachain",
  rev,
  hash,
  vendorHash,
  wasmvmVersion ? "v3.0.0",
  nativeByteOrder ? true,
}:
let
  # Use static packages for Linux to ensure musl compatibility
  buildPackages = if stdenv.isLinux then pkgsStatic else { inherit stdenv buildGo125Module buildGo126Module; };
  buildStdenv = buildPackages.stdenv;
  buildGoModule' = buildPackages."buildGo${lib.replaceStrings [ "." ] [ "" ] goVersion}Module";

  # Release asset hashes per wasmvm version, from its checksums.txt
  wasmvmHashes = {
    "v3.0.0" = {
      darwin = "sha256-D3D8Ad1Jd8jRwlBDb6eVoMGlPDlKohI4rt0xe+kOdlQ=";
      linux-x86_64 = "sha256-zv5z8Mqlqeq6NzPGOc31BAxHRqk8IGcLpskof+OUSLo=";
      linux-aarch64 = "sha256-oElptPkxvh0uLz8jE6aKIKICaT9nVZ96rx3ZclCCOuw=";
    };
    "v3.0.8" = {
      darwin = "sha256-iG77pkCAMcqQZaCELlp/31+JHmYLgxtM5ysNAeQT3M4=";
      linux-x86_64 = "sha256-simchdSfrM89y7hJhPMPVeiHARHfmMEPAX+GIE0AdHA=";
      linux-aarch64 = "sha256-xzoNXTQONRiOE4WE3dZmKhYJAq3vGwiyCeONFrQ6TCg=";
    };
    "v3.0.10" = {
      darwin = "sha256-oLxN2eQb6C3rGFF5FMukfqywFwHDtzPPn5Jq2KiQSlo=";
      linux-x86_64 = "sha256-a2GlXcI86dBF+vDh42w7jXjEXpV76ca+lOtRyfGKRAY=";
      linux-aarch64 = "sha256-xYAkDEyBhiaHvT4oci0EZRHXTDxzVE0d8ohvaxPolpA=";
    };
  }.${wasmvmVersion};

  # Download wasmvm libraries as fixed-output derivations
  wasmvmLibs = {
    darwin = fetchurl {
      url = "https://github.com/CosmWasm/wasmvm/releases/download/${wasmvmVersion}/libwasmvmstatic_darwin.a";
      sha256 = wasmvmHashes.darwin;
    };
    linux-x86_64 = fetchurl {
      url = "https://github.com/CosmWasm/wasmvm/releases/download/${wasmvmVersion}/libwasmvm_muslc.x86_64.a";
      sha256 = wasmvmHashes.linux-x86_64;
    };
    linux-aarch64 = fetchurl {
      url = "https://github.com/CosmWasm/wasmvm/releases/download/${wasmvmVersion}/libwasmvm_muslc.aarch64.a";
      sha256 = wasmvmHashes.linux-aarch64;
    };
  };

  wasmvmLib =
    if buildStdenv.isDarwin then
      wasmvmLibs.darwin
    else if buildStdenv.isLinux && buildStdenv.hostPlatform.isAarch64 then
      wasmvmLibs.linux-aarch64
    else if buildStdenv.isLinux then
      wasmvmLibs.linux-x86_64
    else
      throw "Unsupported platform for wasmvm";

  tags =
    [
      "ledger"
      "ledger_zemu"
      "netgo"
      "osusergo"
      "pebbledb"
    ]
    ++ lib.optionals nativeByteOrder [ "nativebyteorder" ]
    ++ lib.optionals buildStdenv.isDarwin [ "static_wasm" ]
    ++ lib.optionals buildStdenv.isLinux [ "muslc" ];

  ldflags =
    [
      "-X github.com/cosmos/cosmos-sdk/version.Name=mantrachain"
      "-X github.com/cosmos/cosmos-sdk/version.AppName=${pname}"
      "-X github.com/cosmos/cosmos-sdk/version.Version=${version}"
      "-X github.com/cosmos/cosmos-sdk/version.BuildTags=${lib.concatStringsSep "," tags}"
      "-X github.com/cosmos/cosmos-sdk/version.Commit=${rev}"
    ]
    ++ [
      "-w"
      "-s"
      "-linkmode=external"
    ]
    ++ lib.optionals buildStdenv.isLinux [
      "-extldflags '-static -lm'"
    ];

in
buildGoModule' rec {
  inherit
    pname
    version
    tags
    ldflags
    vendorHash
    ;
  stdenv = buildStdenv;
  src = fetchFromGitHub {
    inherit owner repo rev hash;
  };
  proxyVendor = true;
  subPackages = [ "cmd/mantrachaind" ];
  env.CGO_ENABLED = "1";

  preBuild = ''
    mkdir -p $TMPDIR/lib
    cp ${wasmvmLib} $TMPDIR/lib/$(basename ${wasmvmLib.name})
    export CGO_LDFLAGS="-L$TMPDIR/lib $CGO_LDFLAGS"
  '';

  doCheck = false;
  meta = with lib; {
    description = "Official implementation of the mantra protocol";
    homepage = "https://www.mantrachain.io/";
    license = licenses.asl20;
    mainProgram = "mantrachaind" + buildStdenv.hostPlatform.extensions.executable;
    platforms = platforms.all;
  };
}
