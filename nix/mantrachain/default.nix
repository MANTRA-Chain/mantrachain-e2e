{
  lib,
  stdenv,
  buildGo125Module,
  buildGo126Module,
  fetchFromGitHub,
  fetchurl,
  pkgsStatic,
}:
let
  builder = import ../mantrachain-builder.nix {
    inherit lib stdenv buildGo125Module buildGo126Module fetchFromGitHub fetchurl pkgsStatic;
  };
in
builder {
  version = "v8.11.0";
  owner = "MANTRA-Chain";
  rev = "e8e83933a99613cec9e03b1572fcaf0ce7a32fee";
  hash = "sha256-GsFYjhF38waOUdS/HXtcUzfPIvB62OU53sxtDQr0OKg=";
  vendorHash = "sha256-64AoWER0W6PT1zf7iCCCXwymH0VXXMIpHI9KT3o6R9I=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
