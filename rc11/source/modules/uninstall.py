"""Remove only a recognized AWGM installation and the explicitly selected VPN data."""

import fcntl
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from modules import cloud_schedule, panel_https
from modules.confirmation import confirm_action
from modules.environment import is_wsl
from modules.legacy_compose import verify_restored_legacy_compose
from modules.live_port_sync import _template_port_mapping
from modules.prepared_publish import _restore_lock
from modules.startup import check_local_docker_context, run_checked
from modules.system_awg_uninstall import prepare_system_removal, remove_system_amnezia
from modules.wg_easy import FRESH_TEMPLATE_FILE, IMAGE, TEMPLATE_FILE, load_compose_template
from modules.wg_easy_patch_build import (
    IMAGE as PATCHED_IMAGE, LABEL_PATCHES, LABEL_REVISION, UPSTREAM_COMMIT,
    verify_patch_inventory,
)
from modules.wg_easy_patch_compose import render_patched_compose


MANAGER = Path("/opt/awg-easy-manager")
SHORTCUT = Path("/usr/local/bin/awgm")
VPN = Path("/opt/wg-easy")
BOOTSTRAP_LOCK = Path("/run/awgm-bootstrap.lock")
DOCKER_SOCKET = Path("/var/run/docker.sock")
COMPOSE_LABEL = "com.docker.compose."
ROOT_UID = 0


@dataclass(frozen=True)
class Selection:
    vpn: bool = False
    data: bool = False
    manager: bool = False
    system_awg: bool = False


SELECTIONS = {
    "remove_vpn_keep": Selection(vpn=True),
    "remove_vpn_data": Selection(vpn=True, data=True),
    "remove_manager": Selection(manager=True),
    "remove_all": Selection(vpn=True, data=True, manager=True),
    "remove_full_awg": Selection(vpn=True, data=True, manager=True, system_awg=True),
}


@dataclass(frozen=True)
class Plan:
    directories: tuple
    files: tuple
    vpn_id: str | None
    panel_ids: tuple
    units: tuple
    identities: tuple
    system_plan: object | None = None


def _present(path):
    return path.exists() or path.is_symlink()


def _trusted(path, *, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if path.resolve(strict=True) != path or not kind(info.st_mode) or info.st_uid != ROOT_UID or info.st_mode & 0o022:
        raise RuntimeError(f"Небезопасный путь для удаления: {path}")
    return info


def _shortcut_identity():
    # Some systems allow a trusted group to maintain /usr/local/bin. Only the
    # root-owned AWGM link itself is removed, with its identity checked again.
    parent = SHORTCUT.parent
    if not parent.is_dir() or parent.resolve(strict=True) != parent:
        raise RuntimeError(f"Небезопасный каталог запуска: {parent}")
    info = SHORTCUT.lstat()
    if (not stat.S_ISLNK(info.st_mode) or info.st_uid != ROOT_UID
            or os.readlink(SHORTCUT) != str(MANAGER / "awg-manager")):
        raise RuntimeError(f"Неожиданный файл запуска: {SHORTCUT}")
    return SHORTCUT, info.st_dev, info.st_ino


def _mounted_paths():
    def decode(path):
        return Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), path))

    return tuple(
        decode(line.split()[4])
        for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
    )


def _related(path, other):
    return path == other or path in other.parents or other in path.parents


def _check_targets(paths, mounts, containers, allowed_ids):
    for path in paths:
        if any(mount == path or path in mount.parents for mount in mounts):
            raise RuntimeError(f"Удаление отменено: в {path} есть точка монтирования.")
        for container in containers:
            if container["Id"] in allowed_ids:
                continue
            for mount in container["Mounts"] or ():
                source = Path(mount["Source"])
                if source.is_absolute() and _related(path, source.resolve()):
                    raise RuntimeError(f"Каталог {path} используется другим контейнером.")


