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
  rev = "be19786bb82c921bd41f340a8c80539b4325b6cd";
  hash = "sha256-POI0ZHfSSxqsqK8b+INGuOgr5LBnDyHZN5Idk84OIck=";
  vendorHash = "sha256-+/S+ThiRIUvS4J2HiVe6fcdgb24ks603vYLITxN9ex0=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
