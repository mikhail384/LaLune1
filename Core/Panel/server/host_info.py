"""Local Linux telemetry and tightly scoped administration for LaLune Panel."""

import json
import logging
import os
import re
from collections import deque
from pathlib import Path
import shutil
import subprocess
import threading
import time

import psutil


# Only these root-helper diagnostics are intended for the API. Do not copy
# arbitrary stderr: other helpers/libraries may include credentials there.
INSTALL_DIAGNOSTICS = frozenset({
    "Другое ядро уже устанавливается",
    "MRTT доступен для AMD64 и ARM64.",
    "Для MRTT нужен доступный /dev/net/tun.",
    "Для MRTT нужны пакеты iproute2 и iptables.",
    "Интерфейс mrttraw0 уже занят другой установкой MRTT.",
    "MRTT уже установлен отдельной службой. Сохраняем её и её конфигурацию.",
    "У управляемого MRTT отсутствует файл учётных данных.",
    "Не найден свободный порт для MRTT",
    "MRTT не подтвердил запуск локального API.",
})


# System units known to the bundled installers. For MRTT the second unit
# is an independently managed installation and must not be overwritten.
LOCAL_UNITS = {"RoVS": ("rovs.service", "rovs25.service"),
               "ToTS": ("tots-server.service",),
               "MRTT": ("lalune-mrtt.service", "mrtt.service")}
LOCAL_MARKERS = {"RoVS": ("/etc/rovs", "/etc/rovs25"),
                 "ToTS": ("/etc/tots",),
                 "MRTT": ("/var/lib/lalune-mrtt", "/opt/lalune-mrtt")}


def local_marker_state(protocol):
    # lstat known package paths only; do not follow links or inspect contents.
    for path in LOCAL_MARKERS[protocol]:
        try:
            os.lstat(path)
        except FileNotFoundError:
            continue
        except OSError:
            return "unknown"
        return "present"
    return "absent"


MANUAL_CORES = ("CSQTTR", "Jorey", "CSQTT", "qWDTT", "MDTT", "Soar")
MANUAL_NOTES = {
    "CSQTTR": "Укажите адрес API и реквизиты существующей службы.",
    "Jorey": "Укажите существующий API, токен, адреса и доверенный сертификат.",
    "CSQTT": "Нет комплектного установщика для этой версии CSQTT.",
    "qWDTT": "В панели нет комплектного установщика для WDTToR / WDTT.",
    "MDTT": "Отдельного штатного серверного установщика MDTT в комплекте нет.",
    "Soar": "Нужны служба администратора и её параметры: зона, публичный ключ, резолверы.",
}


def local_unit_state(unit):
    """Read systemd metadata only: no sudo, network, discovery or service changes."""
    if not isinstance(unit, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@:-]{0,100}\.service", unit):
        return "unknown"
    try:
        proc = subprocess.run(
            ["/usr/bin/systemctl", "show", "--no-pager", "--property=LoadState,ActiveState", "--", unit],
            capture_output=True, text=True, timeout=3, check=False,
        )
        fields = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unknown"
    load, active = fields.get("LoadState"), fields.get("ActiveState")
    if load == "not-found" and active == "inactive" and proc.returncode in (0, 4):
        return "absent"
    if proc.returncode == 0 and load == "loaded":
        return "active" if active == "active" else "present"
    return "unknown"


