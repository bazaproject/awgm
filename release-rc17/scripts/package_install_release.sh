#!/usr/bin/env bash
# Assemble versioned GitHub Release assets from verified build inputs.
set -Eeuo pipefail
umask 077

if (( $# != 4 )); then
    echo 'Usage: package_install_release.sh VERSION COMMIT WG_IMAGE_TAR_GZ OUTPUT_DIR' >&2
    exit 2
fi

version="$1"
commit="$2"
image="$3"
output="$4"
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.-]+)?$ ||
      ! "$commit" =~ ^[a-f0-9]{40}$ || ! -f "$image" || -L "$image" || ! -s "$image" ]]; then
    echo 'Expected a release version, a full Git commit and a regular Docker image archive.' >&2
    exit 2
fi

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
manager_paths=(awg-manager manager.py modules templates patches)
git -C "$root" archive --format=tar.gz --prefix=awgm-source/ "$commit" \
    install.sh "${manager_paths[@]}" >"$work/awgm-source.tar.gz"
tar --no-same-owner --no-same-permissions -xzf "$work/awgm-source.tar.gz" -C "$work"
manager="$work/awgm-manager"
mkdir -- "$manager"
for path in "${manager_paths[@]}"; do
    cp -R -- "$work/awgm-source/$path" "$manager/"
done
printf '%s\n' "$version" >"$manager/VERSION"
chmod -R u=rwX,go=rX "$manager"
chmod 0755 "$manager/awg-manager"
/bin/sh -n "$manager/awg-manager"
test -f "$manager/modules/manager_rollback.py"
tar -C "$work" -czf "$work/awgm-manager.tar.gz" awgm-manager
python3 -I -B - "$manager" "$work/awgm-manager.tar.gz" "$version" <<'PY'
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, sys.argv[1])
from modules.manager_update import MAX_DOWNLOAD, _check_staged_manager, _unpack, version_key

archive = Path(sys.argv[2])
version = sys.argv[3]
version_key(version)
if archive.stat().st_size > MAX_DOWNLOAD:
    raise SystemExit("[ERROR] Manager archive exceeds the download size limit")
with TemporaryDirectory() as stage:
    _unpack(archive.read_bytes(), Path(stage), version)
    _check_staged_manager(Path(stage))
print("[OK] Manager archive passed update and startup checks")
PY

cp -- "$image" "$work/wg-easy-image.tar.gz"
tar -C "$work" -cf "$work/awgm-bundle.tar" awgm-source.tar.gz wg-easy-image.tar.gz

digest=$(sha256sum "$work/awgm-bundle.tar" | cut -d' ' -f1)
url="https://github.com/bazaproject/awgm/releases/download/v${version}/awgm-bundle.tar"
git -C "$root" show "$commit:bootstrap.sh" >"$work/bootstrap.sh"
sed \
    -e "s|@AWGM_RELEASE_VERSION@|$version|g" \
    -e "s|@AWGM_BUNDLE_URL@|$url|g" \
    -e "s|@AWGM_BUNDLE_SHA256@|$digest|g" \
    "$work/bootstrap.sh" >"$work/install-awgm.sh"
bash -n "$work/install-awgm.sh"

cp -- "$manager/modules/manager_update.py" "$work/update-awgm.py"
assets=(install-awgm.sh awgm-bundle.tar awgm-manager.tar.gz update-awgm.py)
(cd "$work" && sha256sum "${assets[@]}" >SHA256SUMS)
mkdir -p -- "$output"
output=$(cd -- "$output" && pwd -P)
(cd "$work" && install -m 0644 -- "${assets[@]}" SHA256SUMS "$output/")
