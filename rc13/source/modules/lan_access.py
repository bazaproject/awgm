"""Read-only LAN reachability checks and an offline route-planning guide.

AWGM does not modify peer keys, WG-Easy SQLite, routes, firewall, Docker,
Keenetic, or any device. Commands only inspect the existing WG-Easy container.
"""
from __future__ import annotations

import ipaddress
import os
import shutil
import subprocess
from dataclasses import dataclass

RFC1918 = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)
MAX_LANS = 6
DOCKER_CONTAINER = "wg-easy"
# Bounded TCP connect probe inside the exact WG-Easy network namespace.
# No user input is ever interpolated into this fixed JavaScript program.
TCP_JS = (
    "const net=require('node:net');"
    "const s=net.connect({host:process.argv[1],port:Number(process.argv[2])});"
    "s.setTimeout(3000);"
    "s.on('connect',()=>{s.destroy();process.exit(0)});"
    "s.on('timeout',()=>{s.destroy();process.exit(4)});"
    "s.on('error',e=>{"
    "if(e.code==='ECONNREFUSED')process.exit(3);"
    "if(e.code==='ENETUNREACH'||e.code==='EHOSTUNREACH')process.exit(5);"
    "process.exit(6)"
    "});"
)


@dataclass(frozen=True)
class LanPlan:
    tunnel: ipaddress.IPv4Network
    router_peer: ipaddress.IPv4Address
    remote_peer: ipaddress.IPv4Address
    networks: tuple[ipaddress.IPv4Network, ...]
    router_lan: ipaddress.IPv4Address | None


def _rfc1918(net: ipaddress.IPv4Network) -> bool:
    return any(net.subnet_of(parent) for parent in RFC1918)


def _net(value: str, kind: str) -> ipaddress.IPv4Network:
    try:
        network = ipaddress.ip_network(value.strip(), strict=True)
    except ValueError as exc:
        raise ValueError(f"{kind}: укажите адрес сети с маской (например, 192.168.50.0/24).") from exc
    if not isinstance(network, ipaddress.IPv4Network) or not _rfc1918(network):
        raise ValueError(f"{kind}: поддерживаются только локальные IPv4-сети RFC1918.")
    if kind == "Подсеть VPN" and not (16 <= network.prefixlen <= 30):
        raise ValueError("Для подсети VPN используйте маску /16…/30.")
    return network


def _addr(value: str, label: str) -> ipaddress.IPv4Address:
    try:
        ip = ipaddress.ip_address(value.strip())
    except ValueError as exc:
        raise ValueError(f"{label}: требуется IPv4-адрес, а не имя или диапазон.") from exc
    if not isinstance(ip, ipaddress.IPv4Address):
        raise ValueError(f"{label}: IPv6 пока не поддерживается.")
    return ip


def _usable(ip: ipaddress.IPv4Address, net: ipaddress.IPv4Network) -> bool:
    return ip in net and ip != net.network_address and ip != net.broadcast_address


def build_plan(tunnel: str, router_peer: str, remote_peer: str,
               subnets: str, router_lan: str = "") -> LanPlan:
    """Pure validation and plan computation; no network or filesystem I/O."""
    vpn_net = _net(tunnel, "Подсеть VPN")
    router = _addr(router_peer, "Адрес роутера в VPN")
    remote = _addr(remote_peer, "Адрес второго VPN-клиента")
    if not _usable(router, vpn_net) or not _usable(remote, vpn_net) or router == remote:
        raise ValueError("Оба VPN-адреса должны быть разными хостами внутри подсети VPN.")
    elements = [raw.strip() for raw in subnets.split(",")]
    if not 1 <= len(elements) <= MAX_LANS or any(not raw for raw in elements):
        raise ValueError(f"Укажите от 1 до {MAX_LANS} локальных подсетей через запятую.")
    lans = tuple(_net(part, "LAN") for part in elements)
    if len(set(lans)) != len(lans):
        raise ValueError("Одна локальная подсеть указана несколько раз.")
    for i, lan in enumerate(lans):
        if lan.overlaps(vpn_net) or any(lan.overlaps(other) for other in lans[i+1:]):
            raise ValueError("Подсети пересекаются: такая маршрутизация неоднозначна.")
    router_lan_ip = _addr(router_lan, "LAN-адрес роутера") if router_lan.strip() else None
    if router_lan_ip and not any(_usable(router_lan_ip, lan) for lan in lans):
        raise ValueError("LAN-адрес роутера должен принадлежать одной из указанных сетей.")
    return LanPlan(vpn_net, router, remote, lans, router_lan_ip)


