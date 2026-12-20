#!/usr/bin/env python3

from modules.awg_obfuscation import manage_obfuscation
from modules.preflight import check_system
from modules.docker import install_docker
from modules.amnezia import install_amnezia
from modules.wg_easy import prepare_wg_easy, check_wg_easy_status
from modules.backup import backup
from modules.age_keys import ensure_age_recipients
from modules.recovery import recovery_preflight, verify_backup_interactive
from modules.restore import restore_from_encrypted_archive
from modules.restore_compat_prompt import choose_restore_domain
from modules.ui import show_menu
from modules.startup import check_ready_to_start, MissingWGImageError
from modules.image_pull import download_missing_image
from modules.identity import verify_server_identity
from modules.launch import launch_restored_vpn
from modules.dkms_recovery import recovery_menu
from modules.endpoint_menu import inspect_endpoint_interactive
from modules.confirmation import confirm_action
from modules.recovery_wizard import recover_files_interactive
from modules.new_vpn_patched import create_new_patched_vpn as create_new_vpn
from modules.new_vpn_patched import prepare_new_patched_vpn
from modules.live_port_sync import synchronize_live_ports
from modules.panel_access import show_panel_access
from modules.panel_external_proxy import show_existing_panel_proxy
from modules.panel_https import disable_panel_https, enable_panel_https
from modules.cloud_actions import (
    check_yandex, list_yandex, upload_yandex, create_and_upload_yandex,
)
from modules.yandex_setup import setup_yandex


def pause():
    input("\nНажмите Enter, чтобы продолжить...")


def main(select_choice=None):
    while True:
        if select_choice is None:
            show_menu()
            choice = input("Выберите пункт: ").strip()
        else:
            choice = select_choice()
        if not choice:
            continue

        try:
            if choice == "1":
                install_docker()

            elif choice == "2":
                install_amnezia()

            elif choice == "3":
                prepare_new_patched_vpn()

            elif choice == "4":
                check_wg_easy_status()

            elif choice == "5":
                check_system()

            elif choice == "6":
                approved = confirm_action(
                    "СОЗДАНИЕ РЕЗЕРВНОЙ КОПИИ",
                    (
                        "Создать согласованный снимок SQLite",
                        "Добавить конфигурацию AmneziaWG и Docker Compose",
                        "При первом запуске настроить ключи age без перезаписи существующих",
                        "Зашифровать архив публичным ключом age",
                        "Сохранить новый архив в /root/awg-backups",
                    ),
                )

                if approved:
                    ensure_age_recipients()
                    backup()
                else:
                    print("[ИНФО] Действие отменено.")

            elif choice == "7":
                if not recovery_preflight():
                    print("[ОТКАЗ] На этом сервере восстановление заблокировано.")

            elif choice == "8":
                verify_backup_interactive()

            elif choice == "9":
                recover_files_interactive()

            elif choice == "10":
                print("\n[ПРОВЕРКА] Готовность VPN к запуску")
                try:
                    check_ready_to_start()
                except MissingWGImageError as error:
                    print("[ИНФО]", error)
                    answer = input(
                        "Скачать образ WG-Easy? Введите PULL IMAGE: "
                    ).strip()
                    if answer == "PULL IMAGE":
                        download_missing_image()
                    else:
                        print("[ИНФО] Загрузка отменена.")

            elif choice == "11":
                print("\n[ПРОВЕРКА] Идентичность VPN-сервера")
                print("[ИНФО] Укажите PublicKey из старого клиентского профиля.")
                public_key = input("Исходный PublicKey: ").strip()

                if not public_key:
                    print("[ИНФО] Проверка отменена.")
                else:
                    verify_server_identity(
                        "/opt/wg-easy/data/wg0.conf",
                        public_key,
                    )

            elif choice == "12":
                print("\n[ЗАПУСК] Восстановленный WG-Easy")
                print("[ВНИМАНИЕ] Используйте PublicKey старого сервера.")
                print("[ИНФО] Перед запуском повторно проверяются ключ, Endpoint и UDP-порты.")

                public_key = input("Исходный PublicKey: ").strip()

                if not public_key:
                    print("[ИНФО] Запуск отменён.")
                else:
                    answer = input(
                        "Для запуска введите START VPN: "
                    ).strip()

                    if answer == "START VPN":
                        launch_restored_vpn(public_key, answer)
                    else:
                        print("[ИНФО] Запуск отменён.")

            elif choice == "13":
                recovery_menu()

            elif choice == "14":
                inspect_endpoint_interactive()

            elif choice == "15":
                create_new_vpn()

            elif choice == "16":
                synchronize_live_ports()

            elif choice == "obfuscation":
                manage_obfuscation()

            elif choice == "manager_update":
                from modules.manager_update import update_interactive
                if update_interactive():
                    # Old Python process must exit after swapping source directories.
                    return

            elif choice in ("lan_plan", "lan_probe", "lan_guide"):
                from modules.lan_access import (
                    plan_interactive, probe_interactive, show_routing_guide,
                )
                {
                    "lan_plan": plan_interactive,
                    "lan_probe": probe_interactive,
                    "lan_guide": show_routing_guide,
                }[choice]()

            elif choice == "panel_access":
                show_panel_access()

            elif choice == "panel_https_enable":
                enable_panel_https()

            elif choice == "panel_https_domain":
                enable_panel_https(domain=True)

            elif choice == "panel_external_proxy":
                show_existing_panel_proxy()

            elif choice == "panel_https_disable":
                disable_panel_https()

            elif choice in (
                "remove_vpn_keep", "remove_vpn_data", "remove_manager", "remove_all",
                "remove_full_awg",
            ):
                from modules.uninstall import uninstall

                if uninstall(choice):
                    return

            elif choice == "cloud_check":
                check_yandex()

            elif choice == "cloud_upload":
                upload_yandex()

            elif choice == "cloud_list":
                list_yandex()

            elif choice == "cloud_setup":
                setup_yandex()

            elif choice == "cloud_create_upload":
                create_and_upload_yandex()

            elif choice == "0":
                print("\nДо встречи!")
                break

            else:
                print("[ОШИБКА] Неизвестный пункт меню")

        except Exception as error:
            print("[ОШИБКА]", error)

        if choice != "0":
            pause()


if __name__ == "__main__":
    try:
        from modules.tui_navigation import NavigationSession
        main(select_choice=NavigationSession())
    except (KeyboardInterrupt, EOFError):
        print("\nЗавершение работы...")
