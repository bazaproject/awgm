"""AWG 3.1 for fresh WG-Easy 15.5 installs and I-only repair for existing clients."""

import base64
import json
import os
import re
import secrets
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from modules.confirmation import confirm_action
from modules.environment import is_wsl
from modules.prepared_publish import _restore_lock
from modules.startup import run_checked
from modules.wg_easy import DATA_DIR


DATABASE = DATA_DIR / "wg-easy.db"
BACKUP_DIR = Path("/root")
MODULE_VERSION = Path("/sys/module/amneziawg/version")


def generate_profile():
    """Keep the tested packet layout, with fresh binary fields per installation."""
    token = secrets.token_hex
    return (
        f"<b 0xc10000000112{token(18)}0d{token(13)}00409b{token(2)}><rc 19><t><r 130>",
        f"<t><b 0x{token(8)}><r 500><rc 7><rd 6>",
        f"<t><r 500><b 0x{token(15)}><rc 11><rd 8>",
        f"<b 0x{token(13)}><t><rc 4><r 500><rd 4>",
        f"<rc 7><b 0x{token(5)}><r 500><t><rd 4>",
    )


def _connect(mode):
    path = DATABASE
    if (not path.is_file() or path.resolve() != path or path.stat().st_nlink != 1
            or any(Path(str(path) + ext).is_symlink() for ext in ("-wal", "-shm", "-journal"))):
        raise RuntimeError("Проверьте файл базы WG-Easy и путь к нему.")
    return sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=5)


def _read(db):
    template = db.execute("""
        SELECT default_i1, default_i2, default_i3, default_i4, default_i5
        FROM user_configs_table WHERE id='wg0'
    """).fetchone()
    if template is None:
        raise RuntimeError("В базе WG-Easy нет шаблона wg0.")
    clients = {
        row[0]: row[1:] for row in db.execute("""
            SELECT id, i1, i2, i3, i4, i5 FROM clients_table
            WHERE interface_id='wg0' ORDER BY id
        """)
    }
    for values in (template, *clients.values()):
        if any(v is not None and (not isinstance(v, str) or not v.isprintable()) for v in values):
            raise RuntimeError("Недопустимый тип или управляющий символ в I1–I5.")
    return template, clients


def _fill(values, defaults):
    return tuple(v if v and v.strip() else new for v, new in zip(values, defaults))


def _save_previous(template, clients):
    # Only the previous I-fields, never the WireGuard credentials.
    with tempfile.NamedTemporaryFile(
        "w", dir=BACKUP_DIR, prefix="awgm-I-", suffix=".json", delete=False,
    ) as stream:
        json.dump({"wg0": template, "clients": clients}, stream)
        stream.flush()
        os.fsync(stream.fileno())
    return stream.name


def _apply(*, expected):
    with closing(_connect("rw")) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        template, clients = _read(db)
        if (template, clients) != expected:
            raise RuntimeError("Данные изменились. Проверьте план ещё раз.")

        profile = _fill(template, generate_profile())
        updated = {cid: _fill(values, profile) for cid, values in clients.items()}
        changed = {cid: old for cid, old in clients.items() if old != updated[cid]}
        if template == profile and not changed:
            return 0
        print("[КОПИЯ] Прежние I-поля сохранены в", _save_previous(template, changed))
        if template != profile:
            db.execute("""
                UPDATE user_configs_table SET
                    default_i1=?, default_i2=?, default_i3=?, default_i4=?, default_i5=?,
                    updated_at=CURRENT_TIMESTAMP WHERE id='wg0'
            """, profile)
        db.executemany("""
            UPDATE clients_table SET i1=?, i2=?, i3=?, i4=?, i5=?, updated_at=CURRENT_TIMESTAMP
            WHERE interface_id='wg0' AND id=?
        """, ((*updated[cid], cid) for cid in changed))
        if _read(db) != (profile, updated):
            raise RuntimeError("WG-Easy не подтвердил запись I1–I5.")
    return len(changed)


