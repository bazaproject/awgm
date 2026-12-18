"""Conservative, explicit removal of host AmneziaWG packages.

Never removes Docker, kernel headers, generic DKMS, or other VPN installations.
Only invoked by the full-uninstall action after a typed destructive confirmation.
"""

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from modules.amnezia_ppa import KEY_FILE, SOURCE_FILE, expected_source, verify_signing_key
from modules.apt_wait import run_package_command
from modules.ubuntu_support import ubuntu_codename


PACKAGES = ("amneziawg", "amneziawg-dkms", "amneziawg-tools")
HOST_CONFIG = Path("/etc/amneziawg")
SYSTEMD = Path("/etc/systemd/system")
APT_SOURCES = Path("/etc/apt/sources.list.d")


@dataclass(frozen=True)
class SystemRemovalPlan:
    packages: tuple[str, ...]
    source: bool
    key: bool


def _read(command, *, timeout=20):
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("Невозможно проверить системный AmneziaWG.") from error
    return result


def _installed_packages():
    if not shutil.which("dpkg-query"):
        raise RuntimeError("DPKG недоступен: удаление системного AmneziaWG запрещено.")
    installed = []
    for package in PACKAGES:
        result = _read(["dpkg-query", "-W", "-f=${db:Status-Abbrev}", package])
        if result.returncode != 0:
            # Package completely absent, not a reason to block other cleanup.
            if not result.stdout.strip():
                continue
            raise RuntimeError("Не удалось проверить пакет " + package)
        status = result.stdout.strip()
        if status.startswith(("ii", "rc")):
            installed.append(package)
        elif status not in ("un", "pn"):
            raise RuntimeError("Неопределённое состояние пакета " + package + ": " + status)
    return tuple(installed)


def _assert_no_other_awg(containers, owned_ids):
    if shutil.which("awg"):
        result = _read(["awg", "show", "interfaces"])
        if result.returncode != 0:
            raise RuntimeError("Не удалось проверить активные интерфейсы AmneziaWG.")
        if result.stdout.strip():
            raise RuntimeError(
                "На хосте есть отдельные AWG-интерфейсы: удаление пакетов запрещено."
            )
    if HOST_CONFIG.is_symlink():
        raise RuntimeError("Неизвестная ссылка в /etc/amneziawg.")
    if HOST_CONFIG.exists():
        if not HOST_CONFIG.is_dir() or any(HOST_CONFIG.iterdir()):
            raise RuntimeError("Найдены отдельные настройки в /etc/amneziawg.")
    if any(SYSTEMD.glob("awg-quick@*.service")) or any(SYSTEMD.glob("awg-quick@*.service.d")):
        raise RuntimeError("Найдены пользовательские службы awg-quick: удаление заблокировано.")
    for container in containers:
        if container["Id"] in owned_ids:
            continue
        if any(mount.get("Destination") == "/lib/modules"
               for mount in (container.get("Mounts") or ())):
            raise RuntimeError(
                "Другой Docker-контейнер использует модули ядра: удаление AWG запрещено."
            )


def _verified_ppa():
    source, key = SOURCE_FILE.exists() or SOURCE_FILE.is_symlink(), KEY_FILE.exists() or KEY_FILE.is_symlink()
    for path in (SOURCE_FILE, KEY_FILE):
        if path.is_symlink():
            raise RuntimeError("Небезопасная ссылка в Amnezia PPA: " + str(path))
        if path.exists():
            info = path.stat()
            if not path.is_file() or info.st_uid != 0 or info.st_mode & 0o022:
                raise RuntimeError("Неизвестный владелец или права Amnezia PPA.")
    if source and SOURCE_FILE.read_text(encoding="utf-8") != expected_source(ubuntu_codename()):
        raise RuntimeError("Существующий Amnezia PPA отличается от конфигурации AWGM.")
    if key:
        verify_signing_key(KEY_FILE)
        # Another configured APT source may share the same signing key.
        for other in APT_SOURCES.iterdir():
            if other == SOURCE_FILE or other.suffix not in (".sources", ".list"):
                continue
            if other.is_symlink() or other.stat().st_size > 1024 * 1024:
                raise RuntimeError("Невозможно безопасно проверить другие APT-источники.")
            if str(KEY_FILE) in other.read_text(encoding="utf-8"):
                raise RuntimeError("Ключ Amnezia PPA используется другим APT-источником.")
    if source != key:
        # Never delete a partially configured or externally managed repository.
        raise RuntimeError("Конфигурация Amnezia PPA неполная; требуется ручная проверка.")
    return source, key


def _assert_apt_simulation(packages):
    if not packages:
        return
    result = _read(["apt-get", "--simulate", "purge", "--", *packages], timeout=45)
    if result.returncode != 0:
        raise RuntimeError("APT не смог безопасно смоделировать удаление AmneziaWG.")
    planned = set()
    for line in result.stdout.splitlines():
        match = re.match(r"^(Remv|Purg|Inst)\s+(\S+)", line)
        if not match:
            continue
        if match.group(1) == "Inst" or match.group(2).split(":")[0] not in PACKAGES:
            raise RuntimeError("APT предлагает изменить посторонние пакеты: отменено.")
        planned.add(match.group(2).split(":")[0])
    if not set(packages).issubset(planned):
        raise RuntimeError("APT не подтвердил удаление всех пакетов AmneziaWG.")


def prepare_system_removal(containers, owned_ids):
    """Read-only preflight, repeated under the AWGM installer/restore locks."""
    _assert_no_other_awg(containers, owned_ids)
    packages = _installed_packages()
    source, key = _verified_ppa()
    _assert_apt_simulation(packages)
    return SystemRemovalPlan(packages, source, key)


def remove_system_amnezia(plan):
    """Purges verified AWG-specific packages only; never apt autoremove."""
    if plan.packages:
        run_package_command(
            ["apt-get", "purge", "-y", "--", *plan.packages], timeout=900
        )
        still_present = set(_installed_packages()) & set(plan.packages)
        if still_present:
            raise RuntimeError(
                "APT не подтвердил удаление пакетов AmneziaWG: "
                + ", ".join(sorted(still_present))
            )
    # Remove only the source and key proved to belong to the exact AWGM PPA.
    if plan.source:
        SOURCE_FILE.unlink()
    if plan.key:
        KEY_FILE.unlink()
    if plan.source:
        run_package_command(["apt-get", "update"], timeout=180)
