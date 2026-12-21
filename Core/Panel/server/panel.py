"""LaLune Panel HTTP API and subscription pages."""
import base64
import contextlib
import datetime as dt
import errno
import hmac
import hashlib
from http.cookies import SimpleCookie, CookieError
import html
import io
import ipaddress
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import sqlite3
import ssl
import socket
import threading
import time
import urllib.error
import urllib.parse as url
import urllib.request
import uuid
from http import HTTPStatus as HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from host_info import HostInfo, MANUAL_CORES, bootstrap_decision

INSTALLABLE_CORES = ("RoVS", "ToTS", "MRTT")
PROTOCOLS = ("RoVS", "CSQTTR", "ToTS", "Jorey")
FIELDS = {
    "RoVS": ("url", "token", "host", "port", "hashes", "caPem"),
    "CSQTTR": ("url", "token", "host", "port", "hashes", "caPem"),
    "ToTS": ("url", "token", "provider", "providerData"),
    "Jorey": ("url", "token", "wss", "https", "tlsName", "caPem"),
}
SECRET_FIELDS = {"token", "providerData", "wbSession"}
TOTS_PROVIDERS = frozenset(("vk", "vk-workspace", "jazz", "ya-docs", "mail-docs", "wb-chat", "max", "cups", "telemost"))
NOW = lambda: dt.datetime.now(dt.timezone.utc)
MAX_BODY = 128 * 1024


class PanelError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def bad(message):
    raise PanelError(HTTP.BAD_REQUEST, message)