# WG-Easy 15.5 copies J and I from user_configs_table when a client is
# created. The patched export inherits the advanced interface fields.
# Keep the working one3 profile separate from the existing I-only repair.
_SERVER_COLUMNS = (
    "j_c", "j_min", "j_max", "s1", "s2", "s3", "s4", "h1", "h2", "h3", "h4",
    "header_protection_key", "random_trailers", "content_padding_addition",
    "rekey_after_time", "rekey_timeout", "reject_after_time", "keepalive_timeout",
    "max_handshake_attempts", "disable_cookies", "i1", "i2", "i3", "i4", "i5",
)
_SERVER = "SELECT " + ", ".join(_SERVER_COLUMNS) + " FROM interfaces_table WHERE name='wg0'"
_DEFAULT_J = "SELECT default_j_c, default_j_min, default_j_max FROM user_configs_table WHERE id='wg0'"
_FIELDS = (
    "Jc", "Jmin", "Jmax", "S1", "S2", "S3", "S4", "H1", "H2", "H3", "H4",
    "HeaderProtectionKey", "RandomTrailers", "ContentPaddingAddition",
    "RekeyAfterTime", "RekeyTimeout", "RejectAfterTime", "KeepaliveTimeout",
    "MaxHandshakeAttempts", "DisableCookies", "I1", "I2", "I3", "I4", "I5",
)
_TESTED_BASE = (3, 18, 121, 17, 15, 32, 31, "1", "2", "3", "4")
_TESTED_ADVANCED = (1, "4-32", "115-126", "4-6", "170-187", "14-16", "14-23", 0)
_I1_PATTERN = r"<b 0xc1000000010f[0-9a-f]{30}14[0-9a-f]{40}004059[0-9a-f]{4}><rc 19><t><r 64>"


def _generate_fresh_packets():
    """Preserve the tested layout and choose new binary IDs per installation."""
    return (
        f"<b 0xc1000000010f{secrets.token_hex(15)}14{secrets.token_hex(20)}004059{secrets.token_hex(2)}><rc 19><t><r 64>",
        None, None, None, None,
    )


def _generate_server():
    key = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    return (*_TESTED_BASE, key, *_TESTED_ADVANCED, *_generate_fresh_packets())


def _is_seeded(server, defaults, template):
    # A retry must match this exact profile (including deliberately unused I2–I5).
    # Never accept an arbitrary pre-existing profile as an initialized install.
    try:
        valid_key = len(base64.b64decode(server[11], validate=True)) == 32
    except (ValueError, TypeError):
        return False
    return (
        valid_key
        and server[:11] == _TESTED_BASE
        and server[12:20] == _TESTED_ADVANCED
        and defaults == server[:3]
        and template == server[20:]
        and bool(re.fullmatch(_I1_PATTERN, template[0] or ""))
        and template[1:] == (None,) * 4
    )


def _seed_fresh():
    with closing(_connect("rw")) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        template, clients = _read(db)
        if clients:
            raise RuntimeError("Уже есть клиенты wg0. Автонастройка отменена.")
        server = db.execute(_SERVER).fetchone()
        defaults = db.execute(_DEFAULT_J).fetchone()
        if not server or not defaults:
            raise RuntimeError("Не найден интерфейс или шаблон wg0.")
        if (db.execute("SELECT setup_step FROM general_table").fetchall() != [(1,)]
                or db.execute("SELECT 1 FROM users_table LIMIT 1").fetchone()):
            raise RuntimeError("Настройка панели уже завершалась. Автонастройка отменена.")
        if _is_seeded(server, defaults, template):
            return server, False
        if (server[:7] != (7, 10, 1000, 128, 56, None, None)
                or server[11:] != (None,) * (len(_SERVER_COLUMNS) - 11)
                or defaults != (7, 10, 1000)
                or template != (None,) * 5):
            raise RuntimeError("Параметры wg0 уже менялись. Автонастройка отменена.")

        server = _generate_server()
        packets = server[20:]
        assignments = ", ".join(column + "=?" for column in _SERVER_COLUMNS)
        db.execute(
            "UPDATE interfaces_table SET " + assignments
            + ", updated_at=CURRENT_TIMESTAMP WHERE name='wg0'", server,
        )
        db.execute("""
            UPDATE user_configs_table SET default_j_c=?, default_j_min=?, default_j_max=?,
                default_i1=?, default_i2=?, default_i3=?, default_i4=?, default_i5=?,
                updated_at=CURRENT_TIMESTAMP WHERE id='wg0'
        """, (*server[:3], *packets))
        if (db.execute(_SERVER).fetchone() != server
                or db.execute(_DEFAULT_J).fetchone() != server[:3]
                or _read(db) != (packets, {})):
            raise RuntimeError("Не удалось проверить запись профиля AWG.")
        return server, True


