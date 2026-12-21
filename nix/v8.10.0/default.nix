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
  rev = "a4ba3c1151abbc65b1d6baab32df71c7a1b57852";
  hash = "sha256-jagGPE3XgmxV9/3dtqjKgzyor6+tGLJcoG5noiqRCCc=";
  vendorHash = "sha256-P5VO+q2xquASBeiZ8RlkI8tQNKmpLJurV/cM0XyKEgw=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
