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
  rev = "ea8edac310b7db25c1145096dcc05983bed9108a";
  hash = "sha256-AHzQvT60IVE3oiVaZEyFdmrBLsb3hhzZbxINAV/uMIM=";
  vendorHash = "sha256-hY6+3iyjre/eNka1MpPrtuWvVLu4b6LoATw33LsZWU0=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
