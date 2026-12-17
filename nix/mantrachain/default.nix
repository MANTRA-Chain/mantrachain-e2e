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
  rev = "36da3d6a2e74579296004b4573872b9e8f7d706a";
  hash = "sha256-aKLZWp4b+tCyI76YhC4pStZLWr5Br5GMoStHTDfLZ3A=";
  vendorHash = "sha256-2W0Y5Gc9w8/3Pxbq9Sst6ZvBMx1qMlZaZiY2Ys7gQdk=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
