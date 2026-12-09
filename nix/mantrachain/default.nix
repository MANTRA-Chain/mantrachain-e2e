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
  rev = "c5f6c53906c7a60cb8bad462e5ac8cce834729b8";
  hash = "sha256-V/0bDBcFaGvdmBnXuYeORBtGETQUfB2a9lrJiu/hkzc=";
  vendorHash = "sha256-F1RKjL8mwtzgU30yzCR5+d/vkGKR+DNK39096d7kcHQ=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