def _check_live(container, server):
    # showconf includes private keys. Never print its output or put keys in argv.
    raw = run_checked(["docker", "exec", container, "awg", "showconf", "wg0"], "Профиль wg0")
    live = {}
    for line in raw.splitlines():
        if line.strip() == "[Peer]":
            break
        name, sep, value = line.partition("=")
        if sep and name.strip() in _FIELDS:
            live[name.strip()] = value.strip()
    expected = {
        name: ("on" if value else "off") if name in ("RandomTrailers", "DisableCookies") else str(value)
        for name, value in zip(_FIELDS, server) if value is not None
    }
    # Unused packets may be absent from showconf or printed with an empty value.
    for name in ("I2", "I3", "I4", "I5"):
        if live.get(name) == "":
            live.pop(name)
    if live != expected:
        raise RuntimeError("Параметры активного wg0 расходятся с базой WG-Easy.")


def initialize_client_defaults():
    """Only for the guarded fresh launch, before panel setup or client creation."""
    try:
        container = run_checked(
            ["docker", "inspect", "--format", "{{.Id}}", "wg-easy"], "ID WG-Easy")
        if not re.fullmatch(r"[a-f0-9]{64}", container):
            raise RuntimeError("Не удалось определить контейнер WG-Easy.")
        version = run_checked(["docker", "exec", container, "awg", "--version"], "Версия awg")
        if (not re.search(r"\bv3\.1(?:\.|\s|$)", version)
                or not MODULE_VERSION.read_text().strip().startswith("3.1.")):
            raise RuntimeError("Для этого профиля требуются модуль и утилиты AWG 3.1.")
        server, changed = _seed_fresh()
    except (OSError, sqlite3.Error) as error:
        raise RuntimeError(
            "Не удалось подготовить профиль AWG 3.1. Проверьте модуль и базу WG-Easy."
        ) from error

    try:
        if changed:
            # WG-Easy renders wg0.conf from SQLite at startup. Restart only
            # the exact container we just initialized, never by mutable name.
            print("[ИНФО] Применяем профиль AWG 3.1. Перезапускаем новый контейнер WG-Easy.")
            run_checked(["docker", "restart", "--time", "5", container], "Перезапуск WG-Easy")
            deadline = time.monotonic() + 240
            while True:
                health = run_checked(
                    ["docker", "inspect", "--format", "{{.State.Health.Status}}", container],
                    "Готовность WG-Easy")
                if health == "healthy":
                    break
                if health != "starting" or time.monotonic() >= deadline:
                    raise RuntimeError("WG-Easy не подтвердил готовность.")
                time.sleep(2)
        _check_live(container, server)
    except RuntimeError as error:
        raise RuntimeError(
            "Профиль сохранён, но применение не подтверждено. До выдачи конфигов "
            "проверьте WG-Easy и wg0. Повторно создавать VPN не нужно."
        ) from error
    print("[OK] Параметры AWG 3.1 проверены на wg0. Шаблон клиентов готов (I1; I2–I5 не используются).")


def _can_manage():
    return not is_wsl() and os.geteuid() == 0


def manage_obfuscation():
    if not _can_manage():
        print("[БЛОК] Откройте AWGM через sudo на Ubuntu VPS.")
        return False

    try:
        with closing(_connect("ro")) as db:
            db.execute("BEGIN")
            template, clients = _read(db)
        filled = sum(bool(v and v.strip()) for v in template)
        incomplete = sum(any(not v or not v.strip() for v in row) for row in clients.values())
        print(f"  Шаблон wg0 — {filled}/5. Клиентов с полным набором — "
              f"{len(clients) - incomplete} из {len(clients)}.")
        if filled == 5 and not incomplete:
            print("[OK] Все поля заполнены. Изменений нет.")
            return True
        if not confirm_action("ОБФУСКАЦИЯ КЛИЕНТОВ WG0", (
            "Сохранить прежние I-поля в /root/awgm-I-*.json",
            f"Сгенерировать недостающие поля шаблона ({5 - filled})",
            f"Заполнить пустые поля клиентов из шаблона. Клиентов к обновлению — {incomplete}",
            "Сохранить все заполненные поля. VPN продолжит работать",
        )):
            return False
        with _restore_lock():
            count = _apply(expected=(template, clients))
        print(f"[OK] Шаблон wg0 готов (5/5). Обновлено клиентов — {count}.")
        if count:
            print("Заново скачайте и импортируйте профили обновлённых клиентов.")
        return True
    except (OSError, sqlite3.Error, RuntimeError) as error:
        print("[ОШИБКА]", error)
        return False
