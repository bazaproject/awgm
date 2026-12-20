"""AWG Manager: isolated SSH navigation preview."""

import os
import re
import shutil
import sys
from pathlib import Path
from textwrap import wrap

TITLE = "AWG MANAGER"
AUTHOR = "by BazaProject"

VERSION_FILE = Path(__file__).resolve().parents[1] / "VERSION"

GLYPHS = {
    "A": (" ███ ", "█   █", "█████", "█   █", "█   █"),
    "W": ("█   █", "█   █", "█ █ █", "██ ██", "█   █"),
    "G": (" ████", "█    ", "█ ███", "█   █", " ████"),
    "M": ("█   █", "██ ██", "█ █ █", "█   █", "█   █"),
    "N": ("█   █", "██  █", "█ █ █", "█  ██", "█   █"),
    "E": ("█████", "█    ", "████ ", "█    ", "█████"),
    "R": ("████ ", "█   █", "████ ", "█ █  ", "█  ██"),
    " ": ("   ", "   ", "   ", "   ", "   "),
}
LOGO = tuple(" ".join(row) for row in zip(*(GLYPHS[letter] for letter in TITLE)))

STATUS_COLORS = {
    "Работает": 32,
    "Модуль доступен": 32,
    "running / healthy": 32,
    "Не установлен": 31,
    "Контейнер не найден": 31,
}
WG_EASY_STATUS = {
    "running / healthy": "Работает",
    "running / starting": "Запускается",
    "running / unhealthy": "Проверка готовности не прошла",
    "running / none": "Запущен, готовность не проверяется",
    "exited / none": "Остановлен",
}

# Display numbers are NOT handler IDs. Each action keeps its original #ID.
# Read-only diagnostic entries never invoke repair / image download.
MENUS = {
    "root": (
        "Главное меню",
        [
            ("1", "Создать новый VPN", ">install"),
            ("2", "Восстановить свой VPN", ">restore"),
            ("3", "Резервные копии", ">backup"),
            ("4", "Состояние и диагностика", ">diagnostics"),
            ("5", "Настройки и обслуживание", ">settings"),
            ("6", "Веб-панель WG-Easy", ">panel"),
        ],
    ),
    "panel": (
        "Веб-панель WG-Easy",
        [
            ("1", "Включить или проверить HTTPS по IP", "@panel_https_enable"),
            ("2", "Отключить HTTPS-прокси AWGM", "@panel_https_disable"),
            ("3", "Подключиться через SSH", "@panel_access"),
            ("4", "Включить или проверить HTTPS по домену", "@panel_https_domain"),
            ("5", "Использовать существующий прокси", "@panel_external_proxy"),
        ],
    ),
    "install": (
        "Создать новый VPN",
        [
            ("1", "Создать новый VPN (Docker и AWG должны быть установлены)", "#15"),
            ("2", "Ручная подготовка компонентов", ">dependencies"),
        ],
    ),
    "dependencies": (
        "Ручная подготовка компонентов",
        [
            ("1", "Установить Docker", "#1"),
            ("2", "Установить AmneziaWG", "#2"),
            ("3", "Подготовить WG-Easy без запуска", "#3"),
        ],
    ),
    "restore": (
        "Восстановить свой VPN",
        [
            ("1", "Проверить сервер перед восстановлением", "#7"),
            ("2", "Восстановить VPN из зашифрованного архива", "#9"),
            ("3", "Проверки восстановленного VPN", ">restore_checks"),
            ("4", "Запустить восстановленный VPN", "#12"),
        ],
    ),
    "restore_checks": (
        "Проверки восстановленного VPN",
        [
            ("1", "Проверить готовность (может предложить загрузку образа)", "#10"),
            ("2", "Сверить публичный ключ со старым сервером", "#11"),
        ],
    ),
    "backup": (
        "Резервные копии",
        [
            ("1", "Создать зашифрованную резервную копию", "#6"),
            ("2", "Проверить зашифрованный архив", "#8"),
            ("3", "Облачные резервные копии", ">cloud"),
        ],
    ),
    "cloud": (
        "Облачные резервные копии",
        [
            ("1", "Яндекс Диск", ">cloud_yandex"),
        ],
    ),
    "cloud_yandex": (
        "Яндекс Диск",
        [
            ("1", "Проверить подключение", "@cloud_check"),
            ("2", "Загрузить зашифрованную копию", "@cloud_upload"),
            ("3", "Просмотреть резервные копии", "@cloud_list"),
            ("4", "Настроить подключение", "@cloud_setup"),
            ("5", "Создать копию и загрузить в облако", "@cloud_create_upload"),
        ],
    ),
    "diagnostics": (
        "Состояние и диагностика",
        [
            ("1", "Показать сведения о сервере", "#5"),
            ("2", "Проверить контейнер WG-Easy", "#4"),
            ("3", "Проверить адрес подключения и порты (без изменений)", "#14"),
            ("4", "Локальные сети и проверка доступа", ">lan"),
        ],
    ),
    "lan": (
        "Локальные сети и доступ",
        [
            ("1", "Подготовить настройки подсетей", "@lan_plan"),
            ("2", "Проверить IP-адрес и TCP-порт", "@lan_probe"),
            ("3", "Как работает маршрутизация", "@lan_guide"),
        ],
    ),
    "settings": (
        "Настройки и обслуживание",
        [
            ("1", "Согласовать UDP-порты (только новая установка без клиентов)", "#16"),
            ("2", "Проверить и восстановить модуль AmneziaWG (DKMS)", "#13"),
            ("3", "Удаление", ">uninstall"),
            ("4", "Обфускация I1–I5 для клиентов WG-Easy", "@obfuscation"),
            ("5", "Обновить менеджер", "@manager_update"),
        ],
    ),
    "uninstall": (
        "Удаление",
        [
            ("1", "Удалить менеджер", "@remove_manager"),
            ("2", "Удалить AmneziaWG и менеджер", "@remove_full_awg"),
        ],
    ),
}