def render_plan(plan: LanPlan) -> str:
    """Exact WG-Easy v15 field names; no live configuration writes."""
    networks = ", ".join(str(net) for net in plan.networks)
    peer_route = f"{plan.router_peer}/32"
    return "\n".join((
        "  ПЛАН ДОСТУПА К СЕТЯМ ЗА РОУТЕРОМ",
        "  ───────────────────────────────────────────",
        f"  Сеть AWG:                 {plan.tunnel}",
        f"  Роутер (VPN-адрес):       {plan.router_peer}",
        f"  Удалённое устройство:     {plan.remote_peer}",
        f"  Сети за роутером:         {networks}",
        f"  LAN-адрес роутера:        {plan.router_lan or 'уточнить на роутере'}",
        "",
        "  1. WG-Easy → клиент-роутер → Server Allowed IPs:",
        f"     {networks}",
        f"     WG-Easy сам добавляет VPN-адрес роутера ({peer_route}).",
        "     Эти сети должны принадлежать ТОЛЬКО этому peer.",
        "",
        "  2. WG-Easy → удалённый клиент → Allowed IPs:",
        f"     {plan.tunnel}, {networks}",
        "     Если там уже 0.0.0.0/0 (полный туннель),",
        "     добавлять подсети не требуется. После правки",
        "     скачайте и импортируйте обновлённый профиль.",
        "",
        "  3. На роутере (Keenetic или другом):",
        f"     Убедитесь, что путь к {plan.remote_peer}/32",
        "     идёт через AWG-туннель, а не в обычный интернет.",
        "     Разрешите пересылку трафика VPN → LAN и обратно.",
        "     Для LAN-хостов должен существовать обратный маршрут",
        f"     в {plan.tunnel} через LAN-адрес роутера.",
        "     Если роутер — их шлюз по умолчанию, обычно он уже есть;",
        "     иначе настройте маршрут на основном LAN-шлюзе.",
        "",
        "  4. На сервере WG-Easy:",
        "     Проверьте форвардинг между VPN-клиентами и",
        "     доступность маршрута до сетей за роутером.",
        "     Если включён Per-Client Firewall, явно разрешите",
        "     нужные LAN-подсети для удалённого клиента.",
        "     Allowed IPs задают маршруты, а не права доступа.",
        "",
        "  5. Проверьте соединение:",
        f"     Сначала {plan.router_peer} (туннель роутера),",
        f"     затем {plan.router_lan or 'LAN-адрес роутера'},",
        "     затем отдельный LAN-хост по IP и нужному TCP-порту.",
        "     Проверку с телефона/ПК проведите отдельно:",
        "     результат с VPS не равен результату с клиента.",
        "     Windows: ping <LAN_IP>; Test-NetConnection <LAN_IP> -Port <PORT>.",
        "     Если сеть на телефоне совпадает с удалённой LAN,",
        "     потребуется другой адресный план — маршруты конфликтуют.",
        "",
        "  ВНИМАНИЕ: AWGM только печатает план. Он НЕ меняет",
        "  базу WG-Easy, ключи, маршруты, настройки Keenetic",
        "  или firewall и не перезапускает VPN.",
    ))


