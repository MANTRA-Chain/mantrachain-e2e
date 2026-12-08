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
  rev = "61ff016662dfec1bfe699a389c38046eb378a4fa";
  hash = "sha256-12s2JKnyh7TToiM4zTO6AbVtgMmbO+WXqc/YQab0/3k=";
  vendorHash = "sha256-gJSJmrah6kJUX7N5CaBkSQufNAoFky3cEbcmIav4vPQ=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
