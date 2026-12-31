"""Guarded new patched WG-Easy preparation and creation.

In the integration PR, these functions serve the existing SSH prepare/create
menu actions; the PR is not released on main. They refuse existing client data,
unknown Compose, untrusted images and endpoint changes. Image builds are explicit
and local; Docker pull and replacement of an existing installation are forbidden.
Real VPS/Internet migration tests remain separate release requirements.
"""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from modules.awg_obfuscation import initialize_client_defaults
from modules.confirmation import confirm_action
from modules.new_vpn import (
    _check_listen_port,
    _launch,
    _preflight,
    VPN_PORT,
    PANEL_PORT,
)
from modules.panel_access import show_panel_access
from modules.port_preflight import ensure_tcp_panel_port_free, ensure_udp_ports_free
from modules.prepared_publish import _renameat2, _restore_lock, RENAME_NOREPLACE
from modules.wg_easy import COMPOSE_FILE, INSTALL_DIR, FRESH_TEMPLATE_FILE
from modules.wg_easy_patch_compose import verify_patched_compose
from modules.wg_easy_patch_plan import (
    plan_patched_new_vpn,
    verify_ready_patched_image,
)

# Both menu handlers retain exact trusted patched Compose and fail-closed checks.


def _check_compose_file(path):
    """Only checks syntax; no container creation and no external Compose env."""
    environment = os.environ.copy()
    for key in (
        "DOCKER_HOST", "DOCKER_CONTEXT", "COMPOSE_FILE",
        "COMPOSE_PROJECT_NAME", "COMPOSE_PROFILES", "COMPOSE_ENV_FILES",
    ):
        environment.pop(key, None)
    result = subprocess.run(
        ["docker", "compose", "-f", str(path), "config", "-q"],
        env=environment, capture_output=True, text=True, check=False, timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError("Patched WG-Easy Compose syntax check failed")


def _publish_clean_patched_compose(expected_text):
    """Stage a fresh empty config and publish with RENAME_NOREPLACE.

    Caller MUST hold _restore_lock and MUST have rechecked CLEAN. This never
    exchanges an existing folder; no prepared/working installation is edited.
    """
    verify_patched_compose(expected_text, FRESH_TEMPLATE_FILE)
    parent = INSTALL_DIR.parent
    if not parent.is_dir() or parent.is_symlink() or INSTALL_DIR.is_symlink():
        raise RuntimeError("Unsafe WG-Easy installation parent")
    # Fail closed if a directory has appeared before staging.
    if INSTALL_DIR.exists():
        raise RuntimeError("WG-Easy target already exists; refusing overwrite")

    stage = Path(tempfile.mkdtemp(prefix=".awg-patched-new-", dir=str(parent)))
    try:
        os.chmod(stage, 0o700)
        (stage / "data").mkdir(mode=0o700)
        output_path = stage / "compose.yaml"
        descriptor = os.open(
            output_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(expected_text)
            stream.flush()
            os.fsync(stream.fileno())
        _check_compose_file(output_path)

        # Repeat the complete Docker/permissions/data inventory scan after
        # staging and immediately before no-replace publication.
        final = plan_patched_new_vpn()
        if final["state"] != "CLEAN" or final["compose"] != expected_text:
            raise RuntimeError("WG-Easy target changed before publish")
        _renameat2(stage, INSTALL_DIR, RENAME_NOREPLACE)
    finally:
        # After successful rename, stage no longer exists. On any failure only
        # clean the temporary private staging directory, never the VPN target.
        if stage.is_dir() and not stage.is_symlink():
            shutil.rmtree(stage)


def create_new_patched_vpn_lab(*, confirmed=False):
    """One explicit confirmation, fail-closed, no implicit image downloads.

    This is the guarded launch phase of the integration menu action. It requires
    an already verified local patched image and a fresh empty installation.
    """
    print("\n========== NEW PATCHED VPN — LAB ONLY ==========")
    try:
        if not _preflight():
            return False
        before = plan_patched_new_vpn()
        verify_ready_patched_image()
        if not confirmed and not confirm_action(
            "НОВЫЙ VPN: ИСПРАВЛЕННАЯ WG-EASY (ЛАБОРАТОРИЯ)",
            (
                "Только новая пустая установка; действующие VPN не изменяются",
                "Проверить ранее собранный локальный образ с тремя патчами",
                f"Использовать {VPN_PORT}/UDP и панель 127.0.0.1:{PANEL_PORT}",
                "Не скачивать обычный образ WG-Easy и не менять Endpoint",
                "Запустить новый контейнер с профилем AWG 3.1 и шаблоном I1",
                "Для применения профиля новый контейнер будет перезапущен",
            ),
        ):
            print("[INFO] Operation cancelled")
            return False

        with _restore_lock():
            current = plan_patched_new_vpn()
            if current != before:
                raise RuntimeError("Installation state/patch plan changed")

            verify_ready_patched_image()
            ensure_udp_ports_free([VPN_PORT])
            ensure_tcp_panel_port_free(PANEL_PORT)
            if current["state"] == "CLEAN":
                _publish_clean_patched_compose(current["compose"])

            # Both CLEAN->PREPARED and pre-existing PREPARED require full
            # comparison again before start, including Docker inventory.
            prepared = plan_patched_new_vpn()
            if prepared["state"] != "PREPARED":
                raise RuntimeError("Patched WG-Easy is not safely PREPARED")
            if any(prepared[key] != current[key] for key in (
                "compose", "image", "patch_manifest_sha256", "udp_port",
                "panel_bind",
            )):
                raise RuntimeError("Patched WG-Easy plan changed before launch")
            _check_compose_file(COMPOSE_FILE)
            verify_ready_patched_image()
            ensure_udp_ports_free([VPN_PORT])
            ensure_tcp_panel_port_free(PANEL_PORT)
            _launch()
            initialize_client_defaults()

        print("[OK] New lab patched WG-Easy container confirmed healthy")
        _check_listen_port()
        show_panel_access()
        print("[INFO] No external client connectivity was verified by this flow")
        return True
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print("[ERROR]", error)
        print("[INFO] Installation may be partially prepared: inspect before retrying")
        return False

def prepare_new_patched_vpn():
    """Prepare a NEW patched VPN without starting a container.

    This uses exactly the same fresh patched Compose profile as the Create
    wizard. Stock/legacy PREPARED configurations and existing client data
    remain protected; they are never converted or overwritten.
    """
    from modules.wg_easy_patch_build import (
        build_patched_image, inspect_image, verify_patch_inventory, IMAGE,
    )
    print("\n========== ПОДГОТОВКА ИСПРАВЛЕННОЙ WG-EASY ==========")
    try:
        if not _preflight():
            return False
        before = plan_patched_new_vpn()
        digest = verify_patch_inventory()
        available = inspect_image(digest)
        if available not in (None, IMAGE):
            raise RuntimeError("Unexpected patched image")
        if before["state"] == "PREPARED" and available is None:
            raise RuntimeError(
                "Prepared patched Compose exists, but its image is absent; "
                "inspect the installation before rebuilding"
            )

        if not confirm_action(
            "ПОДГОТОВКА WG-EASY БЕЗ ЗАПУСКА",
            (
                "Только новая пустая или точно подготовленная исправленная WG-Easy",
                "При отсутствии образа собрать WG-Easy 15.5.0 с тремя проверенными патчами",
                "Сборка требует Git, 12 ГиБ диска и 3 ГиБ RAM + swap",
                f"Проверить порт {VPN_PORT}/UDP и панель 127.0.0.1:{PANEL_PORT}",
                "Создать проверенную конфигурацию; контейнер VPN НЕ запускать",
            ),
        ):
            print("[ИНФО] Подготовка отменена.")
            return False

        with _restore_lock():
            current = plan_patched_new_vpn()
            if current != before:
                raise RuntimeError("Installation changed before preparation")
            ensure_udp_ports_free([VPN_PORT])
            ensure_tcp_panel_port_free(PANEL_PORT)

            if available is None:
                if current["state"] != "CLEAN":
                    raise RuntimeError("Missing image for prepared installation")
                build_patched_image(confirmed=True)
            verify_ready_patched_image()

            if current["state"] == "CLEAN":
                _publish_clean_patched_compose(current["compose"])

            prepared = plan_patched_new_vpn()
            if prepared["state"] != "PREPARED":
                raise RuntimeError("Prepared configuration did not pass verification")
            if any(prepared[key] != current[key] for key in (
                "compose", "image", "patch_manifest_sha256", "udp_port",
                "panel_bind",
            )):
                raise RuntimeError("Patched preparation changed unexpectedly")
            _check_compose_file(COMPOSE_FILE)
            verify_ready_patched_image()

        print("[OK] Исправленная WG-Easy подготовлена; VPN не запускался.")
        print("[ИНФО] Теперь выберите «Создать новый VPN с нуля» для запуска.")
        return True
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print("[ОШИБКА]", error)
        print("[ИНФО] При частичной подготовке проверьте состояние перед повтором.")
        return False


def create_new_patched_vpn():
    """Menu adapter: one confirmation, guarded build, then existing lifecycle."""
    from modules.wg_easy_patch_build import (
        build_patched_image, inspect_image, verify_patch_inventory, IMAGE,
    )
    try:
        if not _preflight():
            return False
        before = plan_patched_new_vpn()
        digest = verify_patch_inventory()
        available = inspect_image(digest)
        if available not in (None, IMAGE):
            raise RuntimeError("Unexpected patched image")
        if not confirm_action(
            "СОЗДАНИЕ НОВОГО VPN",
            (
                "Проверить пустую установку и свободные порты",
                "Собрать WG-Easy 15.5.0 с проверенными патчами, если образ отсутствует",
                "Сборка требует Git, 12 ГиБ свободного диска и 3 ГиБ RAM + swap",
                f"Использовать {VPN_PORT}/UDP и панель 127.0.0.1:{PANEL_PORT}",
                "Запустить новый VPN с профилем AWG 3.1 и шаблоном I1",
                "Для применения профиля новый контейнер будет перезапущен",
            ),
        ):
            return False
        with _restore_lock():
            if plan_patched_new_vpn() != before:
                raise RuntimeError("Installation changed before build")
            ensure_udp_ports_free([VPN_PORT])
            ensure_tcp_panel_port_free(PANEL_PORT)
            if available is None:
                # Build preflight accepts only stock CLEAN/PREPARED. A patched
                # PREPARED installation with a lost image needs separate recovery.
                if before["state"] != "CLEAN":
                    raise RuntimeError("Prepared image missing; inspect installation before recovery")
                build_patched_image(confirmed=True)
            verify_ready_patched_image()
        # Lifecycle reacquires the same restore lock and repeats all state,
        # image, port and exact Compose checks before publication and launch.
        return create_new_patched_vpn_lab(confirmed=True)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print("[ОШИБКА]", error)
        return False
