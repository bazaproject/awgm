#!/usr/bin/env bash
# One-time, pinned bridge for AWGM RC2–RC11. Does not install or restart VPN.
set -Eeuo pipefail
umask 077

if [[ "$EUID" -ne 0 ]]; then
    echo '[ОШИБКА] Запустите обновление через sudo.' >&2
    exit 1
fi
if [[ "$(uname -s)" != Linux ]] || ! command -v python3 >/dev/null; then
    echo '[ОШИБКА] Требуется Ubuntu VPS с python3.' >&2
    exit 1
fi

work=$(mktemp -d /tmp/awgm-update-bridge.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
base='https://github.com/bazaproject/awgm/releases/download/v1.0.0-rc.12'
curl -fsSL --retry 3 --proto '=https' --proto-redir '=https' \
    --connect-timeout 15 --max-time 120 \
    "$base/update-awgm.py" -o "$work/update-awgm.py"

printf '%s  %s\n' \
    'aeceff1c87163f0908e67bb864fe3a4db6a0394c2fc95177b711374ea1664e4c' \
    "$work/update-awgm.py" | sha256sum --check --status || {
        echo '[ОШИБКА] SHA-256 автономного обновлятора не совпадает.' >&2
        exit 1
    }
echo '[OK] Автономный обновлятор AWGM проверен по SHA-256.'
exec /usr/bin/python3 -I -B "$work/update-awgm.py"
