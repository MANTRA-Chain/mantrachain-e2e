{
  pkgs ? (builtins.getFlake (toString ../..)).legacyPackages.${builtins.currentSystem or "x86_64-linux"},
  useLiteMode ? false
}:
let
  # lite mode upgrades into whichever mantrachaind is on PATH, skipping this wrapper
  localMantrachaindWrapper = pkgs.writeShellScriptBin "mantrachaind" ''
    WRAPPER_DIR="$(dirname "$(readlink -f "$0" 2>/dev/null || realpath "$0" 2>/dev/null || echo "$0")")"
    REAL_MANTRACHAIND=""
    IFS=':' read -ra PATH_ARRAY <<< "$PATH"
    for dir in "''${PATH_ARRAY[@]}"; do
      if [ "$dir" != "$WRAPPER_DIR" ] && [ -x "$dir/mantrachaind" ]; then
        REAL_MANTRACHAIND="$dir/mantrachaind"
        break
      fi
    done
    if [ -z "$REAL_MANTRACHAIND" ] || [ ! -x "$REAL_MANTRACHAIND" ]; then
      echo "Error: mantrachaind not found in PATH" >&2
      exit 1
    fi
    exec "$REAL_MANTRACHAIND" "$@"
  '';
  releases = {
    "v8.7.0-pre.1" = pkgs.callPackage ../../nix/v8.7.0/default.nix { };
    "v8.8.0" = pkgs.callPackage ../../nix/v8.8.0/default.nix { };
    # the released line: cometbft v0.38, so comet keeps the flood mempool
    "v8.10.0-pre.1" = pkgs.callPackage ../../nix/v8.10.0/default.nix { };
    "v8.11.0" = if useLiteMode then localMantrachaindWrapper else pkgs.mantrachaind;
  };
  packageName = "upgrade-test-package" + (if useLiteMode then "-lite" else "-full");
in
pkgs.linkFarm packageName (
  pkgs.lib.mapAttrsToList (name: path: { inherit name path; }) releases
)