def _compose_image(compose, config):
    _trusted(compose)
    if compose.stat().st_size > 1024 * 1024:
        raise RuntimeError("Превышен допустимый размер файла Compose.")
    text = compose.read_text(encoding="utf-8")
    templates = (
        (IMAGE, load_compose_template(TEMPLATE_FILE)),
        (IMAGE, load_compose_template(FRESH_TEMPLATE_FILE)),
        (PATCHED_IMAGE, render_patched_compose(TEMPLATE_FILE)),
        (PATCHED_IMAGE, render_patched_compose(FRESH_TEMPLATE_FILE)),
    )
    try:
        _, _, binding = _template_port_mapping(text)
        for image, template in templates:
            _, _, original = _template_port_mapping(template)
            if text == template.replace(original, binding, 1):
                return image
    except RuntimeError:
        # Older restores may have two reviewed public ports for one interface.
        if _present(config):
            _trusted(config)
            if config.stat().st_size <= 1024 * 1024:
                try:
                    verify_restored_legacy_compose(text, templates[0][1], config.read_text(encoding="utf-8"))
                except RuntimeError:
                    pass
                else:
                    return IMAGE
    raise RuntimeError(f"AWGM не распознал конфигурацию VPN в {compose}.")


def _verify_vpn_data(data):
    if not any(data.iterdir()):
        return
    database = data / "wg-easy.db"
    if not _present(database):
        raise RuntimeError("В каталоге VPN есть файлы, но база WG-Easy отсутствует.")
    _trusted(database)
    expected = {
        "general_table": {"id", "setup_step"},
        "user_configs_table": {"id", "host", "port"},
        "interfaces_table": {"name", "port", "private_key", "public_key"},
        "clients_table": {"id", "interface_id", "public_key", "server_endpoint"},
    }
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
            for table, columns in expected.items():
                actual = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                if not columns.issubset(actual):
                    raise RuntimeError("AWGM не распознал схему базы данных WG-Easy.")
    except sqlite3.Error as error:
        raise RuntimeError("AWGM не смог проверить базу данных WG-Easy.") from error


def _container_inventory():
    if not shutil.which("docker"):
        if DOCKER_SOCKET.exists():
            raise RuntimeError("Для проверки работающего Docker требуется команда docker.")
        return ()
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        raise RuntimeError("Для удаления нужен локальный Docker без DOCKER_HOST/DOCKER_CONTEXT.")
    check_local_docker_context()
    ids = run_checked(["docker", "container", "ls", "--all", "--quiet", "--no-trunc"],
                      "Инвентаризация Docker").splitlines()
    if not ids:
        return ()
    if len(set(ids)) != len(ids) or any(not re.fullmatch(r"[a-f0-9]{64}", item) for item in ids):
        raise RuntimeError("Не удалось подтвердить идентификаторы контейнеров Docker.")
    fields = ('{"Id":{{json .Id}},"Name":{{json .Name}},"Image":{{json .Config.Image}},'
              '"ImageId":{{json .Image}},'
              '"Labels":{{json .Config.Labels}},"Mounts":{{json .Mounts}}}')
    raw = run_checked(
        ["docker", "container", "inspect", "--format", fields, *ids],
        "Проверка контейнеров Docker",
    )
    inventory = tuple(json.loads(line) for line in raw.splitlines())
    if {row["Id"] for row in inventory} != set(ids) or len(inventory) != len(ids):
        raise RuntimeError("Состав контейнеров изменился во время проверки.")
    return inventory


def _verify_image(image_id, image):
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id):
        raise RuntimeError("Некорректный идентификатор образа WG-Easy.")
    pinned = run_checked(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                         "Проверка закреплённого образа WG-Easy")
    if pinned != image_id:
        raise RuntimeError("Контейнер использует другой образ WG-Easy.")
    if image == PATCHED_IMAGE:
        labels = json.loads(run_checked(
            ["docker", "image", "inspect", "--format", "{{json .Config.Labels}}", image_id],
            "Проверка меток образа WG-Easy",
        )) or {}
        if (labels.get(LABEL_REVISION) != UPSTREAM_COMMIT
                or labels.get(LABEL_PATCHES) != verify_patch_inventory()):
            raise RuntimeError("AWGM не распознал метки патченного образа WG-Easy.")


def _container_mounts(container):
    return {
        (mount["Type"], mount["Source"], mount["Destination"], mount["RW"])
        for mount in container["Mounts"] or ()
    }