def show_routing_guide():
    print("\n  КАК РАБОТАЕТ ДОСТУП К LAN ЧЕРЕЗ AWG")
    print("  Телефон/ПК → AWG-сервер (WG-Easy) → peer-роутер → LAN")
    print("  Поля WG-Easy v15: клиентский Allowed IPs отправляет")
    print("  трафик в туннель; Server Allowed IPs на peer-роутере")
    print("  сообщает серверу, за каким клиентом находится LAN.")
    print("  На Keenetic нужна обратная маршрутизация и разрешения")
    print("  межсетевого экрана. Маршрут не заменяет правило доступа.")
    print("  Для разных клиентов могут понадобиться разные правила.")
    print("  Несколько одинаковых LAN-подсетей за разными роутерами")
    print("  нельзя объявлять одним маршрутом без отдельного дизайна.")
    print("  Не меняйте маршруты рабочей VPS автоматически.")
    print("\n  Пример: AWG 10.8.0.0/24; роутер 10.8.0.5;")
    print("  телефон 10.8.0.3; сеть LAN 192.168.50.0/24.")
    print("  После планирования используйте сетевую диагностику.")


def plan_interactive():
    show_routing_guide()
    print("\n  МАСТЕР НАСТРОЙКИ (только инструкция, без изменений)")
    try:
        tunnel = input("  Сеть AWG CIDR (пример 10.8.0.0/24): ").strip()
        if not tunnel:
            print("  [ИНФО] Отменено.")
            return False
        router = input("  VPN-адрес роутера (пример 10.8.0.5): ").strip()
        remote = input("  VPN-адрес другого устройства (пример 10.8.0.3): ").strip()
        lans = input("  LAN за роутером CIDR (несколько через запятую): ").strip()
        lan_ip = input("  LAN-адрес роутера (необязательно): ").strip()
        plan = build_plan(tunnel, router, remote, lans, lan_ip)
    except (ValueError, EOFError, KeyboardInterrupt) as error:
        print("  [ОТКАЗ]", error or "Ввод отменён.")
        return False
    print()
    print(render_plan(plan))
    return True


