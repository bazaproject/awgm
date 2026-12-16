#!/usr/bin/env bash
# Assemble RC10 from the published RC9 files and verify every source blob.
set -Eeuo pipefail
export LC_ALL=C
umask 022
base=https://github.com/bazaproject/awgm/releases/download/v1.0.0-rc.9
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
output="$RUNNER_TEMP/awgm-release"
mkdir -p "$output"
root=$PWD
cd "$work"
curl -fsSL --retry 4 --retry-all-errors --proto '=https' --proto-redir '=https' "$base/awgm-bundle.tar" -o base.tar
echo '27d17aeff3ed19b876e2c103d088af33fc2f60a3e7c800d91f86cbe9c33af35b  base.tar' | sha256sum -c
curl -fsSL --retry 4 --retry-all-errors --proto '=https' --proto-redir '=https' "$base/wg-easy-patched-source.tar.gz" -o wg-easy-patched-source.tar.gz
echo '0ca3f24271fbfaafff4c3fad530ca593cdf23de038340d2a545a8b6b612a137f  wg-easy-patched-source.tar.gz' | sha256sum -c
mv wg-easy-patched-source.tar.gz "$output/"
tar xf base.tar awgm-source.tar.gz wg-easy-image.tar.gz
tar xzf awgm-source.tar.gz
patch --batch --fuzz=0 -p1 -d awgm-source < "$root/rc10.patch"
(
  cd awgm-source
  find . -type f -printf '%P\n' | while IFS= read -r file; do
    printf '%s  %s\n' "$(git hash-object --no-filters "$file")" "$file"
  done | sort > ../actual.txt
)
diff -u "$root/manifest.txt" actual.txt
test -z "$(find awgm-source ! -type d ! -type f -print -quit)"
test "$(git hash-object --no-filters "$root/bootstrap.sh")" = 5728b4e3e288c4bba049f4ea7954a36cd355beee
echo "Verified $(wc -l < actual.txt) manager files"
find awgm-source -type d -exec chmod 755 {} +
find awgm-source -type f -exec chmod 644 {} +
chmod 755 awgm-source/install.sh
chmod 644 wg-easy-image.tar.gz
tar --format=gnu --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -cf - awgm-source | gzip -n > awgm-source.tar.gz
chmod 644 awgm-source.tar.gz
tar --format=gnu --mtime=@0 --owner=0 --group=0 --numeric-owner -cf "$output/awgm-bundle.tar" awgm-source.tar.gz wg-easy-image.tar.gz
cd "$output"
hash=$(sha256sum awgm-bundle.tar | cut -d' ' -f1)
sed -e 's|@AWGM_RELEASE_VERSION@|1.0.0-rc.10|g' -e 's|@AWGM_BUNDLE_URL@|https://github.com/bazaproject/awgm/releases/download/v1.0.0-rc.10/awgm-bundle.tar|g' -e "s|@AWGM_BUNDLE_SHA256@|$hash|g" "$root/bootstrap.sh" > install-awgm.sh
bash -n install-awgm.sh
sha256sum install-awgm.sh awgm-bundle.tar wg-easy-patched-source.tar.gz | tee SHA256SUMS
sha256sum -c SHA256SUMS
echo "digest=$(sha256sum SHA256SUMS | cut -d' ' -f1)" >> "$GITHUB_OUTPUT"
