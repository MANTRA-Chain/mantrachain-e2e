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
  rev = "dc66661f5925d100240fc4e2f98e9a9075a27fa5";
  hash = "sha256-SXnxx9J0ixQIPdbzh9t5Ph5sc85IlmwiQjQF+RIgoL8=";
  vendorHash = "sha256-42e4ZFIO680KioLjr5229nEBpJiYsiBiCTB4A+uEibM=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
