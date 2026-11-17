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
  version = "v8.9.0";
  owner = "MANTRA-Chain";
  rev = "b4ada9aaf2bf42a370f86e2d1c1e0518f3972c39";
  hash = "sha256-UgsgVj4PJ12AdHbSyaif/yoQF8xfB5MYsZrSkFWNv2I=";
  vendorHash = "sha256-WxIMmApR+PdFvwqkEFIKEYYp6O5FpXWdKPkqyIoIDIM=";
  wasmvmVersion = "v3.0.8";
  goVersion = "1.26";
}
