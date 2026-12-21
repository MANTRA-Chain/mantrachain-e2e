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
  rev = "62a59b0ebdd446348ea6ab80c326e8eece668dde";
  hash = "sha256-EUZjw/2PK/K1TVJ+HshyevvI/p9JyZ/lYOIK49eX5mw=";
  vendorHash = "sha256-O3hzw+Va/Ob/Y35xadZ97eLRlnR8QmHkM4udSAJVPOw=";
  wasmvmVersion = "v3.0.10";
  goVersion = "1.26";
}