def screen_width():
    return max(16, min(68, shutil.get_terminal_size((80, 24)).columns - 4))


def styled(text, color, enabled):
    return f"\033[{color}m{text}\033[0m" if enabled else text


def print_wrapped(text, width, *, prefix="", hanging=None, color=None):
    hanging = len(prefix) if hanging is None else hanging
    for index, line in enumerate(wrap(text, max(8, width - hanging))):
        lead = prefix if index == 0 else " " * hanging
        print(f"  {lead}{styled(line, color, color is not None)}")


def release_version():
    try:
        with VERSION_FILE.open(encoding="utf-8") as source:
            version = source.read(64).strip()
    except (OSError, UnicodeError):
        return ""
    if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", version):
        return version
    return ""


def print_header(width, *, large, use_color):
    version = release_version()
    logo_width = len(LOGO[0])
    if large and width >= logo_width + 5:
        for line in LOGO:
            print("  " + styled(line, 96, use_color))
        credit = version.ljust(logo_width - len(AUTHOR)) + AUTHOR
        print("  " + styled(credit, 96, use_color))
        return

    brand = TITLE + (f"  {version}" if version else "")
    gap = width - len(brand) - len(AUTHOR)
    if gap >= 2:
        print("  " + styled(brand, "1;96", use_color) + " " * gap + styled(AUTHOR, 90, use_color))
    else:
        print_wrapped(brand, width, color="1;96" if use_color else None)
        print_wrapped(AUTHOR, width, color=90 if use_color else None)


def collect_preview_status():
    """Only read existing diagnostics; never change VPN state."""
    try:
        try:
            from modules.status import collect_status
        except ModuleNotFoundError:
            from status import collect_status

        result = collect_status()
        if not isinstance(result, dict):
            raise ValueError("Invalid status result")
        return result
    except Exception:
        return {
            "environment": "Не удалось проверить",
            "docker": "Не удалось проверить",
            "amnezia": "Не удалось проверить",
            "wg_easy": "Не удалось проверить",
        }


def installation_notice(status, *, details=False):
    """Explain read-only installation classification; never authorize actions."""
    if status.get("environment") == "WSL2":
        return "  Установка VPN: на VPS не проверялась (запуск в WSL)."
    if status.get("environment") != "Linux":
        return "  Установка VPN: состояние не определено."

    try:
        from modules.install_state import inspect_installation
        from modules.wg_easy import FRESH_TEMPLATE_FILE

        # The read-only banner understands exactly the same pinned patched
        # fresh Compose as the creation wizard. Do not relax the default
        # restore/overwrite protection or accept arbitrary Compose changes.
        state = inspect_installation(allow_patched=True)
        if (state.kind == "PROTECTED"
                and state.reason == "Compose differs from trusted patched template"):
            candidate = inspect_installation(
                template=FRESH_TEMPLATE_FILE, allow_patched=True,
            )
            if candidate.kind == "PREPARED":
                state = candidate
    except Exception:
        return "  [ВНИМАНИЕ] Не удалось проверить установку VPN."

    if state.kind == "CLEAN":
        return "  Установка VPN: не обнаружена."
    if state.kind == "PREPARED":
        return "  Конфигурация VPN подготовлена · данных нет."
    if state.kind == "PROTECTED":
        if state.reason == "Data directory is not empty":
            return "  [ЗАЩИТА] Данные VPN найдены · перезапись заблокирована."
        if state.reason.startswith("Related Docker container:"):
            return "  [ЗАЩИТА] Контейнер VPN найден · перезапись заблокирована."
        if (state.reason.startswith("Docker inspection unavailable:")
                and status.get("docker") == "Не установлен"):
            return "  [ВНИМАНИЕ] Проверка VPN недоступна · Docker не установлен."
        if details:
            return (
                "  [ЗАЩИТА] Безопасность установки не подтверждена: "
                + state.reason
            )
        return "  [ЗАЩИТА] Установка заблокирована · причина в диагностике."
    return "  [ВНИМАНИЕ] Неизвестное состояние установки VPN."


