#!/usr/bin/env bash
# The release packaging job stamps this template with the verified bundle.
set -Eeuo pipefail
umask 077

RELEASE_VERSION='1.0.0-rc.5'
BUNDLE_URL='https://github.com/bazaproject/awgm/releases/download/v1.0.0-rc.4/awgm-bundle-1.0.0-rc.5.tar'
BUNDLE_SHA256='3732ff897e602f9831016bcdcb8182c06f93fd6e3b84147fae0b6a299c18a12a'
INSTALL_DIR="/opt/awg-easy-manager"
MENU_COMMAND="/usr/local/bin/awgm"

usage() {
    printf 'Использование: bash install-awgm.sh [--check | --setup] [--bundle /путь/awgm-bundle.tar]\n'
}

die() {
    printf '[ОШИБКА] %s\n' "$*" >&2
    exit 1
}

mode=install
bundle_path=''
while (( $# )); do
    case "$1" in
        --check|--setup)
            if [[ "$mode" != install ]]; then usage >&2; exit 2; fi
            mode="${1#--}"
            ;;
        --bundle)
            if (( $# < 2 )) || [[ -n "$bundle_path" || -z "$2" || "$2" == --* ]]; then
                usage >&2
                exit 2
            fi
            bundle_path="$2"
            shift
            ;;
        --help|-h)
            usage
            exit 0
            ;;
        *)
            usage >&2
            exit 2
            ;;
    esac
    shift
done