def _vpn_container(containers, compose, image):
    for container in containers:
        if container["Name"] != "/wg-easy":
            continue
        labels = container["Labels"] or {}
        expected = {
            "project": "wg-easy", "service": "wg-easy",
            "project.working_dir": str(VPN), "project.config_files": str(compose),
        }
        if (image is None or container["Image"] != image
                or any(labels.get(COMPOSE_LABEL + key) != value for key, value in expected.items())
                or _container_mounts(container) != {
                    ("bind", str(VPN / "data"), "/etc/wireguard", True),
                    ("bind", "/lib/modules", "/lib/modules", False),
                }
                or len(container["Mounts"] or ()) != 2):
            raise RuntimeError("Контейнер wg-easy отличается от установки AWGM.")
        _verify_image(container["ImageId"], image)
        return container["Id"]
    return None


def _panel_ids(containers):
    def bind(relative, destination, writable=False):
        return ("bind", str(panel_https.STATE / relative), destination, writable)

    webroot = panel_https.WEBROOT
    certs = panel_https.CERTIFICATES
    bootstrap = {bind("nginx", "/etc/awgm"), bind("webroot", webroot)}
    tls = bootstrap | {
        bind("certs/archive", f"{certs}/archive"), bind("certs/live", f"{certs}/live"),
    }
    certbot = {bind("certs", certs, True), bind("webroot", webroot, True)}
    profiles = {
        panel_https.PROXY: (panel_https.NGINX_IMAGE, (bootstrap, tls)),
        panel_https.CERTBOT: (panel_https.CERTBOT_IMAGE, (certbot,)),
    }
    for container in containers:
        name = container["Name"].lstrip("/")
        if name not in profiles:
            continue
        image, mounts = profiles[name]
        labels = container["Labels"] or {}
        image_names = {image, image.removeprefix("docker.io/"), image.removeprefix("docker.io/library/")}
        if (labels.get(panel_https.LABEL) != name or container["Image"] not in image_names
                or _container_mounts(container) not in mounts
                or (name == panel_https.PROXY and not panel_https._proxy_address(labels))):
            raise RuntimeError(f"Контейнер {name} не соответствует профилю AWGM.")
        yield container["Id"]


def _owned_units():
    groups = []
    for timer, service in (
        (panel_https.TIMER, panel_https.SERVICE),
        (cloud_schedule.TIMER_NAME, cloud_schedule.SERVICE_NAME),
    ):
        timer_path, service_path = (panel_https.UNITS / name for name in (timer, service))
        existing = tuple(path for path in (timer_path, service_path) if _present(path))
        if not existing:
            continue
        for path in existing:
            _trusted(path)
            if path.stat().st_size > 16384:
                raise RuntimeError(f"AWGM не распознал службу: {path}")
        service_text = service_path.read_text(encoding="utf-8") if service_path in existing else None
        timer_text = timer_path.read_text(encoding="utf-8") if timer_path in existing else None
        expected_service, expected_timer = panel_https.RENEW_SERVICE, panel_https.RENEW_TIMER
        if timer == cloud_schedule.TIMER_NAME:
            clock = re.search(r"^OnCalendar=\*-\*-\* (\d{2}:\d{2}):00 UTC$", timer_text or "", re.M)
            expected_service, expected_timer = cloud_schedule.render_units(clock[1] if clock else "00:00")
        if ((service_text is not None and service_text != expected_service)
                or (timer_text is not None and timer_text != expected_timer)):
            raise RuntimeError(f"AWGM не распознал файлы расписания {timer}.")
        for path in existing:
            values = run_checked(
                ["systemctl", "show", "--all", path.name, "-p", "FragmentPath", "-p", "DropInPaths"],
                f"Проверка службы {path.name}",
            ).splitlines()
            properties = dict(line.split("=", 1) for line in values if "=" in line)
            if properties.get("FragmentPath") not in ("", str(path)) or properties.get("DropInPaths") != "":
                raise RuntimeError(f"Неожиданные настройки systemd для {path.name}.")
        groups.append((timer_path, service_path, existing))
    return tuple(groups)


