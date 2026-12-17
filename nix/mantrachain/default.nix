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
  rev = "92d226710bfff942efd9834ee72864234d9c329b";
  hash = "sha256-N2Zs7Sp5+qJ+KRWIFh3UpuR6U1o3tyT78zOmP0ckxFw=";
  vendorHash = "sha256-9X5Ojt4zgyIRovddrU8s9pjwlQo8VXABUYk9aTsFnlI=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