def _run(command: list[str], timeout: int = 8):
    """Fixed command vector, bounded duration; shell never invoked."""
    try:
        return subprocess.run(command, capture_output=True, text=True,
                              timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _docker(cmd: list[str], timeout: int = 8):
    return _run(["docker", *cmd], timeout=timeout)


def _available_docker():
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        print("  [ОТКАЗ] Выбран внешний Docker-контекст, диагностика запрещена.")
        return False
    if not shutil.which("docker"):
        print("  [ИНФО] Docker отсутствует — проверить сеть контейнера нельзя.")
        return False
    state = _docker(["container", "inspect", DOCKER_CONTAINER,
                     "--format", "{{.State.Running}}"], timeout=8)
    if state is None or state.returncode != 0 or state.stdout.strip() != "true":
        print("  [ИНФО] Контейнер WG-Easy не запущен или его состояние неизвестно.")
        return False
    return True


def _match_allowed_ips(text: str, target: ipaddress.IPv4Address):
    """Return only network labels, never peer public keys."""
    matched = set()
    for line in text.splitlines():
        # wg/awg show <iface> allowed-ips: <public-key>\t<network>,<network>
        columns = line.split()
        for value in columns[1:]:
            for part in value.split(","):
                try:
                    network = ipaddress.ip_network(part, strict=False)
                except ValueError:
                    continue
                if isinstance(network, ipaddress.IPv4Network) and target in network:
                    matched.add(str(network))
    return tuple(sorted(matched, key=lambda x: ipaddress.ip_network(x).prefixlen,
                        reverse=True))


def _tcp_result(code: int) -> str:
    return {
        0: "[OK] TCP-порт принимает соединение из контейнера WG-Easy.",
        3: "[ИНФО] TCP отклонён (RST): порт закрыт либо отказал сетевой фильтр.",
        4: "[НЕТ ОТВЕТА] TCP тайм-аут. Нельзя отличить фильтрацию от потери маршрута.",
        5: "[НЕТ МАРШРУТА] Внутри контейнера сеть/узел недоступны.",
    }.get(code, "[НЕ ОПРЕДЕЛЕНО] TCP-проверка не выполнена или нет Node.js.")


def _private_target(value: str) -> ipaddress.IPv4Address:
    ip = _addr(value, "Адрес для диагностики")
    if not any(ip in net for net in RFC1918):
        raise ValueError("Проверяются только частные IPv4-адреса локальных сетей.")
    if ip == ipaddress.IPv4Address("0.0.0.0"):
        raise ValueError("Укажите конкретный IP-адрес устройства.")
    return ip


def _port(value: str) -> int | None:
    if not value:
        return None
    if not value.isascii() or not value.isdecimal():
        raise ValueError("TCP-порт должен быть числом от 1 до 65535.")
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError("TCP-порт должен быть от 1 до 65535.")
    return port


def diagnose_target(ip: ipaddress.IPv4Address, port: int | None = None):
    """Probe one explicit target from WG-Easy network namespace only."""
    print(f"\n  ПРОВЕРКА ИЗ КОНТЕЙНЕРА WG-EASY → {ip}")
    print("  Все команды диагностические; ничего не перенастраивается.")
    if not _available_docker():
        return False

    route = _docker(["exec", DOCKER_CONTAINER, "ip", "-4", "route",
                     "get", str(ip)], timeout=8)
    if route is None or route.returncode != 0 or not route.stdout.strip():
        print("  [НЕ ПРОВЕРЕНО] Таблица маршрутов: команда ip недоступна или ошибка.")
    else:
        line = route.stdout.splitlines()[0][:220]
        print("  Маршрут:", line)
        if " dev wg0" not in " " + line:
            print("  [ВНИМАНИЕ] Маршрут не показывает wg0; проверьте Server Allowed IPs.")

    allowed = _docker(["exec", DOCKER_CONTAINER, "awg", "show",
                       "wg0", "allowed-ips"], timeout=8)
    if allowed is None or allowed.returncode != 0:
        print("  [НЕ ПРОВЕРЕНО] Allowed IPs интерфейса wg0 проверить не удалось.")
    else:
        matches = _match_allowed_ips(allowed.stdout, ip)
        if matches:
            print("  [OK] AWG Server Allowed IPs содержит адрес через:", ", ".join(matches[:6]))
            if len(matches) > 1:
                print("  [ВНИМАНИЕ] Найдены пересекающиеся маршруты; уточните владельца LAN.")
        else:
            print("  [ВНИМАНИЕ] Нет Server Allowed IPs для этого IP на wg0.")

    ping = _docker(["exec", DOCKER_CONTAINER, "ping", "-n", "-c",
                    "2", "-W", "2", str(ip)], timeout=8)
    if ping is None:
        print("  [НЕ ПРОВЕРЕНО] ICMP: команда недоступна либо превышен тайм-аут.")
    elif ping.returncode == 0:
        print("  [OK] ICMP: устройство ответило из контейнера.")
    else:
        print("  [НЕТ ОТВЕТА] ICMP: хост может блокировать ping (не доказательство сбоя).")

    if port is not None:
        tcp = _docker(["exec", DOCKER_CONTAINER, "node", "-e",
                       TCP_JS, str(ip), str(port)], timeout=8)
        print(f"  TCP {port}:", _tcp_result(tcp.returncode) if tcp is not None
              else "[НЕ ПРОВЕРЕНО] Нет ответа диагностического инструмента.")
    print("  Проверка из WG-Easy не подтверждает доступ с телефона/ПК.")
    print("  Для проверки другого направления повторите тест непосредственно с клиента.")
    print("  При отсутствии доступа проверьте маршрут, Allowed IPs,")
    print("  обратный путь через Keenetic и firewall на всех узлах.")
    return True


def probe_interactive():
    print("\n  ПРОВЕРКА ДОСТУПНОСТИ IP И ПОРТА")
    print("  Проверяется только один введённый IPv4-адрес из контейнера WG-Easy.")
    try:
        target = input("  IP устройства за роутером (пример 192.168.50.10): ").strip()
        if not target:
            print("  [ИНФО] Отменено.")
            return False
        ip = _private_target(target)
        port = _port(input("  TCP-порт (Enter — только маршрут и ICMP): ").strip())
    except (ValueError, EOFError, KeyboardInterrupt) as error:
        print("  [ОТКАЗ]", error or "Ввод отменён.")
        return False
    return diagnose_target(ip, port)
