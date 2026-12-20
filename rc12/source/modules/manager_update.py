"""AWGM manager-only updater. Also ships as standalone update-awgm.py.

No Docker or VPN commands, no writes to /opt/wg-easy, /root/awg-keys or
/root/awg-backups. Updates the manager by atomic directory exchange.
"""

import contextlib
import ctypes
import fcntl
import hashlib
import io
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MANAGER = Path("/opt/awg-easy-manager")
SHORTCUT = Path("/usr/local/bin/awgm")
BOOTSTRAP_LOCK = Path("/run/awgm-bootstrap.lock")
RELEASE_API = "https://api.github.com/repos/bazaproject/awgm/releases?per_page=30"
ASSET_NAME = "awgm-manager.tar.gz"
SOURCE_PREFIX = "awgm-manager/"
MAX_DOWNLOAD = 8 * 1024 * 1024
MAX_UNPACKED = 16 * 1024 * 1024
MAX_MEMBERS = 400
VERSION_PATTERN = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-rc\.(0|[1-9]\d*))?$"
)
SAFE_MEMBER = re.compile(r"^[A-Za-z0-9._/-]+$")
REQUIRED = frozenset({
    "manager.py", "VERSION", "awg-manager", "modules/__init__.py",
    "modules/tui_navigation.py", "modules/manager_update.py",
    "modules/uninstall.py", "templates/compose.yaml",
    "templates/compose-fresh.yaml",
})
ALLOWED_TOP = frozenset({
    "manager.py", "VERSION", "awg-manager", "modules", "templates", "patches",
})


class UpdateError(RuntimeError):
    """Update refused before replacing the installed manager."""


def version_key(value):
    match = VERSION_PATTERN.fullmatch(value)
    if not match:
        raise UpdateError("Неподдерживаемый номер версии AWGM: " + value[:50])
    major, minor, patch, rc = match.groups()
    return int(major), int(minor), int(patch), (1, 0) if rc is None else (0, int(rc))


def _trusted_regular(path, *, max_size=None):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise UpdateError(f"Недоверенный файл: {path}")
    if max_size is not None and info.st_size > max_size:
        raise UpdateError(f"Недопустимый размер файла: {path}")


def installed_version():
    info = MANAGER.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise UpdateError("Небезопасный каталог установленного менеджера.")
    for name in ("manager.py", "awg-manager", "VERSION"):
        _trusted_regular(MANAGER / name, max_size=80 if name == "VERSION" else None)
    if not SHORTCUT.is_symlink() or SHORTCUT.lstat().st_uid != 0:
        raise UpdateError("Команда awgm отсутствует или не принадлежит root.")
    if os.readlink(SHORTCUT) != str(MANAGER / "awg-manager"):
        raise UpdateError("Команда awgm указывает на другую установку.")
    with (MANAGER / "VERSION").open(encoding="ascii") as source:
        version = source.read(80).strip()
    version_key(version)
    return version


def _check_system():
    if os.geteuid() != 0:
        raise UpdateError("Для обновления используйте sudo.")
    if sys.platform != "linux" or platform.machine() != "x86_64":
        raise UpdateError("Поддерживается Ubuntu VPS x86_64.")
    if "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower():
        raise UpdateError("Обновление сервера из WSL запрещено.")
    fields = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
    if (fields.get("ID", "").strip('"') != "ubuntu" or
            fields.get("VERSION_ID", "").strip('"') not in ("24.04", "26.04")):
        raise UpdateError("Поддерживаются только Ubuntu 24.04 и 26.04.")
    if MANAGER.parent != Path("/opt") or MANAGER.parent.is_symlink():
        raise UpdateError("Недоверенное расположение AWGM.")
    return installed_version()