def _capture_plan(selection):
    directories, files = [], []
    containers = _container_inventory()
    vpn_id = None
    if selection.vpn:
        compose, data = VPN / "compose.yaml", VPN / "data"
        image = None
        if _present(VPN):
            _trusted(VPN, directory=True)
            if _present(compose):
                image = _compose_image(compose, data / "wg0.conf")
            elif any(VPN.iterdir()):
                raise RuntimeError(f"Нет доверенного Compose в {VPN}.")
            if _present(data):
                _trusted(data, directory=True)
            if selection.data:
                if _present(data):
                    _verify_vpn_data(data)
                    directories.append(data)
                if image is not None:
                    files.append(compose)
        vpn_id = _vpn_container(containers, compose, image)

    panel_ids = tuple(sorted(_panel_ids(containers)))

    if selection.manager:
        if _present(SHORTCUT):
            _shortcut_identity()
            files.append(SHORTCUT)
        if _present(MANAGER):
            _trusted(MANAGER, directory=True)
            for name in ("manager.py", "awg-manager", "modules/__init__.py"):
                _trusted(MANAGER / name)
            directories.append(MANAGER)
        if _present(panel_https.STATE):
            _trusted(panel_https.STATE, directory=True)
            directories.insert(0, panel_https.STATE)

    units = _owned_units()
    system_plan = (
        prepare_system_removal(containers, frozenset((*panel_ids, vpn_id)))
        if selection.system_awg else None
    )
    if selection.system_awg:
        _check_awg_image_dependencies(containers, frozenset((*panel_ids, vpn_id)))
    targets = (*directories, *files, *(path for _, _, paths in units for path in paths))
    allowed = {*panel_ids, vpn_id}
    mounts = _mounted_paths()
    if selection.data and VPN in mounts:
        raise RuntimeError(f"Удаление отменено: {VPN} является точкой монтирования.")
    _check_targets(targets, mounts, containers, allowed)
    identities = []
    for path in targets:
        info = path.lstat()
        identities.append((path, info.st_dev, info.st_ino))
    return Plan(tuple(directories), tuple(files), vpn_id, panel_ids, units,
                tuple(identities), system_plan)


