"""Guide the first use of a verified AWGM release bundle."""

import os
import shutil
import subprocess
from pathlib import Path

from modules.amnezia import install_amnezia
from modules.confirmation import confirm_action
from modules.docker import install_docker
from modules.environment import is_wsl
from modules.install_state import DEFAULT_TARGET, inspect_installation
from modules.new_vpn_patched import create_new_patched_vpn_lab
from modules.recovery_wizard import recover_files_interactive
from modules.startup import check_local_docker_context
from modules.wg_easy_patch_build import inspect_image, verify_patch_inventory
from modules.wg_easy_patch_plan import verify_ready_patched_image


def check_target():
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        raise RuntimeError("Перед настройкой выберите локальный Docker на этой VPS")
    if shutil.which("docker"):
        check_local_docker_context()
        state = inspect_installation(allow_patched=True)
        if not state.can_consider_restore:
            raise RuntimeError(f"Установка защищена ({state.kind}). {state.reason}")
    elif (os.path.lexists(DEFAULT_TARGET) or os.path.lexists("/run/docker.sock")
          or shutil.which("dockerd")):
        raise RuntimeError("Не удалось подтвердить, что установка VPN пуста")


def first_run(image_archive):
    if os.geteuid() != 0 or is_wsl():
        print("[ОШИБКА] Для настройки VPN откройте мастер через sudo на Ubuntu VPS.")
        return False

    print("\n  ПЕРВЫЙ ЗАПУСК AWGM")
    print("  [1] Создать новый VPN")
    print("  [2] Восстановить VPN из копии")
    print("  [0] Открыть главное меню")
    try:
        while True:
            choice = input("  Что сделать дальше? [Enter — главное меню]: ").strip() or "0"
            if choice in ("0", "1", "2"):
                break
            print("  Выберите 1, 2 или 0.")
        if choice == "0":
            return True

        image = Path(image_archive)
        if not image.is_file() or image.is_symlink():
            raise RuntimeError("В комплекте нет проверенного архива образа WG-Easy")
        check_target()
        next_step = (
            "Создать VPN из готового образа с профилем AWG 3.1 и шаблоном I1. Новый контейнер перезапустится"
            if choice == "1" else
            "Открыть мастер восстановления. Он запросит архив, ключ age и SHA-256"
        )
        if not confirm_action("ПОДГОТОВКА VPN", (
            "Проверить и при необходимости установить Docker и AmneziaWG",
            "Проверить и при необходимости загрузить образ WG-Easy из комплекта",
            next_step,
        )):
            return True

        if not install_docker(confirmed=True) or not install_amnezia(confirmed=True):
            return False
        check_target()
        if inspect_image(verify_patch_inventory()) is None:
            subprocess.run(["docker", "load", "--input", str(image)], check=True, timeout=300)
        verify_ready_patched_image()

        if choice == "2":
            if recover_files_interactive() is not True:
                return False
            print("[ДАЛЬШЕ] В главном меню выберите «Восстановить свой VPN» → «Запустить восстановленный VPN».")
            print("После запуска откройте [6] «Веб-панель WG-Easy» в главном меню.")
            return True
        if not create_new_patched_vpn_lab(confirmed=True):
            return False
        print("[ИНФО] Проверьте подключение тестового клиента перед выдачей профилей.")
        return True
    except (EOFError, KeyboardInterrupt):
        print("\n[ИНФО] Мастер закрыт.")
        return True
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print("[ОШИБКА]", error)
        return False
