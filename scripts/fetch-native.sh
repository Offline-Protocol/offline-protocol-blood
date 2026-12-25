#!/usr/bin/env bash
# Puts the SDK's native library where this package links it.
#
#   scripts/fetch-native.sh                      the release in SDK_VERSION, into vendor/lib
#   scripts/fetch-native.sh --from FILE          a library you built (cargo build --release
#                                                -p offline-protocol-uniffi), into vendor/lib
#   scripts/fetch-native.sh --to DIR [--from F]  into DIR, to install it or ship it with a program
#
# On macOS the copy in vendor/lib records its own absolute path, so programs and tests built here
# find it from anywhere. One written with --to keeps the release's @rpath name instead.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
repo="Offline-Protocol/offline-protocol-sdk"
dest="$root/vendor/lib"
from=""
relocatable=0

while [ $# -gt 0 ]; do
  case "$1" in
    --from) from="${2:?--from needs a file}"; shift 2 ;;
    --to) dest="${2:?--to needs a folder}"; relocatable=1; shift 2 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

case "$(uname -sm)" in
  "Darwin arm64") platform=macos-arm64; lib=liboffline_protocol_uniffi.dylib ;;
  "Linux x86_64") platform=linux-x86_64; lib=liboffline_protocol_uniffi.so ;;
  "Linux aarch64") platform=linux-aarch64; lib=liboffline_protocol_uniffi.so ;;
  *) echo "the SDK has no desktop library for $(uname -sm)" >&2; exit 1 ;;
esac

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

if [ -z "$from" ]; then
  version="$(cat "$root/SDK_VERSION")"
  archive="offline-protocol-$version-$platform.tar.gz"
  base="https://github.com/$repo/releases/download/v$version"
  echo "downloading $archive"
  curl -fsSL --proto '=https' --max-time 300 -o "$tmp/$archive" "$base/$archive"
  curl -fsSL --proto '=https' --max-time 60 -o "$tmp/SHA256SUMS.txt" "$base/SHA256SUMS.txt"
  want="$(awk -v name="$archive" '$2 == name || $2 == "*" name { print $1 }' "$tmp/SHA256SUMS.txt")"
  [ -n "$want" ] || { echo "SHA256SUMS.txt has no entry for $archive" >&2; exit 1; }
  if command -v sha256sum >/dev/null; then got="$(sha256sum "$tmp/$archive" | cut -d' ' -f1)"
  else got="$(shasum -a 256 "$tmp/$archive" | cut -d' ' -f1)"; fi
  [ "$got" = "$want" ] || { echo "checksum mismatch for $archive: got $got, want $want" >&2; exit 1; }
  mkdir "$tmp/unpacked"
  tar -xzf "$tmp/$archive" -C "$tmp/unpacked"
  from="$tmp/unpacked/$lib"
fi
[ -f "$from" ] || { echo "no library at $from" >&2; exit 1; }

mkdir -p "$dest"
dest="$(cd "$dest" && pwd -P)"
# A new file, not an overwrite: macOS kills a process whose signed library changes under it.
cp "$from" "$tmp/$lib"
if [ "$platform" = macos-arm64 ]; then
  if [ "$relocatable" = 1 ]; then id="@rpath/$lib"; else id="$dest/$lib"; fi
  install_name_tool -id "$id" "$tmp/$lib" 2>/dev/null
  codesign --force --sign - "$tmp/$lib" 2>/dev/null
fi
rm -f "$dest/$lib"
mv "$tmp/$lib" "$dest/$lib"
echo "$dest/$lib"