def show_screen(menu_id, path, *, preview=True):
    terminal = sys.stdout.isatty() and os.getenv("TERM") != "dumb"
    if terminal:
        print("\033[2J\033[H", end="")

    heading, items = MENUS[menu_id]
    use_color = terminal and not os.getenv("NO_COLOR")
    width = screen_width()
    is_root = menu_id == "root"
    is_diagnostics = menu_id == "diagnostics"
    accent = "33" if menu_id == "uninstall" else "96"
    rule = styled("─" * width, 90, use_color)

    print_header(width, large=is_root, use_color=use_color)
    print("  " + styled("━" * width, 96, use_color))
    print()
    if not is_root:
        ancestors = " / ".join(MENUS[part][0] for part in path[:-1])
        print_wrapped(ancestors, width, color=90 if use_color else None)
    print_wrapped(heading, width, color=f"1;{accent}" if use_color else None)
    if preview:
        note = (
            "предпросмотр (действия отключены)" if is_root
            else "Режим: предпросмотр, действия отключены"
        )
        print_wrapped(note, width, color=90 if use_color else None)

    status = collect_preview_status()
    is_wsl = status.get("environment") == "WSL2"

    if is_diagnostics:
        print("\n  СОСТОЯНИЕ СИСТЕМЫ")
        print_wrapped(status.get("environment", "Неизвестно"), width, prefix="Среда:       ")
    elif is_root:
        print()

    if is_root or is_diagnostics:
        for label, component in (
            ("Docker:", "docker"),
            ("AmneziaWG:", "amnezia"),
            ("WG-Easy:", "wg_easy"),
        ):
            value = status.get(component, "Неизвестно")
            print_wrapped(
                WG_EASY_STATUS.get(value, value), width, prefix=f"{label:<13}",
                color=STATUS_COLORS.get(value, 33) if use_color else None,
            )

    if is_wsl:
        if is_root:
            print_wrapped("WSL2 · состояние локальной среды", width)
        else:
            print_wrapped("Примечание: это статус WSL, а не VPS.", width)
    elif is_diagnostics or menu_id == "backup":
        if menu_id == "backup":
            print()
        print_wrapped(
            status.get("local_backup", "Не удалось проверить"), width, prefix="Локальная копия: ",
        )

    if is_diagnostics:
        print_wrapped("Подключения VPN-клиентов не проверялись.", width)

    if menu_id in ("root", "install", "restore", "diagnostics") and not is_wsl:
        print_wrapped(installation_notice(status, details=is_diagnostics).strip(), width)
    if menu_id == "panel" and not preview:
        from modules.panel_https import panel_https_summary

        print_wrapped(panel_https_summary().strip(), width)

    print("\n  " + rule)
    for number, label, _target in items:
        badge = f"[{number}]"
        print_wrapped(
            label, width, prefix=styled(badge, accent, use_color) + " ",
            hanging=len(badge) + 1,
        )

    print("  " + rule)
    back = "[0] " + ("Выход" if is_root else "Назад")
    if len(back) + len("[?] Помощь") + 4 <= width:
        print(f"  {back}    [?] Помощь")
    else:
        print(f"  {back}\n  [?] Помощь")
    print()


def run_preview():
    path = ["root"]

    while True:
        menu_id = path[-1]
        show_screen(menu_id, path)

        try:
            choice = input("  Выбор: ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\n  Завершено")
            return

        if not choice:
            continue

        if choice == "?":
            show_help(menu_id)
            continue

        if choice.startswith("\x1b") or choice.startswith("^[["):
            print("  [ИНФО] Используйте цифру и Enter; 0 — назад.")
            continue

        if choice == "0":
            if len(path) == 1:
                print("\n  До встречи!")
                return
            path.pop()
            continue

        options = {item[0]: item for item in MENUS[menu_id][1]}
        selected = options.get(choice)

        if selected is None:
            print("  [ОШИБКА] Неизвестный пункт")
            input("  Enter — продолжить...")
            continue

        target = selected[2]

        if target.startswith(">"):
            path.append(target[1:])
        else:
            print("\n  [ПРЕДПРОСМОТР] " + selected[1])
            print("  Ничего не выполнялось.")
            input("\n  Enter — назад...")