trusted() {
    local ownership permissions
    [[ ! -L "$1" ]] || return 1
    ownership=$(stat -c '%u' -- "$1") && permissions=$(stat -c '%a' -- "$1") &&
        [[ "$ownership" == 0 && "$permissions" =~ ^[0-7]{3,4}$ ]] &&
        (( (8#$permissions & 8#022) == 0 ))
}

installed() {
    [[ -d "$INSTALL_DIR" && -f "$INSTALL_DIR/awg-manager" && -x "$INSTALL_DIR/awg-manager" ]] &&
        [[ -f "$INSTALL_DIR/manager.py" ]] &&
        trusted "$INSTALL_DIR" && trusted "$INSTALL_DIR/awg-manager" && trusted "$INSTALL_DIR/manager.py" &&
        [[ -L "$MENU_COMMAND" && "$(stat -c '%u' -- "$MENU_COMMAND")" == 0 ]] &&
        [[ "$(readlink -- "$MENU_COMMAND")" == "$INSTALL_DIR/awg-manager" ]]
}

is_wsl() {
    grep -qi microsoft /proc/sys/kernel/osrelease
}

unlock() {
    flock -u 9
    exec 9>&-
}

if [[ "$mode" != check ]]; then
    [[ "$EUID" -eq 0 ]] || die 'Запустите установщик через sudo.'
    [[ "$(uname -s)" == Linux ]] || die 'Для установки требуется Linux.'
    if is_wsl; then
        die 'Для установки VPN используйте обычную Ubuntu VPS. В WSL доступен --check.'
    fi
    exec 9>/run/awgm-bootstrap.lock
    flock -n 9 || die 'Другой установщик AWGM уже работает.'
fi

current_version=''
if [[ -e "$INSTALL_DIR" || -L "$INSTALL_DIR" || -e "$MENU_COMMAND" || -L "$MENU_COMMAND" ]]; then
    installed || die 'Обнаружена частичная или неизвестная установка AWGM. Проверьте /opt/awg-easy-manager и /usr/local/bin/awgm.'
    current_version='версия не записана'
    if [[ -f "$INSTALL_DIR/VERSION" ]] && trusted "$INSTALL_DIR/VERSION"; then
        if IFS= read -r saved_version <"$INSTALL_DIR/VERSION" &&
           [[ "$saved_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.-]+)?$ ]]; then
            current_version="$saved_version"
        fi
    fi
    printf '[OK] AWGM уже установлен (%s).\n' "$current_version"
    if [[ "$mode" == install ]]; then
        unlock
        panel_script="$INSTALL_DIR/modules/panel_access.py"
        if [[ -x /usr/bin/python3 && -f "$panel_script" ]] &&
           trusted "$INSTALL_DIR/modules" && trusted "$panel_script"; then
            /usr/bin/python3 -I -B "$panel_script" || true
        fi
        exec "$MENU_COMMAND"
    fi
    if [[ "$mode" == setup && "$current_version" != "$RELEASE_VERSION" ]]; then
        die 'Для повторного запуска мастера используйте установщик установленной версии AWGM.'
    fi
elif [[ "$mode" == setup ]]; then
    die 'Сначала установите AWGM без параметра --setup.'
fi

[[ "$RELEASE_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.-]+)?$ &&
   "$BUNDLE_SHA256" =~ ^[a-f0-9]{64}$ ]] ||
    die 'Используйте файл install-awgm.sh из конкретного релиза AWGM.'

work=$(mktemp -d /tmp/awgm-bootstrap.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
bundle="$work/awgm-bundle.tar"
if [[ -n "$bundle_path" ]]; then
    [[ -f "$bundle_path" ]] || die 'Локальный комплект AWGM не найден.'
    cp -- "$bundle_path" "$bundle"
else
    [[ "$BUNDLE_URL" == https://github.com/* ]] || die 'Недопустимый адрес комплекта AWGM.'
    command -v curl >/dev/null || die 'Для загрузки комплекта нужен curl.'
    printf '[ИНФО] Загружаю AWGM %s и образ WG-Easy.\n' "$RELEASE_VERSION"
    curl -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 15 \
        --max-time 600 --retry 2 --output "$bundle" "$BUNDLE_URL" ||
        die 'Не удалось скачать комплект. Проверьте доступ к релизу GitHub.'
fi
printf '%s  %s\n' "$BUNDLE_SHA256" "$bundle" | sha256sum --check --status ||
    die 'Контрольная сумма комплекта AWGM не совпадает.'
printf '[OK] SHA-256 комплекта AWGM %s проверена.\n' "$RELEASE_VERSION"

plain_tar() {
    local listing line
    listing=$(LC_ALL=C tar -tvf "$1") || die 'Не удалось прочитать архив AWGM.'
    while IFS= read -r line; do
        [[ "$line" == -* || "$line" == d* ]] ||
            die 'Архив AWGM содержит ссылку или специальный файл.'
    done <<< "$listing"
}

plain_tar "$bundle"
entries=$(LC_ALL=C tar -tf "$bundle") || die 'Не удалось прочитать комплект AWGM.'
[[ "$entries" == $'awgm-source.tar.gz\nwg-easy-image.tar.gz' ]] ||
    die 'Неожиданный состав комплекта AWGM.'
tar --no-same-owner --no-same-permissions -xf "$bundle" -C "$work"

source_archive="$work/awgm-source.tar.gz"
plain_tar "$source_archive"
entries=$(LC_ALL=C tar -tf "$source_archive") || die 'Не удалось прочитать исходники AWGM.'
while IFS= read -r entry; do
    [[ "$entry" == awgm-source/* && "$entry" =~ ^[A-Za-z0-9._/-]+$ ]] ||
        die 'Недопустимый путь в архиве исходников AWGM.'
    case "/${entry%/}/" in
        */../*|*/./*|*//*) die 'Небезопасный путь в архиве исходников AWGM.' ;;
    esac
done <<< "$entries"
tar --no-same-owner --no-same-permissions -xf "$source_archive" -C "$work"
source_dir="$work/awgm-source"
[[ -f "$source_dir/install.sh" ]] || die 'В комплекте отсутствует install.sh.'
(
    cd "$source_dir"
    bash install.sh --check
)
if [[ "$mode" == check ]]; then
    printf '[OK] Комплект и параметры Ubuntu проверены.\n'
    if is_wsl; then
        printf '[ДАЛЬШЕ] Для установки и настройки VPN запустите установщик на Ubuntu VPS.\n'
    elif [[ -n "$current_version" ]]; then
        printf '[ДАЛЬШЕ] Откройте главное меню AWGM.\n  sudo awgm\n'
        printf 'Если VPN уже запущен, подключитесь к панели через SSH-туннель.\n'
        if [[ -x /usr/bin/python3 ]]; then
            /usr/bin/python3 -I -B "$source_dir/modules/panel_access.py"
        fi
    else
        printf '[ДАЛЬШЕ] Запустите установку.\n  sudo bash -- %q' "${BASH_SOURCE[0]}"
        if [[ -n "$bundle_path" ]]; then
            printf ' --bundle %q' "$bundle_path"
        fi
        printf '\nВ мастере выберите новый VPN или восстановление из резервной копии.\nПосле запуска VPN установщик покажет команду для доступа к панели WG-Easy.\n'
    fi
    exit 0
fi

if [[ "$mode" == install ]]; then
    install_status=0
    (
        cd "$source_dir" || exit 1
        AWGM_RELEASE_VERSION="$RELEASE_VERSION" bash install.sh --install
    ) || install_status=$?
    # install.sh returns 125 only when cancelled before installing anything.
    if [[ "$install_status" == 125 ]]; then
        exit 0
    elif [[ "$install_status" != 0 ]]; then
        exit "$install_status"
    fi
    installed || die 'Установка AWGM не завершилась. Проверьте вывод установщика.'
fi

if ! /usr/bin/python3 -I -B -c '
import sys
sys.path.insert(0, sys.argv[1])
from modules.first_run import first_run
raise SystemExit(0 if first_run(sys.argv[2]) else 1)
' "$INSTALL_DIR" "$work/wg-easy-image.tar.gz"; then
    printf '[ИНФО] AWGM доступен. Для повторного запуска мастера укажите --setup.\n'
fi
unlock
"$MENU_COMMAND"
