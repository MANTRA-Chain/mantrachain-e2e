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
  rev = "9e9d0f4b91c7003ed0fa0e54b0fb945610d6247b";
  hash = "sha256-i+OVNE0YSmNEGfru4yy9+T3a/sbxio2sPOkCJCU4Fuk=";
  vendorHash = "sha256-J6ZzJ7CDAwpvjJnQJddPc6OEIGHAx++xPbji/8hYzWA=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