def text(value, field, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        bad(f"Заполните поле «{field}» (до {limit} символов)")
    return value.strip()


def day(value):
    # An explicit integer/string zero is unlimited; JSON false and 0.0 are not.
    if value == "0" or (type(value) is int and value == 0):
        return 0
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        bad("Дата должна быть в формате ГГГГ-ММ-ДД или 0")
    try:
        until = dt.datetime.fromisoformat(value).replace(tzinfo=dt.timezone.utc)
        until += dt.timedelta(days=1)
    except (ValueError, OverflowError):
        bad("Некорректная дата")
    if until <= NOW():
        bad("Дата окончания уже прошла")
    return int(until.timestamp())


def encoded(value):
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def address(value):
    try:
        parsed = url.urlsplit("//" + value)
        if parsed.path or parsed.query or parsed.fragment or parsed.username or not parsed.port:
            raise ValueError()
        ipaddress.ip_address(parsed.hostname)
    except (ValueError, AttributeError):
        bad("Адрес Jorey должен быть IP:порт (IPv6 в квадратных скобках)")
    return value


def normalized_settings(protocol, data, old):
    if protocol not in PROTOCOLS:
        bad("Неизвестный протокол")
    clean = {}
    for key in FIELDS[protocol]:
        value = data.get(key, "")
        if key in SECRET_FIELDS and value == "" and key in old:
            value = old[key]
        if key == "hashes" or (key == "caPem" and protocol != "Jorey"):
            clean[key] = value.strip() if isinstance(value, str) else ""
        elif key == "providerData":
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    bad("providerData должен содержать JSON-объект")
            if not isinstance(value, dict):
                bad("providerData должен содержать JSON-объект")
            clean[key] = value
        else:
            clean[key] = text(value, key, 16384 if key == "caPem" else 512)
    if "url" in clean:
        try:
            target = url.urlsplit(clean["url"])
            if target.scheme not in ("http", "https") or not target.hostname or target.username or target.query or target.fragment:
                raise ValueError()
            _ = target.port
        except ValueError:
            bad("Укажите базовый адрес HTTP(S) API")
    if protocol in ("RoVS", "CSQTTR"):
        if not re.fullmatch(r"[a-zA-Z0-9.:-]+", clean["host"]):
            bad("Некорректный адрес сервера")
        if not clean["port"].isdigit() or not 1 <= int(clean["port"]) <= 65535:
            bad("Некорректный порт сервера")
    if protocol == "Jorey":
        for key in ("wss", "https"):
            address(clean[key])
        if "-----BEGIN CERTIFICATE-----" not in clean["caPem"]:
            bad("Укажите доверенный CA в формате PEM")
    if protocol == "ToTS":
        patch = data.get("providerPatch", {})
        if not isinstance(patch, dict) or any(key not in TOTS_PROVIDERS or not isinstance(value, dict) for key, value in patch.items()):
            bad("Некорректные данные провайдера ToTS")
        # A blank form leaves other saved providers untouched.
        if patch:
            clean["providerData"] = {**clean["providerData"], **patch}
        options = data.get("providerUi", old.get("providerUi", {}))
        if not isinstance(options, dict) or any(
            name not in TOTS_PROVIDERS or not isinstance(value, dict)
            or type(value.get("enabled")) is not bool
            or type(value.get("share")) is not int or not 0 <= value["share"] <= 100
            for name, value in options.items()
        ):
            bad("Некорректные настройки провайдеров")
        clean["providerUi"] = options
        session = data.get("wbSession", old.get("wbSession", ""))
        if session:
            try:
                if not isinstance(session, str) or len(session.encode()) > 65536:
                    raise ValueError()
                account = json.loads(session)
                if not isinstance(account, dict) or account.get("version") != 1:
                    raise ValueError()
                account_id = account.get("user_id")
                access = account.get("access_token")
                if not isinstance(account_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", account_id) or account_id in (".", ".."):
                    raise ValueError()
                if not isinstance(access, str) or not re.fullmatch(r"[!-~]+", access):
                    raise ValueError()
                validation_key = account.get("validation_key")
                if validation_key is not None and (not isinstance(validation_key, str) or not re.fullmatch(r"[!-~]+", validation_key)):
                    raise ValueError()
            except (ValueError, TypeError):
                bad("Некорректный файл .wb-session")
            clean["wbAccount"] = account_id
            clean["wbSession"] = session
    return clean


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def upstream(settings, path, body=None, method="POST", *, expect_list=False, timeout=100):
    request = urllib.request.Request(
        settings["url"].rstrip("/") + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Authorization": "Bearer " + settings["token"], "Content-Type": "application/json"},
    )
    try:
        context = ssl.create_default_context(cadata=settings.get("caPem") or None)
        handlers = [NoRedirect(), urllib.request.HTTPSHandler(context=context)]
        if url.urlsplit(settings["url"]).hostname in ("127.0.0.1", "::1", "localhost"):
            handlers.append(urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)
        with opener.open(request, timeout=timeout) as response:
            payload = response.read(MAX_BODY + 1)
        if not payload:
            return {}
        result = json.loads(payload)
        if expect_list and isinstance(result, list):
            return result
        if not isinstance(result, dict) or result.get("ok") is False:
            raise ValueError()
        return result
    except (OSError, ValueError) as error:
        status = getattr(error, "code", None)
        message = f"Сервер выпуска отклонил запрос (HTTP {status})" if status else "Ошибка ответа сервера выпуска"
        raise PanelError(HTTP.BAD_GATEWAY, message) from error


def provision(protocol, settings, name, expires):
    if protocol == "ToTS":
        identity = str(uuid.uuid4())
        days = validity_days(expires)
        provider_data = settings["providerData"]
        request = {
            "device_id": identity, "password": secrets.token_hex(24),
            "provider": settings["provider"], "provider_data": provider_data,
            "valid_days": days,
        }
        wb = provider_data.get("wb-chat")
        if isinstance(wb, dict) and settings.get("wbSession"):
            wb = {**wb}
            if wb.get("server_user_id", settings["wbAccount"]) == settings["wbAccount"]:
                wb["server_user_id"] = settings["wbAccount"]
                request["provider_data"] = {**provider_data, "wb-chat": wb}
                request["wb_chat_server_session"] = settings["wbSession"]
        result = upstream(settings, "/v1/configs", request)
        link = result.get("uri")
        if not isinstance(link, str) or not re.fullmatch(r"tots://[A-Za-z0-9_-]+={0,2}", link):
            with contextlib.suppress(PanelError):
                upstream(settings, "/v1/configs/" + identity, method="DELETE")
            raise PanelError(HTTP.BAD_GATEWAY, "ToTS не вернул конфиг")
        upstream_expiry = result.get("expires_at", "")
        if not expires:
            if not isinstance(upstream_expiry, str) or not upstream_expiry.startswith("9999-"):
                with contextlib.suppress(PanelError):
                    upstream(settings, "/v1/configs/" + identity, method="DELETE")
                raise PanelError(HTTP.BAD_GATEWAY, "Для бессрочных конфигов обновите сервер ToTS")
            upstream_expiry = ""
        return link, identity, upstream_expiry
    if protocol == "Jorey":
        result = upstream(settings, "/v1/clients", {"expiry": expires})
        identity, psk = result.get("client_id", ""), result.get("psk", "")
        if not (isinstance(identity, str) and re.fullmatch(r"[a-f0-9]{32}", identity)
                and isinstance(psk, str) and re.fullmatch(r"[a-f0-9]{64}", psk)):
            raise PanelError(HTTP.BAD_GATEWAY, "Jorey не вернул ключ клиента")
        config = {k: settings[k] for k in ("wss", "https", "tlsName", "caPem")}
        config.update(version=1, seed=secrets.token_urlsafe(24), clientId=identity, psk=psk)
        return "jorey://" + encoded(json.dumps(config, separators=(",", ":"))), identity, ""
    password = secrets.token_hex(24)
    result = upstream(settings, "/api/clients", {
        "name": name, "days": validity_days(expires), "password": password,
        "peer_port": int(settings["port"]), "hash": settings["hashes"],
    })
    if result.get("password") != password or result.get("reload_error"):
        with contextlib.suppress(PanelError):
            upstream(settings, "/api/clients/" + password, method="DELETE")
        raise PanelError(HTTP.BAD_GATEWAY, "Ядро не подтвердило добавление пароля")
    arguments = {
        "v": "2", "host": settings["host"], "peer": settings["port"],
        "password": password,
    }
    if settings["hashes"]:
        arguments["hashes"] = settings["hashes"]
    return protocol.lower() + "://connect?" + url.urlencode(arguments, safe="+,"), "", ""


def validity_days(expires):
    if not expires:
        return 0
    days = max(1, (expires - int(NOW().timestamp()) + 86399) // 86400)
    if days > 3650:
        bad("Срок действия не может превышать 3650 дней")
    return days


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialize(path):
    with contextlib.closing(connect(path)) as db:
        db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS groups (id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL);
        CREATE TABLE IF NOT EXISTS settings (protocol TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS first_bind (id INTEGER PRIMARY KEY CHECK(id=1), port INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS provider_presets (
          id TEXT PRIMARY KEY, protocol TEXT NOT NULL, label TEXT NOT NULL,
          data TEXT NOT NULL, UNIQUE(protocol, label)
        );
        CREATE TABLE IF NOT EXISTS configs (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, protocol TEXT NOT NULL,
          group_id TEXT REFERENCES groups(id), expiry INTEGER NOT NULL,
          link TEXT NOT NULL, upstream_id TEXT NOT NULL, upstream_expiry TEXT NOT NULL,
          created INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS feeds (
          id TEXT PRIMARY KEY, digest TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
          expiry INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS feed_members (
          feed_id TEXT NOT NULL REFERENCES feeds(id) ON DELETE CASCADE,
          config_id TEXT NOT NULL REFERENCES configs(id) ON DELETE CASCADE,
          position INTEGER NOT NULL, PRIMARY KEY(feed_id,config_id)
        );
        CREATE TABLE IF NOT EXISTS traffic_quotas (
          config_id TEXT PRIMARY KEY REFERENCES configs(id),
          bytes INTEGER NOT NULL, reached INTEGER NOT NULL DEFAULT 0
        );
        """)


def setting(db, protocol):
    row = db.execute("SELECT data FROM settings WHERE protocol=?", (protocol,)).fetchone()
    return json.loads(row["data"]) if row else {}


OWNER_FIELDS = {
    "RoVS": ("url", "token", "host", "port", "caPem"),
    "CSQTTR": ("url", "token", "host", "port", "caPem"),
    "ToTS": ("url", "token", "provider"),
    "Jorey": ("url", "token", "wss", "https", "tlsName", "caPem"),
}


def save_owner_settings(db, protocol, data):
    if protocol not in OWNER_FIELDS or not data or not set(data) <= set(OWNER_FIELDS[protocol]):
        bad("Ожидаются параметры вашей службы управления, а не файлы, сессии или реквизиты провайдера")
    if any(not isinstance(value, str) for value in data.values()):
        bad("Параметры должны быть строками")
    db.execute("BEGIN IMMEDIATE")
    old = setting(db, protocol)
    endpoint = data.get("url", old.get("url", "")).strip()
    if old.get("url") and endpoint != old["url"]:
        bad("В начальной настройке нельзя менять адрес существующего API")
    # No contact with the address is made here; require TLS for non-loopback APIs.
    try:
        target = url.urlsplit(endpoint)
        local = target.hostname == "localhost" or ipaddress.ip_address(target.hostname or "").is_loopback
    except ValueError:
        local = False
    if not (endpoint.startswith("https://") or (endpoint.startswith("http://") and local)):
        bad("Для API используйте HTTPS или локальный HTTP через loopback")
    merged = {**old, **data}
    if protocol == "ToTS":
        if merged.get("provider", "") not in TOTS_PROVIDERS:
            bad("Укажите тип уже настроенного вами провайдера")
        merged.setdefault("providerData", {})
    clean = normalized_settings(protocol, merged, old)
    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (protocol, json.dumps({**old, **clean})))
    return {"saved": True, "management": "not_probed"}


def assess_bootstrap(database, protocol, host):
    # Read each time in the worker, using its own connection. Never send saved
    # credentials to a helper, connect to previous URLs, or repeat setup blindly.
    with contextlib.closing(connect(database)) as db:
        row = db.execute("SELECT data FROM settings WHERE protocol=?", (protocol,)).fetchone()
        record = json.loads(row["data"]) if row else {}
        has_settings = "absent" if row is None else "incomplete"
        if row is not None and isinstance(record, dict):
            required = OWNER_FIELDS.get(protocol, ("url", "token"))
            # Never inspect provider sessions or connect to management endpoints.
            public_fields = {key: record.get(key, "") for key in required}
            try:
                if protocol in OWNER_FIELDS:
                    if protocol == "ToTS":
                        if public_fields["provider"] not in TOTS_PROVIDERS:
                            raise ValueError()
                        public_fields["providerData"] = {}
                    normalized_settings(protocol, public_fields, {})
                else:
                    endpoint = url.urlsplit(public_fields["url"])
                    if (endpoint.scheme not in ("http", "https") or not endpoint.hostname or
                            not isinstance(public_fields["token"], str) or not public_fields["token"].strip()):
                        raise ValueError()
                has_settings = "credentials"
            except (PanelError, ValueError, TypeError, AttributeError):
                pass
    return bootstrap_decision(protocol, has_settings, host)


def configure_installed_core(database, protocol, detected, *, preserve_existing=False):
    if not detected:
        raise ValueError("Ядро запущено, но реквизиты управления не найдены")
    with contextlib.closing(connect(database)) as db, db:
        if preserve_existing and db.execute("SELECT 1 FROM settings WHERE protocol=?", (protocol,)).fetchone():
            raise ValueError("Настройки изменились. Сохраняем существующую запись.")
        # Keep the operator's provider data and per-core defaults.
        saved = {**setting(db, protocol), **detected}
        if protocol == "ToTS":
            saved.setdefault("provider", "telemost")
            saved.setdefault("providerData", {})
        if protocol in FIELDS:
            saved = normalized_settings(protocol, saved, saved)
        if protocol == "RoVS":
            clients = upstream(saved, "/api/clients", method="GET", expect_list=True, timeout=8)
            if not isinstance(clients, list):
                raise ValueError("RoVS не вернул список клиентов")
        elif protocol == "MRTT":
            result = upstream(saved, "/admin/passwords", method="GET", timeout=8)
            if not isinstance(result.get("passwords"), list):
                raise ValueError("MRTT не вернул список ключей")
        elif protocol == "ToTS":
            # The native API rejects short passwords before provisioning anything.
            request = urllib.request.Request(
                saved["url"] + "/v1/configs",
                data=json.dumps({
                    "device_id": str(uuid.uuid4()), "password": "x", "valid_days": 1,
                    "provider": "telemost", "provider_data": {},
                }).encode(),
                headers={"Authorization": "Bearer " + saved["token"], "Content-Type": "application/json"},
            )
            opener = urllib.request.build_opener(NoRedirect(), urllib.request.ProxyHandler({}))
            try:
                with opener.open(request, timeout=8):
                    raise ValueError("ToTS неожиданно принял проверочный запрос")
            except urllib.error.HTTPError as error:
                with error:
                    if error.code != HTTP.BAD_REQUEST or b"password too short" not in error.read(256):
                        raise ValueError("API ToTS не подтвердил настройки управления") from error
        if preserve_existing:
            # Operator may edit settings while the upstream acknowledgement is in flight.
            # Existing records always win in bootstrap; do not overwrite or delete them.
            inserted = db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(protocol) DO NOTHING",
                                  (protocol, json.dumps(saved)))
            if inserted.rowcount != 1:
                raise ValueError("Настройки изменились. Сохраняем существующую запись.")
        else:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (protocol, json.dumps(saved)))


def client_fields(db, body):
    name = text(body.get("name"), "Имя", 80)
    group = body.get("group_id") or None
    if group is not None and (not isinstance(group, str) or not db.execute("SELECT 1 FROM groups WHERE id=?", (group,)).fetchone()):
        bad("Группа не найдена")
    return name, group


def provider_settings(db, protocol, settings, body):
    if protocol not in ("RoVS", "CSQTTR", "ToTS"):
        return settings
    picked = body.get("preset_id")
    if picked:
        row = db.execute("SELECT data FROM provider_presets WHERE id=? AND protocol=?", (picked, protocol)).fetchone()
        if row is None:
            bad("Набор провайдера не найден")
        values = json.loads(row["data"])
    else:
        values = body.get("provider_options", {})
    if not isinstance(values, dict):
        bad("Некорректные параметры провайдера")
    result = dict(settings)
    if protocol in ("RoVS", "CSQTTR"):
        if "provider_options" in body or picked:
            hashes = values.get("hashes", "")
            if not isinstance(hashes, str) or len(hashes) > 4096:
                bad("Некорректные хеши")
            values = {"hashes": hashes.strip()}
            result.update(values)
    elif "provider_options" in body or picked:
        provider = values.get("provider") or settings["provider"]
        data = values.get("providerData") or {}
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                bad("Данные провайдера должны быть JSON")
        if not isinstance(data, dict):
            bad("Данные провайдера должны быть JSON-объектом")
        values = {"provider": text(provider, "Провайдер", 80), "providerData": data}
        result.update(values)
    if protocol == "ToTS" and not picked and "provider_options" not in body:
        flags = settings.get("providerUi", {})
        if flags:
            result["providerData"] = {
                key: value for key, value in settings.get("providerData", {}).items()
                if flags.get(key, {}).get("enabled", True)
            }
            for key in ("vk-workspace", "max"):
                if flags.get(key, {}).get("enabled"):
                    result["providerData"].setdefault(key, {})
            if flags.get("wb-chat", {}).get("enabled") and settings.get("wbSession"):
                result["providerData"].setdefault("wb-chat", {})
    label = body.get("preset_label")
    if label:
        label = text(label, "Название набора", 80)
        db.execute(
            "INSERT INTO provider_presets VALUES (?, ?, ?, ?) ON CONFLICT(protocol, label) DO UPDATE SET data=excluded.data",
            (uuid.uuid4().hex, protocol, label, json.dumps(values)),
        )
    return result


def public_config(row):
    result = dict(row)
    result.pop("upstream_id")
    result["subscription"] = "/config/" + row["id"]
    result["import"] = "lalune://" + encoded(row["link"])
    return result


def enforce_rovs_quotas(database):
    with contextlib.closing(connect(database)) as db:
        limits = db.execute("""SELECT config_id, bytes, link FROM traffic_quotas
            JOIN configs ON id=config_id WHERE reached=0 AND protocol='RoVS'""").fetchall()
        if not limits:
            return 0
        configured = setting(db, "RoVS")
    if not configured:
        return 0
    clients = upstream(configured, "/api/clients", method="GET", expect_list=True, timeout=5)
    if not isinstance(clients, list):
        return 0
    over = []
    for limit in limits:
        password = url.parse_qs(url.urlsplit(limit["link"]).query).get("password", [""])[0]
        client = next((row for row in clients if isinstance(row, dict) and row.get("password") == password), None)
        if not password or client is None:
            continue
        up, down = client.get("up"), client.get("down")
        if type(up) is int and type(down) is int and min(up, down) >= 0 and up + down >= limit["bytes"]:
            over.append((limit["config_id"], password))
    if not over:
        return 0
    result = upstream(configured, "/api/clients/batch-toggle",
                      {"active": False, "passwords": [password for _, password in over]}, timeout=5)
    if result.get("updated") != len(over):
        return 0
    with contextlib.closing(connect(database)) as db, db:
        db.executemany("UPDATE traffic_quotas SET reached=1 WHERE config_id=?", ((key,) for key, _ in over))
    return len(over)


def start_quota_monitor(server):
    def run():
        waiter = threading.Event()
        while not waiter.wait(10):
            try:
                count = enforce_rovs_quotas(server.database)
                if count:
                    server.host.log(f"Доступ приостановлен по лимиту трафика: {count}")
            except (PanelError, sqlite3.Error):
                continue
    threading.Thread(target=run, daemon=True, name="rovs-quotas").start()


def feed_status(row, now):
    if row["revoked"]:
        return "revoked"
    return "expired" if row["expiry"] and row["expiry"] <= now else "active"


def feed_profiles(db, selected):
    if not isinstance(selected, list) or not 1 <= len(selected) <= 64 or not all(
        isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{32}", key) for key in selected
    ) or len(set(selected)) != len(selected):
        bad("Выберите от 1 до 64 разных профилей")
    slots = ",".join("?" for _ in selected)
    rows = db.execute(f"""SELECT c.*, q.reached AS paused FROM configs c
        LEFT JOIN traffic_quotas q ON q.config_id = c.id WHERE c.id IN ({slots})""", selected)
    return {r["id"]: r for r in rows}


def effective_expiry(row, expiry=0):
    dates = [n for n in (row["expiry"], expiry) if n]
    if row["upstream_expiry"]:
        try:
            until = dt.datetime.fromisoformat(row["upstream_expiry"].replace("Z", "+00:00"))
            if until.tzinfo is None:
                return -1
            dates.append(int(until.timestamp()))
        except (ValueError, OverflowError, TypeError, OSError):
            return -1  # Unknown deadline: do not hand out this profile.
    return min(dates, default=0)


def make_feed(name, expiry, rows, now):
    configs = []
    for row in rows:
        end = effective_expiry(row, expiry)
        if not row["paused"] and (not end or end > now):
            configs.append({"name": row["name"], "protocol": row["protocol"],
                            "config": row["link"], "expires": str(end)})
    return {"hoster": name, "configs": configs}


def feed_api(db, path, method, get_body, public_url):
    now = int(NOW().timestamp())
    if path == "/api/subscriptions" and method == "GET":
        rows = db.execute("SELECT id, name, expiry, revoked FROM feeds ORDER BY created DESC, id")
        items = []
        for row in rows:
            keys = db.execute("SELECT config_id FROM feed_members WHERE feed_id=? ORDER BY position", (row["id"],))
            items.append({"id": row["id"], "name": row["name"], "expiry": row["expiry"],
                          "status": feed_status(row, now), "config_ids": [v[0] for v in keys]})
        return HTTP.OK, {"subscriptions": items}

    match = re.fullmatch(r"/api/subscriptions/([0-9a-f]{32})(/revoke)?", path)
    creating = path == "/api/subscriptions" and method == "POST"
    if not creating and not (match and (
        (method == "POST" and match[2]) or (method == "PUT" and not match[2])
    )):
        raise PanelError(HTTP.NOT_FOUND, "Метод API не найден")
    data = get_body()
    identity = uuid.uuid4().hex if creating else match[1]
    db.execute("BEGIN IMMEDIATE")
    if not creating:
        row = db.execute("SELECT * FROM feeds WHERE id=?", (identity,)).fetchone()
        if row is None:
            raise PanelError(HTTP.NOT_FOUND, "Подписка не найдена")
        if match[2]:
            db.execute("UPDATE feeds SET revoked=1 WHERE id=?", (identity,))
            return HTTP.OK, {"id": identity, "status": "revoked"}
        if feed_status(row, now) != "active":
            raise PanelError(HTTP.CONFLICT, "Создайте новую подписку вместо неактивной")
    name = text(data.get("name"), "Название подписки", 80)
    expiry = day(data.get("expiry"))
    selected = data.get("config_ids")
    rows = feed_profiles(db, selected)
    if len(rows) != len(selected):
        bad("Выбранный профиль не найден")
    payload = make_feed(name, expiry, (rows[key] for key in selected), now)
    if len(payload["configs"]) != len(selected):
        bad("Выбранный профиль истёк или приостановлен")
    if len(json.dumps(payload, ensure_ascii=False).encode()) > 2 * 1024 ** 2:
        bad("Клиент принимает до 2 МиБ. Выберите меньше профилей")
    response = {"id": identity}
    if creating:
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode("ascii")).hexdigest()
        db.execute("INSERT INTO feeds(id, digest, name, expiry, created) VALUES (?, ?, ?, ?, ?)",
                   (identity, digest, name, expiry, now))
        response["path"] = "/config/feed/" + token  # Only this response contains the bearer URL.
        # The admin might be on an SSH tunnel. Never infer the public endpoint
        # from Host or X-Forwarded-Host: use only the operator's configured origin.
        try:
            origin = url.urlsplit(public_url)
            if (origin.scheme == "https" and origin.hostname and origin.username is None
                    and origin.password is None and not origin.query and not origin.fragment
                    and origin.path in ("", "/") and (origin.port is None or origin.port > 0)):
                response["url"] = url.urlunsplit(("https", origin.netloc, response["path"], "", ""))
        except ValueError:
            pass
    else:
        db.execute("UPDATE feeds SET name=?, expiry=? WHERE id=?", (name, expiry, identity))
        db.execute("DELETE FROM feed_members WHERE feed_id=?", (identity,))
    db.executemany("INSERT INTO feed_members(feed_id,config_id,position) VALUES (?,?,?)",
                   ((identity, key, i) for i, key in enumerate(selected)))
    return (HTTP.CREATED if creating else HTTP.OK), response


def read_feed(db, path):
    match = re.fullmatch(r"/config/feed/([A-Za-z0-9_-]{43})", path)
    digest = hashlib.sha256(match[1].encode("ascii")).hexdigest() if match else None
    now = int(NOW().timestamp())
    db.execute("BEGIN")  # Membership, revocation and payload come from one snapshot.
    row = db.execute("SELECT * FROM feeds WHERE digest=?", (digest,)).fetchone()
    if row is None or feed_status(row, now) != "active":
        raise PanelError(HTTP.NOT_FOUND, "Подписка недоступна")
    rows = db.execute("""SELECT c.*, q.reached AS paused FROM feed_members m
        JOIN configs c ON c.id=m.config_id LEFT JOIN traffic_quotas q ON q.config_id=c.id
        WHERE m.feed_id=? ORDER BY m.position""", (row["id"],))
    result = make_feed(row["name"], row["expiry"], rows, now)
    if not result["configs"]:
        raise PanelError(HTTP.GONE, "В подписке нет действующих профилей")
    if len(json.dumps(result, ensure_ascii=False).encode()) > 2 * 1024 ** 2:
        raise PanelError(HTTP.CONFLICT, "Подписка превышает лимит клиента")
    return result


def page(title, content):
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{html.escape(title)} — LaLune</title>
    <style>
    *{{box-sizing:border-box}} body{{margin:0;background:#10172b;color:#edf0fb;font:16px system-ui,sans-serif}}
    main{{max-width:620px;margin:9vh auto;padding:24px}}
    article{{padding:clamp(16px,5vw,36px);background:#19243e;border:1px solid #364565;border-radius:20px}}
    h1{{margin-top:0}} p,label{{color:#bec9e5}} img{{display:block;width:min(100%,320px);margin:24px auto;border-radius:8px}}
    textarea{{display:block;width:100%;margin:12px 0 24px;padding:12px;background:#10172b;color:#edf0fb;border:1px solid #364565;border-radius:8px;resize:vertical}}
    a{{display:inline-block;background:#c1d0ff;color:#15234d;padding:12px 18px;border-radius:10px;font-weight:650;text-decoration:none}}
    </style></head><body><main><article>{content}</article></main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        # Paths include subscription bearer secrets.
        pass

    def send(self, status, data, content_type="application/json", *, cookie=None):
        if content_type == "application/json" and not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        elif isinstance(data, str):
            data = data.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def json_body(self):
        if self.headers.get_content_type() != "application/json":
            raise PanelError(HTTP.UNSUPPORTED_MEDIA_TYPE, "Ожидается application/json")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                bad("Недопустимый размер запроса")
            data = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeError):
            bad("Некорректный JSON")
        if not isinstance(data, dict):
            bad("Ожидается JSON-объект")
        return data

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def session_value(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        return cookies["lalune_session"].value if "lalune_session" in cookies else ""

    def authenticated(self):
        token = self.headers.get("Authorization", "").encode()
        if hmac.compare_digest(token, self.server.authorization):
            return True
        value = self.session_value()
        with self.server.auth_lock:
            return self.server.sessions.get(value, 0) > time.monotonic()

    def login(self):
        if not self.server.login_hash:
            raise PanelError(HTTP.NOT_FOUND, "Вход по паролю не настроен")
        data = self.json_body()
        user = data.get("username")
        password = data.get("password")
        if not isinstance(user, str) or not isinstance(password, str) or len(password) > 256:
            bad("Укажите логин и пароль")
        now = time.monotonic()
        with self.server.auth_lock:
            self.server.attempts = [attempt for attempt in self.server.attempts if attempt > now - 60]
            if len(self.server.attempts) >= 12:
                raise PanelError(HTTP.TOO_MANY_REQUESTS, "Попробуйте войти через минуту")
            self.server.attempts.append(now)
        salt, wanted = self.server.login_hash.split(":", 1)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 310_000).hex()
        if user != "admin" or not hmac.compare_digest(digest, wanted):
            raise PanelError(HTTP.UNAUTHORIZED, "Неверный логин или пароль")
        duration = 8 * 60 * 60
        value = secrets.token_urlsafe(32)
        with self.server.auth_lock:
            self.server.sessions = {key: expiry for key, expiry in self.server.sessions.items() if expiry > now}
            if len(self.server.sessions) >= 64:
                self.server.sessions.pop(next(iter(self.server.sessions)))
            self.server.sessions[value] = now + duration
            self.server.attempts.clear()
        return self.send(HTTP.OK, {"ok": True}, cookie=f"lalune_session={value}; Path=/; Max-Age={duration}; HttpOnly; Secure; SameSite=Strict")

    def dispatch(self, method):
        path = url.urlsplit(self.path).path
        try:
            if path == "/health" and method == "GET":
                return self.send(HTTP.OK, {"status": "ok"})
            if path == "/api/auth/mode" and method == "GET":
                return self.send(HTTP.OK, {"password": bool(self.server.login_hash)})
            if path == "/api/auth/login" and method == "POST":
                return self.login()
            if path.startswith("/api/"):
                if not self.authenticated():
                    raise PanelError(HTTP.UNAUTHORIZED, "Войдите в панель")
                if path == "/api/auth/session" and method == "GET":
                    return self.send(HTTP.OK, {"ok": True})
                if path == "/api/auth/logout" and method == "POST":
                    self.json_body()
                    with self.server.auth_lock:
                        self.server.sessions.pop(self.session_value(), None)
                    return self.send(HTTP.OK, {"ok": True}, cookie="lalune_session=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict")
                with contextlib.closing(connect(self.server.database)) as db, db:
                    status, payload = self.api(db, path, method)
                return self.send(status, payload)
            if path.startswith("/config/feed/") and method == "GET":
                with contextlib.closing(connect(self.server.database)) as db:
                    payload = read_feed(db, path)
                return self.send(HTTP.OK, payload)
            if path.startswith("/config/") and method == "GET":
                return self.subscription(path)
            if method == "GET":
                root = self.server.web
                file = (root / path.lstrip("/")).resolve() if path != "/" else root / "index.html"
                if file.is_relative_to(root) and file.is_file():
                    content_type = {".js": "text/javascript", ".wasm": "application/wasm", ".webmanifest": "application/manifest+json"}.get(file.suffix)
                    return self.send(HTTP.OK, file.read_bytes(), content_type or mimetypes.guess_type(file)[0] or "application/octet-stream")
            raise PanelError(HTTP.NOT_FOUND, "Страница не найдена")
        except PanelError as error:
            if path.startswith("/config/") and not path.startswith("/config/feed/"):
                return self.send(error.status, page("Подписка", "<h1>" + html.escape(str(error)) + "</h1>"), "text/html; charset=utf-8")
            return self.send(error.status, {"error": str(error)})
        except sqlite3.IntegrityError:
            return self.send(HTTP.CONFLICT, {"error": "Группа уже существует или была удалена"})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as error:
            print("Panel request failed:", type(error).__name__, flush=True)
            return self.send(HTTP.INTERNAL_SERVER_ERROR, {"error": "Внутренняя ошибка панели"})

    def api(self, db, path, method):
        if path == "/api/subscriptions" or path.startswith("/api/subscriptions/"):
            return feed_api(db, path, method, self.json_body, self.server.public_url)
        if path == "/api/metrics" and method == "GET":
            return HTTP.OK, self.server.host.metrics()
        if path == "/api/logs" and method == "GET":
            return HTTP.OK, {"text": self.server.host.logs()}
        if path == "/api/terminal" and method == "GET":
            return HTTP.OK, {"url": self.server.terminal_url}
        if path == "/api/online" and method == "GET":
            active = {}
            for protocol in ("RoVS", "CSQTTR"):
                configured = setting(db, protocol)
                if configured:
                    try:
                        clients = upstream(configured, "/api/clients", method="GET", expect_list=True, timeout=3)
                        if isinstance(clients, list) and all(isinstance(item, dict) and type(item.get("active_sessions")) is int for item in clients):
                            active[protocol] = sum(item["active_sessions"] > 0 for item in clients)
                        else:
                            active[protocol] = None
                    except PanelError:
                        active[protocol] = None
            return HTTP.OK, {"active": active}
        if path == "/api/provider-presets" and method == "GET":
            rows = db.execute("SELECT id, protocol, label FROM provider_presets ORDER BY label").fetchall()
            return HTTP.OK, {"presets": [dict(row) for row in rows]}
        if path == "/api/host/swap" and method == "POST":
            size = self.json_body().get("gib")
            if type(size) is not int or size not in (1, 2, 4, 8, 16):
                bad("Выберите объём 1, 2, 4, 8 или 16 ГиБ")
            try:
                return HTTP.OK, self.server.host.action("swap", str(size))
            except (ValueError, OSError) as error:
                bad(str(error))
        if path == "/api/host/bootstrap-status" and method == "GET":
            return HTTP.OK, self.server.host.public_bootstrap_status()
        if path.startswith("/api/host/bootstrap-settings/") and method == "PUT":
            return HTTP.OK, save_owner_settings(db, path.removeprefix("/api/host/bootstrap-settings/"), self.json_body())
        if path == "/api/host/install" and method == "GET":
            return HTTP.OK, self.server.host.core_status()
        if path == "/api/host/install" and method == "POST":
            body = self.json_body()
            protocol = body.get("protocol")
            if protocol != "all" and protocol not in INSTALLABLE_CORES:
                bad("Для этого ядра штатная автоматическая установка пока недоступна")
            mode = body.get("mode", "install")
            if mode not in ("install", "bootstrap"):
                bad("Недопустимый режим установки")
            host = body.get("host", "")
            if not isinstance(host, str):
                bad("IPv4 VPS должен быть строкой")
            host = host.strip()
            explicit_host = bool(host)
            try:
                if not host:
                    name = url.urlsplit(self.server.public_url).hostname
                    if not name:
                        raise ValueError()
                    host = socket.gethostbyname(name)
                host = str(ipaddress.IPv4Address(host))
            except (ValueError, OSError, TypeError):
                if mode != "bootstrap" or explicit_host:
                    bad("Не удалось определить IPv4 VPS. Укажите адрес вручную.")
                host = ""
            protocols = INSTALLABLE_CORES if protocol == "all" else (protocol,)
            bootstrap = None
            if mode == "bootstrap":
                if protocol == "all":
                    protocols = (*protocols, *MANUAL_CORES)
                bootstrap = lambda name, addr: assess_bootstrap(self.server.database, name, addr)
            try:
                self.server.host.start_cores(
                    protocols, host,
                    lambda name, config: configure_installed_core(self.server.database, name, config,
                                                                   preserve_existing=(mode == "bootstrap")),
                    bootstrap=bootstrap,
                )
            except ValueError as error:
                bad(str(error))
            return HTTP.ACCEPTED, self.server.host.core_status()
        if path == "/api/configs" and method == "GET":
            rows = db.execute("""SELECT configs.*, traffic_quotas.bytes AS quota_bytes,
                traffic_quotas.reached AS quota_reached FROM configs
                LEFT JOIN traffic_quotas ON config_id=id ORDER BY created DESC, id""").fetchall()
            return HTTP.OK, {"configs": [public_config(row) for row in rows]}
        if path == "/api/groups" and method == "GET":
            rows = db.execute("SELECT * FROM groups ORDER BY name").fetchall()
            return HTTP.OK, {"groups": [dict(row) for row in rows]}
        if path == "/api/groups" and method == "POST":
            name = text(self.json_body().get("name"), "Имя группы", 80)
            identity = uuid.uuid4().hex
            db.execute("INSERT INTO groups VALUES (?,?)", (identity, name))
            return HTTP.CREATED, {"id": identity, "name": name}
        if path == "/api/settings" and method == "GET":
            return HTTP.OK, {
                protocol: {k: ("" if k in SECRET_FIELDS else v) for k, v in setting(db, protocol).items()}
                for protocol in (*PROTOCOLS, "MRTT")
            }
        if path.startswith("/api/settings/") and method == "PUT":
            protocol = path.rsplit("/", 1)[-1]
            current = setting(db, protocol)
            data = self.json_body()
            if protocol == "ToTS" and "providerPatch" in data:
                data["providerData"] = current.get("providerData", {})
            clean = normalized_settings(protocol, data, current)
            db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (protocol, json.dumps(clean)))
            return HTTP.OK, {"status": "saved"}
        if method == "PUT" and re.fullmatch(r"/api/configs/[A-Za-z0-9_-]{32}", path):
            identity = path.rsplit("/", 1)[-1]
            body = self.json_body()
            name, group = client_fields(db, body)
            if db.execute("UPDATE configs SET name=?, group_id=? WHERE id=?", (name, group, identity)).rowcount == 0:
                raise PanelError(HTTP.NOT_FOUND, "Клиент не найден")
            return HTTP.OK, public_config(db.execute("SELECT * FROM configs WHERE id=?", (identity,)).fetchone())
        if path == "/api/configs" and method == "POST":
            body = self.json_body()
            name, group = client_fields(db, body)
            protocol = body.get("protocol")
            if protocol not in PROTOCOLS:
                bad("Выберите протокол")
            if "days" in body:
                days = body["days"]
                if type(days) is not int or not 0 <= days <= 3650:
                    bad("Срок должен быть от 0 до 3650 дней")
                expiry = int(NOW().timestamp()) + days * 86400 if days else 0
            else:
                expiry = day(body.get("expiry"))
            traffic = body.get("traffic_gib", 0)
            if type(traffic) is not int or not 0 <= traffic <= 102400:
                bad("Лимит трафика должен быть целым числом от 0 до 102400 ГиБ")
            if traffic and protocol != "RoVS":
                bad("Лимит трафика сейчас поддерживается для RoVS")
            settings = setting(db, protocol)
            if not settings:
                raise PanelError(HTTP.CONFLICT, "Сначала настройте сервер этого протокола")
            identity = secrets.token_urlsafe(24)
            settings = provider_settings(db, protocol, settings, body)
            link, upstream_id, upstream_expiry = provision(protocol, settings, name, expiry)
            db.execute("INSERT INTO configs VALUES (?,?,?,?,?,?,?,?,?)", (
                identity, name, protocol, group, expiry, link, upstream_id, upstream_expiry, int(NOW().timestamp())
            ))
            if traffic:
                db.execute("INSERT INTO traffic_quotas(config_id, bytes) VALUES (?,?)", (identity, traffic * 1024 ** 3))
            self.server.host.log(f"Создан профиль {protocol}")
            return HTTP.CREATED, public_config(db.execute("SELECT * FROM configs WHERE id=?", (identity,)).fetchone())
        raise PanelError(HTTP.NOT_FOUND, "Метод API не найден")

    def subscription(self, path):
        match = re.fullmatch(r"/config/([A-Za-z0-9_-]{32})(/qr\.svg)?", path)
        if not match:
            raise PanelError(HTTP.NOT_FOUND, "Подписка не найдена")
        identity, qr = match.groups()
        with contextlib.closing(connect(self.server.database)) as db:
            row = db.execute("SELECT * FROM configs WHERE id=?", (identity,)).fetchone()
        if row is None:
            raise PanelError(HTTP.NOT_FOUND, "Подписка не найдена")
        expiry = row["expiry"]
        source_expiry = row["upstream_expiry"]
        if (expiry and expiry <= NOW().timestamp()) or (
            source_expiry and dt.datetime.fromisoformat(source_expiry.replace("Z", "+00:00")) <= NOW()
        ):
            raise PanelError(HTTP.GONE, "Срок действия конфигурации истёк")
        data = public_config(row)
        if qr:
            import qrcode
            from qrcode.image.svg import SvgPathFillImage
            result = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, box_size=8)
            result.add_data(data["link"])
            try:
                result.make(fit=True)
            except qrcode.exceptions.DataOverflowError:
                result.clear()
                origin = self.server.public_url
                if not origin:
                    raise PanelError(HTTP.UNPROCESSABLE_ENTITY, "Конфиг слишком большой для QR")
                result.add_data(origin + data["subscription"])
                result.make(fit=True)
            image = result.make_image(image_factory=SvgPathFillImage)
            out = io.BytesIO()
            image.save(out)
            return self.send(HTTP.OK, out.getvalue(), "image/svg+xml")
        title, protocol, link, deep = (html.escape(value, quote=True) for value in (data["name"], data["protocol"], data["link"], data["import"]))
        expiration = (dt.datetime.fromtimestamp(expiry - 1, dt.timezone.utc).strftime("%d.%m.%Y") if expiry else "бессрочно")
        return self.send(HTTP.OK, page(data["name"], f"""
        <h1>{title}</h1><p>{protocol} · {expiration}</p>
        <img src="{data["subscription"]}/qr.svg" alt="QR-код подключения" style="background:white">
        <label for="profile">Конфиг для подключения</label>
        <textarea id="profile" readonly rows="4" spellcheck="false">{link}</textarea>
        <a href="{deep}">Импортировать в LaLune</a>
        """), "text/html; charset=utf-8")


class IPv6PanelServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def create_server(address, database, web, token, public_url=""):
    initialize(database)
    http_type = IPv6PanelServer if ":" in address[0] else ThreadingHTTPServer
    server = http_type(address, Handler)
    server.authorization = ("Bearer " + token).encode()
    login_hash = os.getenv("PANEL_LOGIN_HASH", "")
    server.login_hash = login_hash if re.fullmatch(r"[0-9a-f]{32}:[0-9a-f]{64}", login_hash) else ""
    server.auth_lock = threading.Lock()
    server.sessions = {}
    server.attempts = []
    server.database = database
    server.web = Path(web).resolve()
    server.public_url = public_url.rstrip("/")
    server.host = HostInfo(Path(database).resolve().parent)
    terminal = url.urlsplit(os.getenv("PANEL_TERMINAL_URL", ""))
    server.terminal_url = terminal.geturl() if terminal.scheme == "https" and terminal.hostname and not terminal.username else ""
    return server


def check_peer_loopback_family(bind, port):
    family, host = ((socket.AF_INET6, "::1") if bind == "127.0.0.1" else (socket.AF_INET, "127.0.0.1"))
    try:
        with socket.socket(family, socket.SOCK_STREAM) as peer:
            if family == socket.AF_INET6:
                peer.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            peer.bind((host, port))
    except OSError as err:
        if family != socket.AF_INET6 or err.errno not in (
                errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL, errno.EPROTONOSUPPORT):
            raise


def bind_panel(bind, explicit_port, automatic, database, web, token, public_url="", *, preferred=8080):
    def pinned(port, check_other_family=False):
        result = create_server((bind, port), database, web, token, public_url)
        if check_other_family:
            try:
                check_peer_loopback_family(bind, result.server_port)
            except Exception:
                result.server_close()
                raise
        return result

    # Manual/container deployments and already-pinned ports never silently move.
    if explicit_port or not automatic:
        port = int(explicit_port) if explicit_port else preferred
        if not 1 <= port <= 65535:
            raise ValueError("Недопустимый порт панели")
        return pinned(port, automatic and bind in ("127.0.0.1", "::1"))
    if bind not in ("127.0.0.1", "::1"):
        raise ValueError("Автоподбор поддерживается только на loopback")
    initialize(database)
    with contextlib.closing(connect(database)) as db:
        row = db.execute("SELECT port FROM first_bind WHERE id=1").fetchone()
    if row:
        # Even if the installer stopped before recording PANEL_PORT, the first
        # listener's actual port remains pinned on subsequent process restarts.
        return pinned(row["port"], True)
    for candidate in (preferred, *([0] * 16)):
        server = None
        try:
            # This is the actual listening socket; do not close it and rebind a
            # previously guessed port. Fallback uses a kernel-assigned port.
            server = create_server((bind, candidate), database, web, token, public_url)
            actual = server.server_port
            check_peer_loopback_family(bind, actual)
            with contextlib.closing(connect(database)) as db, db:
                if db.execute("INSERT INTO first_bind VALUES (1,?) ON CONFLICT(id) DO NOTHING",
                              (actual,)).rowcount != 1:
                    raise RuntimeError("Другая копия панели уже выбрала порт")
            return server
        except Exception as err:
            if server is not None:
                server.server_close()
            if isinstance(err, OSError) and err.errno == errno.EADDRINUSE:
                continue
            raise
    raise OSError(errno.EADDRINUSE, "Нет свободного локального порта панели")


def systemd_ready(port):
    target = os.environ.get("NOTIFY_SOCKET")
    if target:
        address = (chr(0) + target[1:]) if target.startswith("@") else target
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
            sender.connect(address)
            sender.sendall(f"READY=1\nSTATUS=LaLuneHTTP {port}".encode("ascii"))


if __name__ == "__main__":
    os.umask(0o077)
    token = os.environ.get("PANEL_TOKEN", "")
    if len(token) < 24:
        raise SystemExit("PANEL_TOKEN must be at least 24 characters")
    server = bind_panel(os.environ.get("PANEL_BIND", "0.0.0.0"), os.environ.get("PANEL_PORT"),
                        os.environ.get("PANEL_PORT_AUTO") == "1", os.environ.get("PANEL_DATABASE", "/data/panel.sqlite3"),
                        os.environ.get("PANEL_WEB", "/app/web"), token, os.environ.get("PANEL_PUBLIC_URL", ""))
    start_quota_monitor(server)
    systemd_ready(server.server_port)
    server.serve_forever()