@contextmanager
def _installer_lock():
    fd = os.open(BOOTSTRAP_LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != ROOT_UID or info.st_mode & 0o022:
            raise RuntimeError("Небезопасный файл блокировки установщика AWGM.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("Сейчас выполняется установка или удаление AWGM.") from error
        yield
    finally:
        os.close(fd)


def _describe(selection, plan):
    steps = []
    if plan.vpn_id:
        steps.append("Остановить и удалить контейнер WG-Easy.")
    if plan.panel_ids:
        steps.append("Остановить внешний HTTPS-прокси AWGM.")
    if plan.units:
        steps.append("Остановить обнаруженные расписания AWGM.")
    if selection.vpn and not selection.data:
        steps.append(f"Сохранить конфигурацию и данные VPN в {VPN}.")
    if selection.manager and not selection.vpn:
        steps.append("Сохранить установленный VPN и его данные.")
    steps.extend(f"Удалить {path}." for path in (*plan.directories, *plan.files))
    if selection.system_awg:
        packages = ", ".join(plan.system_plan.packages) or "уже отсутствуют"
        steps.append("Удалить системные пакеты AmneziaWG: " + packages + ".")
        steps.append("Очистить только проверенный PPA Amnezia и образ WG-Easy AWGM.")
        steps.append("Сохранить Docker и посторонние VPN, без apt autoremove.")
    steps.append("Сохранить архивы /root/awg-backups и ключи /root/awg-keys.")
    return steps


def _apply(selection, plan):
    for timer, service, paths in plan.units:
        if timer in paths:
            run_checked(["systemctl", "disable", "--now", timer.name], f"Остановка {timer.name}")
        if service in paths:
            run_checked(["systemctl", "stop", service.name], f"Остановка {service.name}")
    containers = plan.panel_ids + ((plan.vpn_id,) if plan.vpn_id else ())
    for container_id in containers:
        run_checked(["docker", "container", "rm", "--force", container_id],
                    "Удаление контейнера AWGM")
    if selection.system_awg:
        remove_system_amnezia(plan.system_plan)
        _remove_verified_awg_image()
    if selection.manager and plan.units:
        for _, _, paths in plan.units:
            for path in paths:
                path.unlink()
        run_checked(["systemctl", "daemon-reload"], "Загрузка конфигурации systemd")

    if plan.directories or plan.files:
        _check_targets((*plan.directories, *plan.files), _mounted_paths(), _container_inventory(), set())
    for path in plan.directories:
        if path != MANAGER:
            shutil.rmtree(path)
    for path in plan.files:
        if path != SHORTCUT:
            path.unlink()
    if (selection.data and any(path.parent == VPN for path in (*plan.directories, *plan.files))
            and _present(VPN) and not any(VPN.iterdir())):
        VPN.rmdir()
    if MANAGER in plan.directories:
        shutil.rmtree(MANAGER)
    if SHORTCUT in plan.files:
        if _shortcut_identity() not in plan.identities:
            raise RuntimeError(f"Файл запуска изменился: {SHORTCUT}")
        SHORTCUT.unlink()


def _verified_awg_image_id():
    """Read the identity of AWGM's patched image without changing Docker."""
    if not shutil.which("docker"):
        return None
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", PATCHED_IMAGE],
            capture_output=True, text=True, timeout=20, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("Невозможно проверить Docker-образ AWGM.") from error
    if result.returncode:
        if "no such image" in result.stderr.lower() or "no such object" in result.stderr.lower():
            return None
        raise RuntimeError("Ошибка проверки Docker-образа AWGM.")
    image_id = result.stdout.strip()
    _verify_image(image_id, PATCHED_IMAGE)
    return image_id


def _check_awg_image_dependencies(containers, owned_ids):
    """Fail before VPN shutdown if an unrelated container uses the AWG image."""
    image_id = _verified_awg_image_id()
    if image_id:
        for container in containers:
            if container.get("ImageId") == image_id and container["Id"] not in owned_ids:
                raise RuntimeError("Другой контейнер использует образ WG-Easy AWGM.")


def _remove_verified_awg_image():
    """Remove only the verified AWGM image; never force removal."""
    image_id = _verified_awg_image_id()
    if image_id is None:
        return
    _check_awg_image_dependencies(_container_inventory(), frozenset())
    run_checked(["docker", "image", "rm", PATCHED_IMAGE],
                "Удаление проверенного образа WG-Easy AWGM")


def uninstall(action):
    """Return true after removing the manager so its current menu can exit."""
    selection = SELECTIONS[action]
    if is_wsl() or os.geteuid() != 0:
        raise RuntimeError("Для удаления запустите sudo awgm на VPS.")
    plan = _capture_plan(selection)
    if not (plan.directories or plan.files or plan.vpn_id or plan.panel_ids
            or plan.units or (plan.system_plan and
                (plan.system_plan.packages or plan.system_plan.source or plan.system_plan.key))):
        print("[ИНФО] Выбранные компоненты уже отсутствуют.")
        return False
    steps = _describe(selection, plan)
    if selection.system_awg or (selection.data and (VPN / "data") in plan.directories):
        print("\n  УДАЛЕНИЕ AMNEZIAWG И МЕНЕДЖЕРА" if selection.system_awg
              else "\n  УДАЛЕНИЕ ДАННЫХ VPN")
        for step in steps:
            print(f"  • {step}")
        if selection.system_awg:
            print("  [ВНИМАНИЕ] Все VPN-клиенты потеряют подключение.")
            print("  [ВНИМАНИЕ] Если SSH идёт через этот VPN, связь оборвётся.")
            print("  [ИНФО] Архивы age и ключи восстановления не удаляются.")
        phrase = "УДАЛИТЬ AWG" if selection.system_awg else "УДАЛИТЬ VPN"
        if input(f"  Для подтверждения введите {phrase}: ").strip() != phrase:
            print("[ИНФО] Удаление отменено.")
            return False
    elif not confirm_action("УДАЛЕНИЕ AWGM", steps):
        return False

    panel_lock = panel_https._locked_state if _present(panel_https.STATE) else nullcontext
    with _installer_lock(), _restore_lock(), panel_lock():
        if _capture_plan(selection) != plan:
            raise RuntimeError("Установка изменилась. Откройте меню удаления заново.")
        _apply(selection, plan)
    print("[OK] Выбранные компоненты удалены.")
    if selection.system_awg and Path("/sys/module/amneziawg").exists():
        print("[ВНИМАНИЕ] Модуль AmneziaWG ещё загружен в ядро.")
        print("[ИНФО] Проверьте остальные сервисы; может потребоваться перезагрузка VPS.")
    return selection.manager
