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
  rev = "a2ad5488d90068101906612de8ddcc186720b208";
  hash = "sha256-Z/XeoLKbwmQxmL5L6eNFtuM06HKfVf5HjS+ODhqz7R4=";
  vendorHash = "sha256-hp2th3fR1c+wKRMjYNhvQ5+M+LNS17EVRpHK4J3JecU=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