def show_help(menu_id):
    """Show read-only help without dispatching a VPN operation."""
    help_text = {
        "root": (
            "Начните с указанного пункта главного меню.",
            "",
            "НОВЫЙ VPN НА ЧИСТОМ СЕРВЕРЕ",
            "Из главного меню откройте [1] → [2].",
            "Внутри выберите [1] Docker, затем [2] AmneziaWG.",
            "Нажмите [0], затем [1], чтобы создать VPN.",
            "После запуска проверьте тестовый профиль.",
            "",
            "ВОССТАНОВЛЕНИЕ ИЗ КОПИИ",
            "Из главного меню откройте [2] «Восстановить свой VPN».",
            "В этом разделе [1] проверяет VPS, а [2] восстанавливает файлы.",
            "В [3] проверьте готовность и ключ. Вернитесь через [0],",
            "затем выберите [4], чтобы запустить VPN.",
            "",
            "РАБОТАЮЩИЙ VPN",
            "[3] Резервные копии — создать копию или проверить архив.",
            "[4] Состояние и диагностика — проверить сервер, контейнер, сети и доступ.",
            "[5] Настройки и обслуживание — UDP, DKMS, удаление, обфускация и обновление AWGM.",
            "[6] Веб-панель WG-Easy — открыть панель через SSH или HTTPS.",
            "",
            "0 — назад или выход. ? — помощь по открытому разделу.",
        ),
        "install": (
            "Для установки нужна чистая VPS с Ubuntu 24.04 или 26.04 x86_64.",
            "1. Откройте [2] и установите Docker, затем AmneziaWG.",
            "2. Вернитесь через [0] и выберите [1], чтобы создать VPN.",
            "3. Откройте панель WG-Easy и проверьте тестовый профиль.",
            "4. Создайте первую копию в разделе «Резервные копии».",
        ),
        "dependencies": (
            "[1] Установите Docker и дождитесь успешной проверки службы.",
            "[2] Установите AmneziaWG. Нужны заголовки текущего ядра.",
            "[3] При необходимости подготовьте WG-Easy без запуска.",
            "[0] Вернитесь к созданию VPN после установки компонентов.",
        ),
        "restore": (
            "Подготовьте архив .tar.age, ключ age и SHA-256 исходного архива.",
            "[1] Проверьте, что целевой сервер готов к восстановлению.",
            "[2] Укажите архив, ключ и контрольную сумму из доверенного места.",
            "[3] Проверьте готовность и публичный ключ прежнего сервера.",
            "[4] Подтвердите запуск и Endpoint из прежнего профиля.",
            "Затем подключите прежний клиент и проверьте трафик.",
        ),
        "restore_checks": (
            "[1] Проверьте Docker, AmneziaWG, Compose и образ WG-Easy.",
            "Предложение загрузить образ требует отдельного подтверждения.",
            "[2] Сверьте PublicKey сервера из секции [Peer] старого профиля.",
        ),
        "backup": (
            "[1] Создайте зашифрованную копию после важных изменений.",
            "[2] Выберите локальную копию по номеру или укажите путь к архиву.",
            "     Enter при запросе ключа выбирает локальный ключ age.",
            "Сохраните копию и её SHA-256 вне VPS, а ключ age — отдельно.",
            "Для получения SHA-256 используйте sha256sum с путём к архиву.",
        ),
        "cloud": (
            "[1] Откройте Яндекс Диск для настройки, загрузки и списка копий.",
            "Загружайте зашифрованные архивы. Ключ age храните отдельно.",
        ),
        "cloud_yandex": (
            "[4] Настройте подключение, затем проверьте его через [1].",
            "[2] Загрузите готовый архив или создайте и загрузите копию через [5].",
            "[3] Просмотрите список файлов после загрузки.",
        ),
        "diagnostics": (
            "[1] Проверьте ОС и сведения о сервере.",
            "[2] Проверьте состояние контейнера WG-Easy.",
            "[3] Сверьте Endpoint из клиентского профиля с адресом и портами.",
            "[4] Подготовьте схему доступа в LAN и проверьте доступность IP/порта.",
            "Для проверки трафика подключитесь отдельным клиентом.",
        ),
        "lan": (
            "[1] Покажет какие сети внести в Allowed IPs и Server Allowed IPs.",
            "[2] Проверит один адрес из контейнера WG-Easy: маршрут, AWG, ICMP, TCP.",
            "[3] Объяснит схему клиент → VPS → роутер → домашняя LAN.",
            "Не меняет peer, firewall, маршруты, Docker и базу WG-Easy.",
            "Проверка из VPS не заменяет проверку с телефона/ПК.",
        ),
        "panel": (
            "[1] Откройте веб-панель по HTTPS на публичном IPv4 VPS.",
            "Сначала запустите VPN. Для сертификата откройте входящие TCP 80 и 443.",
            "При первом запуске AWGM предложит создать логин и пароль WG-Easy.",
            "[2] Отключите HTTPS-прокси AWGM.",
            "[3] Доступ через SSH работает с закрытыми TCP 80 и 443.",
            "[4] Откройте веб-панель по HTTPS на своём домене.",
            "     Направьте A-запись домена на IPv4 VPS. Прокси AWGM использует IPv4.",
            "[5] Посмотрите владельцев TCP 80/443 и получите конфиг для Nginx или Caddy.",
        ),
        "settings": (
            "[1] Согласуйте UDP-порты только для новой установки без клиентов.",
            "[2] Проверьте DKMS, если после обновления ядра пропал AmneziaWG.",
            "[3] Удалить только менеджер либо VPN и все компоненты AWGM.",
            "[4] Проверьте шаблон I1–I5 и заполните пустые поля клиентов.",
            "[5] Обновляет только AWGM, сохраняет работающий VPN и старую версию для отката.",
            "Перед изменением рабочего сервера создайте резервную копию.",
        ),
        "uninstall": (
            "[1] Удаляет AWGM, его HTTPS-прокси и расписания. VPN и клиенты остаются.",
            "[2] Удаляет WG-Easy, клиентов, серверные данные, AmneziaWG и AWGM.",
            "Перед удалением AWG будет показан план и запрошено УДАЛИТЬ AWG.",
            "При наличии стороннего AmneziaWG или непроверенной конфигурации — отказ.",
            "В обоих режимах сохраняются архивы, ключи age, Docker и другие приложения.",
        ),
    }
    heading = MENUS[menu_id][0] if menu_id in MENUS else "Навигация"
    width = screen_width()
    print()
    print_wrapped(f"ПОМОЩЬ · {heading}", width)
    print("  " + "─" * width)
    print()
    for line in help_text.get(menu_id, help_text["root"]):
        if line:
            print_wrapped(line, width)
        else:
            print()
    print()
    input("  Enter — вернуться к меню...")


