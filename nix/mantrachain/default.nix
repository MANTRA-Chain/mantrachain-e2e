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
  rev = "88304550fabc50d548dc7b1fc8551bd18f5a21d0";
  hash = "sha256-4zEn9b3k6AD/J8vcevsWsxFn60vMtNFXatfgRr9wSoA=";
  vendorHash = "sha256-rEj9Hy00FPHrd+ysc9ZIg9Q7ibwgehgOuNWIMZHj4nY=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