def core_port_capacity(protocol):
    # Read-only *negative* preflight. Existing wrappers, not the panel, choose and
    # bind their own ports. Do not reserve them, modify a service or log sockets.
    tcp, udp = set(), set()
    for name in ("tcp", "tcp6", "udp", "udp6"):
        try:
            with open("/proc/net/" + name, encoding="ascii") as table:
                next(table)
                for line in table:
                    columns = line.split()
                    if name.startswith("udp") or columns[3] == "0A":  # TCP LISTEN
                        port = int(columns[1].rsplit(":", 1)[1], 16)
                        (tcp if name.startswith("tcp") else udp).add(port)
        except FileNotFoundError:
            if name.endswith("6"):
                continue  # kernel without IPv6
            return "unknown"
        except (OSError, ValueError, UnicodeError, IndexError, StopIteration):
            return "unknown"
    if protocol == "RoVS":
        enough = any(p not in udp and p+2 not in tcp for p in (46000, *range(46100, 46297, 4)))
    elif protocol == "ToTS":
        rtc = next((p for p in range(7800, 7850) if p not in tcp and p not in udp), None)
        enough = (rtc is not None and any(p not in tcp for p in range(9080, 9130)) and
                  any(p != rtc and p not in tcp and p not in udp for p in range(7801, 7851)))
    elif protocol == "MRTT":
        enough = (any(p not in tcp and p not in udp for p in range(56000, 56050)) and
                  any(p not in tcp for p in range(56100, 56150)))
    else:
        return "unknown"
    return "available" if enough else "conflict"


def bootstrap_decision(protocol, has_settings, host):
    """Return display-only state, or None to permit the existing installer."""
    if protocol in MANUAL_NOTES:
        note = MANUAL_NOTES[protocol]
        observed = "not_checked"
        if protocol == "Soar":
            unit = os.environ.get("PANEL_SOAR_SYSTEMD_UNIT", "")
            observed = local_unit_state(unit) if unit else "not_specified"
            note = {
                "not_specified": "Локальная служба не указана. ",
                "active": "Указанная локальная служба активна; поток и параметры не проверены. ",
                "present": "Указанная служба установлена, но не активна. ",
                "absent": "Указанная служба не найдена. ",
                "unknown": "Не удалось проверить указанную службу. ",
            }[observed] + note
            # This is an operator declaration, not a DNS query or ownership proof.
            zone = os.environ.get("PANEL_SOAR_ZONE", "").rstrip(".")
            valid_zone = (0 < len(zone) <= 253 and "." in zone and all(
                re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                for label in zone.split(".")))
            note += (" Зона заявлена администратором; DNS не проверялся." if valid_zone else
                     " Допустимая зона не заявлена; DNS не проверялся.")
        elif protocol in ("CSQTTR", "Jorey") and has_settings == "credentials":
            return {"state": "retained", "service": observed, "management": "not_probed",
                    "note": "Сохранённые реквизиты не изменены; связь с API не проверялась."}
        return {"state": "needs_setup", "service": observed, "management": "not_probed", "note": note}
    units = LOCAL_UNITS.get(protocol)
    if units is None:
        return {"state": "needs_setup", "note": "Нет штатного установщика; никаких действий."}
    states = [local_unit_state(unit) for unit in units]
    if "unknown" in states or sum(state != "absent" for state in states) > 1:
        return {"state": "needs_setup", "service": "unknown", "management": "not_probed",
                "note": "Неоднозначное состояние systemd. Установщик не запускался."}
    if "active" in states or "present" in states:
        active = "active" in states
        return {"state": "retained" if active and has_settings == "credentials" else "needs_setup",
                "service": "active" if active else "present", "management": "not_probed",
                "note": ("Служба активна. " if active else "Служба установлена, но не активна. ")
                        + ("Настройки API сохранены, связь не проверялась." if has_settings == "credentials"
                           else "Проверьте реквизиты управления. Повторной установки не было.")}
    if has_settings != "absent":
        return {"state": "needs_setup", "service": "absent", "management": "not_probed",
                "note": "Есть прежние настройки. Новая служба не создана; проверьте прежний адрес."}
    if local_marker_state(protocol) != "absent":
        return {"state": "needs_setup", "service": "absent", "management": "not_probed",
                "note": "Прежняя установка найдена либо недоступна для проверки. Файлы не изменены."}
    if not host:
        return {"state": "needs_setup", "service": "absent",
                "note": "Не указан IPv4 VPS. После его выбора повторите проверку."}
    ports = core_port_capacity(protocol)
    if ports != "available":
        return {"state": "needs_setup", "service": "absent", "management": "not_probed",
                "note": ("Штатный диапазон портов занят; чужие службы не изменены." if ports == "conflict"
                         else "Не удалось проверить локальные порты; установщик не запускался.")}
    return None


