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
  version = "v8.10.0";
  owner = "MANTRA-Chain";
  rev = "3bafd6c9359ce6f0222dfedd384c8931d14ee1fe";
  hash = "sha256-jagGPE3XgmxV9/3dtqjKgzyor6+tGLJcoG5noiqRCCc=";
  vendorHash = "sha256-P5VO+q2xquASBeiZ8RlkI8tQNKmpLJurV/cM0XyKEgw=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