@contextlib.contextmanager
def _installer_lock():
    fd = os.open(
        BOOTSTRAP_LOCK,
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
    )
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise UpdateError("Небезопасный файл блокировки AWGM.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise UpdateError("AWGM сейчас выполняет установку или другое обслуживание.") from exc
        yield
    finally:
        os.close(fd)


def _read_https(url, limit):
    requested = urllib.parse.urlsplit(url)
    allowed_first = {"api.github.com", "github.com"}
    if (requested.scheme != "https" or requested.hostname not in allowed_first or
            requested.username or requested.password):
        raise UpdateError("Недоверенный адрес загрузки обновления.")
    req = urllib.request.Request(
        url, headers={"User-Agent": "AWGM-manager-updater/1", "Accept": "application/vnd.github+json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            final = urllib.parse.urlsplit(response.geturl())
            allowed_final = allowed_first | {
                "release-assets.githubusercontent.com", "objects.githubusercontent.com",
            }
            if final.scheme != "https" or final.hostname not in allowed_final:
                raise UpdateError("GitHub перенаправил на недоверенный адрес.")
            chunks = []
            size = 0
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                size += len(block)
                if size > limit:
                    raise UpdateError("Обновление превышает ограничение размера.")
                chunks.append(block)
            return b"".join(chunks)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError("Не удалось получить обновление по HTTPS.") from exc


def latest_release():
    try:
        releases = json.loads(_read_https(RELEASE_API, 1024 * 1024).decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise UpdateError("Неверный ответ GitHub Releases.") from exc
    if not isinstance(releases, list):
        raise UpdateError("GitHub вернул неверный список версий.")
    latest = None
    for release in releases:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        tag = release.get("tag_name")
        if not isinstance(tag, str) or not tag.startswith("v"):
            continue
        try:
            key = version_key(tag[1:])
        except UpdateError:
            continue
        if latest is None or key > latest[0]:
            latest = (key, release)
    if latest is None:
        raise UpdateError("Подходящие релизы пока не найдены.")
    _, release = latest
    version = release["tag_name"][1:]
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("У релиза нет списка файлов.")
    matches = [a for a in assets if isinstance(a, dict) and a.get("name") == ASSET_NAME]
    if len(matches) != 1:
        raise UpdateError("Последняя версия пока не поддерживает безопасное обновление AWGM.")
    asset = matches[0]
    digest, size, url = asset.get("digest"), asset.get("size"), asset.get("browser_download_url")
    expected = f"https://github.com/bazaproject/awgm/releases/download/v{version}/{ASSET_NAME}"
    if (not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest)
            or type(size) is not int or size < 1024 or size > MAX_DOWNLOAD or url != expected):
        raise UpdateError("Релиз не прошёл проверку имени, размера или SHA-256.")
    notes = release.get("body") if isinstance(release.get("body"), str) else ""
    notes = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", notes)
    return version, expected, digest[7:], size, notes[:1300]


def verify_download(raw, digest, stated_size):
    if len(raw) != stated_size or hashlib.sha256(raw).hexdigest() != digest:
        raise UpdateError("Проверка SHA-256 обновления не пройдена.")


def _unpack(raw, stage, version):
    """Manually unpack only regular files in an exact, small, allowlisted tree."""
    found = set()
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
            members = archive.getmembers()
            if len(members) > MAX_MEMBERS:
                raise UpdateError("Слишком много файлов в обновлении.")
            for member in members:
                name = member.name.rstrip("/")
                if name == SOURCE_PREFIX.rstrip("/") and member.isdir():
                    continue
                if not name.startswith(SOURCE_PREFIX) or not SAFE_MEMBER.fullmatch(name):
                    raise UpdateError("Неизвестный путь внутри архива AWGM.")
                relative = name[len(SOURCE_PREFIX):]
                parts = relative.split("/")
                if any(p in ("", ".", "..") for p in parts) or parts[0] not in ALLOWED_TOP:
                    raise UpdateError("Небезопасный путь архива AWGM.")
                if relative in found:
                    raise UpdateError("Дублирование пути внутри архива.")
                found.add(relative)
                path = stage.joinpath(*parts)
                if member.isdir():
                    path.mkdir(parents=True, exist_ok=True)
                    path.chmod(0o755)
                elif member.isfile():
                    if member.size < 0:
                        raise UpdateError("Неправильный размер файла.")
                    total += member.size
                    if total > MAX_UNPACKED:
                        raise UpdateError("Распакованное обновление слишком большое.")
                    path.parent.mkdir(parents=True, exist_ok=True)
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise UpdateError("Не удалось прочитать файл обновления.")
                    with stream, path.open("xb") as target:
                        remaining = member.size
                        while remaining:
                            block = stream.read(min(1024 * 1024, remaining))
                            if not block:
                                raise UpdateError("Неполный файл обновления.")
                            target.write(block)
                            remaining -= len(block)
                    path.chmod(0o755 if relative == "awg-manager" else 0o644)
                else:
                    raise UpdateError("Архив содержит ссылку или специальный файл.")
    except (tarfile.TarError, EOFError) as exc:
        raise UpdateError("Повреждённый архив обновления.") from exc
    missing = REQUIRED - found
    if missing:
        raise UpdateError("В архиве отсутствуют обязательные файлы: " + ", ".join(sorted(missing)))
    if (stage / "VERSION").read_text(encoding="ascii").strip() != version:
        raise UpdateError("VERSION внутри обновления не совпадает с релизом.")
    for path in stage.rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")
    if (stage / "awg-manager").read_text(encoding="utf-8").count(
        "/opt/awg-easy-manager/manager.py"
    ) != 2:
        raise UpdateError("Неизвестная команда запуска AWGM.")


def _check_staged_menu(path):
    # No Docker, network, backup or VPN code invoked.
    result = subprocess.run(
        ["/usr/bin/python3", "-I", "-B", "-c",
         "import sys; sys.path.insert(0,sys.argv[1]); "
         "from modules.tui_navigation import MENUS; "
         "assert MENUS['settings'][1][-1][2] == '@manager_update'",
         str(path)],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if result.returncode:
        raise UpdateError("Новый менеджер не прошёл проверку запуска меню.")


def _exchange(left, right):
    """Single atomic swap on the same filesystem (Linux renameat2)."""
    library = ctypes.CDLL(None, use_errno=True)
    rename = getattr(library, "renameat2", None)
    if rename is None:
        raise UpdateError("Файловая система не поддерживает безопасную замену.")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(left), -100, os.fsencode(right), 2) != 0:
        number = ctypes.get_errno()
        raise UpdateError(f"Атомарная замена менеджера не выполнена: {os.strerror(number)}")


def _perform_update(current, version, url, digest, size):
    """Execute only after explicit user approval; retain previous manager."""
    with _installer_lock():
        if installed_version() != current:
            raise UpdateError("Версия AWGM изменилась во время проверки.")
        if version_key(version) <= version_key(current):
            raise UpdateError("Обновление более старой версией запрещено.")
        if shutil.disk_usage(MANAGER.parent).free < MAX_UNPACKED * 3:
            raise UpdateError("Недостаточно места для обновления и отката.")
        raw = _read_https(url, MAX_DOWNLOAD)
        verify_download(raw, digest, size)
        stage = Path(tempfile.mkdtemp(prefix=".awgm-update-", dir=str(MANAGER.parent)))
        os.chmod(stage, 0o700)
        swapped = False
        saved = None
        try:
            _unpack(raw, stage, version)
            _check_staged_menu(stage)
            os.chmod(stage, 0o755)
            # Old manager remains fully available at stage path after exchange.
            _exchange(MANAGER, stage)
            swapped = True
            if installed_version() != version:
                raise UpdateError("Установка новой версии не прошла проверку.")
            _check_staged_menu(MANAGER)
            # Never overwrite previous backup. Private, root-only retained copy.
            os.chmod(stage, 0o700)
            saved = MANAGER.parent / (
                ".awgm-rollback-" + current + "-" + os.urandom(6).hex()
            )
            stage.rename(saved)
            swapped = False
        except BaseException:
            if swapped:
                try:
                    _exchange(MANAGER, stage)
                    swapped = False
                    print("[ОТКАТ] Предыдущий менеджер восстановлен.", flush=True)
                except BaseException:
                    print(
                        "[КРИТИЧНО] Автоматический откат не удался! "
                        f"Предыдущий менеджер находится в {stage}",
                        flush=True,
                    )
                    raise
            raise
        finally:
            # NEVER delete the previous version if a rollback itself failed.
            if not swapped and stage.exists():
                shutil.rmtree(stage)
        return saved


def update_interactive():
    """Return True only after a successful update; caller must exit old menu."""
    try:
        current = _check_system()
        print(f"\n  AWG Manager: установлена версия {current}")
        version, url, digest, size, notes = latest_release()
        print(f"  Доступная версия: {version}")
        if version_key(version) <= version_key(current):
            print("[OK] Обновление не требуется.")
            return False
        if notes:
            print("\n  ИЗМЕНЕНИЯ РЕЛИЗА:\n  " + notes[:900].replace("\n", "\n  "))
        print("\n  Обновится только AWG Manager.")
        print("  WG-Easy, AmneziaWG, клиенты и ключи останутся без изменений.")
        print("  Предыдущая версия менеджера сохранится для отката.")
        if input("  Для подтверждения введите ОБНОВИТЬ AWGM: ").strip() != "ОБНОВИТЬ AWGM":
            print("[ИНФО] Обновление отменено.")
            return False
        saved = _perform_update(current, version, url, digest, size)
        print(f"[OK] AWG Manager обновлён: {current} → {version}")
        print(f"[OK] Предыдущий менеджер сохранён: {saved}")
        print("[ИНФО] WG-Easy и серверные данные не изменялись.")
        print("[ДАЛЬШЕ] Запустите новую версию командой: sudo awgm")
        return True
    except (OSError, UnicodeError, subprocess.SubprocessError, UpdateError) as error:
        print("[ОШИБКА] Обновление AWGM: " + str(error))
        return False


if __name__ == "__main__":
    try:
        raise SystemExit(0 if update_interactive() else 1)
    except (KeyboardInterrupt, EOFError):
        print("\n[ИНФО] Обновление отменено.")
        raise SystemExit(130)
