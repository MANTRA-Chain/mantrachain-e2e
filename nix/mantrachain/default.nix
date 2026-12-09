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
  rev = "58ed4b23ced58d209c2801b5301d31b45a04ad3e";
  hash = "sha256-Wy7UKXLQYkSaZXlAJ6TB0DIz3hVuNp9MRVNFeJiE0dY=";
  vendorHash = "sha256-+/S+ThiRIUvS4J2HiVe6fcdgb24ks603vYLITxN9ex0=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