class HostInfo:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.process = psutil.Process()
        self.process.cpu_percent()
        self.previous_cpu = _cpu_sample()
        self.lock = threading.Lock()
        self.previous = None
        self.messages = deque(maxlen=500)
        self.core_job = None
        self.admin = os.getenv("PANEL_HOST_CONTROL") == "1"

    def metrics(self):
        with self.lock:
            memory = psutil.virtual_memory()
            swap = psutil.swap_memory()
            idle, total = _cpu_sample()
            previous_idle, previous_total = self.previous_cpu
            self.previous_cpu = idle, total
            cpu_interval = total - previous_total
            cpu = (max(0.0, min(100.0, 100 * (1 - (idle - previous_idle) / cpu_interval)))
                   if cpu_interval > 0 else None)
            disk = shutil.disk_usage(self.data_dir)
            interface = _default_interface()
            counters = psutil.net_io_counters(pernic=True).get(interface)
            rx = counters.bytes_recv if counters else None
            tx = counters.bytes_sent if counters else None
            now = time.monotonic()
            rx_rate = tx_rate = None
            if counters and self.previous is not None:
                before, old_interface, old_rx, old_tx = self.previous
                if interface == old_interface and now > before and rx >= old_rx and tx >= old_tx:
                    rx_rate, tx_rate = (rx - old_rx) / (now - before), (tx - old_tx) / (now - before)
            self.previous = (now, interface, rx, tx) if counters else None
            return {
                "scope": "host" if self.admin else "environment",
                "cpu": cpu,
                "process_cpu": self.process.cpu_percent(),
                "process_memory": self.process.memory_info().rss,
                "memory": {"total": memory.total, "used": memory.total - memory.available},
                "disk": {"total": disk.total, "used": disk.used},
                "swap": {"total": swap.total, "used": swap.used},
                "network": {"interface": interface, "rx": rx, "tx": tx,
                            "rx_rate": rx_rate, "tx_rate": tx_rate},
                "can_create_swap": self.admin and swap.total == 0,
                "can_install": self.admin,
            }

    def log(self, message):
        with self.lock:
            self.messages.append(time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()) + " " + message)
        logging.info("%s", message)

    def logs(self):
        if self.admin:
            try:
                return self.action("logs")["text"]
            except (KeyError, ValueError, OSError, subprocess.SubprocessError):
                pass
        with self.lock:
            return "\n".join(self.messages)

    def core_status(self):
        with self.lock:
            if self.core_job is None:
                return {"state": "idle", "items": []}
            return {**self.core_job, "items": [dict(item) for item in self.core_job["items"]]}

    def public_bootstrap_status(self):
        # Mobile SSH handoff must never serialize arbitrary helper results, notes,
        # addresses, credentials or exception strings to the installing client.
        job = self.core_status()
        if job.get("mode") != "bootstrap":
            return {"schema": 1, "mode": "bootstrap", "state": "idle", "items": []}
        states = {"queued", "running", "done", "partial", "error", "needs_setup", "unconfigured", "retained"}
        services = {"active", "present", "absent", "unknown", "not_checked", "not_specified"}
        items = []
        for raw in job["items"]:
            name = raw.get("protocol")
            if name not in (*LOCAL_UNITS, *MANUAL_CORES):
                continue
            state = raw.get("state")
            item = {"protocol": name, "state": state if state in states else "needs_setup"}
            if raw.get("service") in services:
                item["service"] = raw["service"]
            elif state in ("done", "unconfigured"):
                item["service"] = "not_checked"
            item["management"] = ("confirmed" if state == "done" and
                                  (raw.get("result") or {}).get("configured") is True else "not_probed")
            items.append(item)
        return {"schema": 1, "mode": "bootstrap", "state": job["state"] if job["state"] in states else "needs_setup",
                "items": items}

    def start_cores(self, protocols, host, configure=None, bootstrap=None):
        if not self.admin:
            raise ValueError("Требуется установка панели на Linux через systemd")
        with self.lock:
            if self.core_job and self.core_job["state"] == "running":
                raise ValueError("Установка ядер уже запущена")
            items = [{"protocol": protocol, "state": "queued"} for protocol in protocols]
            self.core_job = {"state": "running", "items": items,
                             "mode": "bootstrap" if bootstrap is not None else "install"}
        try:
            threading.Thread(target=self._install_cores, args=(items, host, configure, bootstrap), daemon=True).start()
        except RuntimeError as error:
            with self.lock:
                for item in items:
                    item.update(state="error", error="Не удалось запустить очередь")
                self.core_job["state"] = "error"
            raise ValueError("Не удалось запустить очередь") from error

    def _install_cores(self, items, host, configure=None, bootstrap=None):
        for item in items:
            protocol = item["protocol"]
            with self.lock:
                item["state"] = "running"
            if bootstrap is not None:
                try:
                    decision = bootstrap(protocol, host)
                except Exception:
                    decision = {"state": "needs_setup", "note": "Не удалось проверить локальное состояние. Изменений нет."}
                if decision is not None:
                    with self.lock:
                        item.update(decision)
                    continue
            self.log(f"Установка ядра {protocol}")
            try:
                reply = self.action("install", protocol.lower(), host)
                if (not isinstance(reply, dict) or reply.get("ok") is not True
                        or reply.get("protocol", protocol.lower()) != protocol.lower()):
                    raise ValueError("Некорректный результат установщика")
                # Only expose fields already used by the authenticated admin UI.
                # Never store the management object (including its token) in job history.
                result = {"ok": True, "protocol": protocol.lower()}
                if bootstrap is None:
                    # Preserve the legacy individual admin API. Bootstrap history
                    # must not contain any address, generated login or password.
                    for key in ("panel", "panel_path", "login", "password", "address", "connection_password"):
                        if isinstance(reply.get(key), str):
                            result[key] = reply[key]
                state = "done"
                if configure is not None:
                    try:
                        configure(protocol, reply.get("management"))
                    except Exception:
                        state = "unconfigured"
                        result["configuration_error"] = "API управления не подтвердил настройки"
                    else:
                        result["configured"] = True
                update = {"state": state, "result": result}
            except subprocess.TimeoutExpired:
                update = {"state": "error", "error": "Истекло время ожидания установщика. Проверьте состояние службы."}
            except Exception as error:
                message = str(error)
                if message not in INSTALL_DIAGNOSTICS:
                    message = "Установщик не подтвердил успех. Проверьте системный журнал."
                update = {"state": "error", "error": message}
            with self.lock:
                item.update(update)
            self.log(f"Установка {protocol}: {update['state']}")
        with self.lock:
            states = {item["state"] for item in items}
            if states <= {"done", "retained"}:
                self.core_job["state"] = "done"
            elif states == {"error"}:
                self.core_job["state"] = "error"
            elif states <= {"done", "retained", "needs_setup"}:
                self.core_job["state"] = "needs_setup"
            else:
                self.core_job["state"] = "partial"

    def action(self, *args):
        if not self.admin:
            raise ValueError("Требуется установка панели на Linux через systemd")
        result = subprocess.run(
            ["/usr/bin/sudo", "-n", "/usr/local/libexec/lalune-panel-host", *args],
            capture_output=True, text=True, timeout=900, check=False,
        )
        if result.returncode:
            raise ValueError(result.stderr.strip()[-300:] or "Системная операция завершилась ошибкой")
        return json.loads(result.stdout)


def _default_interface():
    try:
        for row in Path("/proc/net/route").read_text().splitlines()[1:]:
            fields = row.split()
            if len(fields) > 3 and fields[1] == "00000000" and int(fields[3], 16) & 1:
                return fields[0]
    except (OSError, ValueError):
        pass
    return None


def _cpu_sample():
    times = psutil.cpu_times()._asdict()
    total = sum(value for key, value in times.items() if key not in ("guest", "guest_nice"))
    idle = times.get("idle", 0.0) + times.get("iowait", 0.0)
    return idle, total