class NavigationSession:
    """Persistent SSH navigation path; handler dispatch remains in manager.py.

    A session returns one existing action ID at a time. When manager.py calls
    it again after completing the action, the same submenu is displayed.
    No installation, backup, repair or restore is performed here.
    """

    def __init__(self):
        self.path = ["root"]

    def __call__(self):
        while True:
            menu_id = self.path[-1]
            show_screen(menu_id, self.path, preview=False)
            choice = input("  Выбор: ").strip()

            if not choice:
                continue

            if choice == "?":
                show_help(menu_id)
                continue

            # Insert/Delete and other terminal escape sequences are not menu
            # selections. Do not accidentally dispatch any action.
            if choice.startswith("\x1b") or choice.startswith("^[["):
                print("  [ИНФО] Используйте цифру и Enter; 0 — назад.")
                continue

            if choice == "0":
                if len(self.path) == 1:
                    return "0"
                self.path.pop()
                continue

            targets = {
                number: target
                for number, _, target in MENUS[menu_id][1]
            }
            target = targets.get(choice)
            if target is None:
                print("  [ОШИБКА] Неизвестный пункт")
                continue

            if target.startswith(">") and target[1:] in MENUS:
                self.path.append(target[1:])
            elif target.startswith("#") and target[1:] in {
                str(number) for number in range(1, 17)
            }:
                return target[1:]
            elif target in (
                "@cloud_check", "@cloud_upload", "@cloud_list",
                "@cloud_setup", "@cloud_create_upload", "@panel_access",
                "@panel_https_enable", "@panel_https_disable", "@panel_https_domain",
                "@panel_external_proxy", "@obfuscation",
                "@remove_manager", "@remove_full_awg", "@manager_update",
                "@lan_plan", "@lan_probe", "@lan_guide",
            ):
                return target[1:]
            else:
                print("  [ОШИБКА] Некорректный маршрут меню")


def select_action():
    """Compatibility adapter for callers that request one fresh selection."""
    return NavigationSession()()


if __name__ == "__main__":
    run_preview()
