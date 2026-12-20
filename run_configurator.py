#!/usr/bin/env python3
"""Local web configurator for the C64-to-Telegram bridge."""

from __future__ import annotations

import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import webbrowser
import getpass
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

try:
    import psutil
except ImportError:
    psutil = None

ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"
C64_DIR = ROOT / "c64"
RUNTIME_DIR = ROOT / "runtime"
BUILD_DIR = RUNTIME_DIR / "build"
SETTINGS_FILE = RUNTIME_DIR / "bridge_settings.py"
PRG_FILE = BUILD_DIR / "tg_telegram_bridge.prg"
SOURCE_TEMPLATE = C64_DIR / "tg_msg_loop.template.s"
CHARSET_FILE = C64_DIR / "chars.bin"
BRIDGE_SCRIPT = ROOT / "bridge.py"
PORT = 25232
WEB_PORT = 8765

bridge_process: subprocess.Popen[str] | None = None
bridge_lock = threading.RLock()
log_lock = threading.RLock()
bridge_logs: deque[str] = deque(maxlen=150)
c64_connected = False


def operating_system_name() -> str:
    name = platform.system()
    return {"Darwin": "macOS", "Windows": "Windows", "Linux": "Linux"}.get(name, name or "Unknown")


def get_interfaces() -> list[dict[str, str]]:
    if psutil is None:
        return []
    try:
        stats = psutil.net_if_stats()
    except (AttributeError, NotImplementedError, OSError):
        stats = {}
    found: list[dict[str, str]] = []
    for interface, addresses in psutil.net_if_addrs().items():
        status = stats.get(interface)
        if status is not None and not status.isup:
            continue
        for address in addresses:
            if address.family != socket.AF_INET:
                continue
            try:
                parsed = ipaddress.ip_address(address.address)
            except ValueError:
                continue
            if parsed.is_loopback or parsed.is_link_local:
                continue
            found.append(
                {
                    "interface": interface,
                    "ip": str(parsed),
                    "netmask": address.netmask or "",
                    "label": f"{interface} — {parsed}",
                }
            )
    found.sort(key=lambda item: (item["interface"].casefold(), item["ip"]))
    return found


def tool_paths() -> dict[str, str | None]:
    return {"ca65": shutil.which("ca65"), "ld65": shutil.which("ld65")}


def get_port_listener_processes() -> list[dict[str, object]]:
    listeners: dict[int, str] = {}
    if platform.system() == "Darwin":
        lsof = shutil.which("lsof")
        if lsof:
            result = subprocess.run(
                [lsof, "-nP", "-t", f"-iTCP:{PORT}", "-sTCP:LISTEN"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            for value in result.stdout.splitlines():
                try:
                    listeners[int(value.strip())] = "*"
                except ValueError:
                    continue

    if psutil is not None:
        try:
            connections = psutil.net_connections(kind="tcp")
        except (psutil.AccessDenied, NotImplementedError, OSError):
            connections = []
        for connection in connections:
            local = connection.laddr
            if connection.status == psutil.CONN_LISTEN and local and local.port == PORT and connection.pid:
                listeners[int(connection.pid)] = str(local.ip)

    current_user = getpass.getuser().casefold()
    result_list: list[dict[str, object]] = []
    for pid, listen_ip in sorted(listeners.items()):
        info: dict[str, object] = {
            "pid": pid,
            "name": "Unknown process",
            "details": "",
            "listen_ip": listen_ip,
            "process_started": 0.0,
            "can_stop": False,
        }
        if psutil is not None:
            try:
                process = psutil.Process(pid)
                username = process.username()
                if os.name == "nt":
                    owned = username.casefold().split("\\")[-1] == current_user
                else:
                    owned = process.uids().real == os.getuid()
                info.update(
                    {
                        "name": process.name(),
                        "process_started": process.create_time(),
                        "can_stop": owned and pid != os.getpid(),
                    }
                )
                try:
                    command_line = process.cmdline()
                    script_name = next(
                        (
                            Path(argument).name
                            for argument in command_line[1:]
                            if argument.casefold().endswith((".py", ".js", ".sh", ".exe"))
                        ),
                        "",
                    )
                    working_directory = process.cwd()
                    info["details"] = " · ".join(part for part in (script_name, working_directory) if part)
                except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                    info["details"] = "Process details unavailable"
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                pass
        result_list.append(info)
    return result_list


def stop_port_listener(pid: int, process_started: float) -> tuple[bool, str]:
    if psutil is None:
        return False, "Process control is unavailable because psutil is not installed."
    matching = next((item for item in get_port_listener_processes() if item["pid"] == pid), None)
    if matching is None:
        return False, f"Process {pid} is no longer listening on TCP port {PORT}."
    if not matching["can_stop"]:
        return False, "The process belongs to another account or cannot be stopped by this user."
    try:
        process = psutil.Process(pid)
        if abs(process.create_time() - process_started) > 0.01:
            return False, "That process has changed. Refresh the page and inspect the current listener."
        process.terminate()
        try:
            process.wait(timeout=5)
        except psutil.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    except psutil.NoSuchProcess:
        pass
    except (psutil.AccessDenied, psutil.TimeoutExpired, OSError) as error:
        return False, f"Could not stop process {pid}: {error}"
    return True, f"Stopped {matching['name']} (PID {pid}), which was using TCP port {PORT}."


def save_settings(ip: str, token: str, chat_id: str, hardware: str) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    contents = "\n".join(
        [
            "# Generated by the local web configurator. Do not commit this file.",
            'LISTEN_HOST = "0.0.0.0"',
            f"HARDWARE = {json.dumps(hardware)}",
            f"PRG_TARGET_IP = {json.dumps(ip)}",
            f"PORT = {PORT}",
            f"TG_TOKEN = {json.dumps(token)}",
            f"TG_CHAT_ID = {json.dumps(chat_id)}",
            "",
        ]
    )
    SETTINGS_FILE.write_text(contents, encoding="utf-8")
    if os.name != "nt":
        SETTINGS_FILE.chmod(0o600)


def build_prg(ip: str, hardware: str = "nodemcu") -> tuple[bool, str]:
    if hardware not in {"nodemcu", "swiftlink"}:
        return False, "Choose either the NodeMCU or VICE SwiftLink build."
    tools = tool_paths()
    if not tools["ca65"] or not tools["ld65"]:
        missing = [name for name, path in tools.items() if not path]
        return False, f"Could not find {', '.join(missing)} on PATH. Install CC65, then restart this app."
    if not SOURCE_TEMPLATE.is_file():
        return False, "The C64 assembly template is missing from the package."
    if not CHARSET_FILE.is_file():
        return False, "The C64 character set chars.bin is missing from the package's c64 folder."

    charset = CHARSET_FILE.read_bytes()
    if len(charset) != 514 or charset[:2] != b"\x00\x38":
        return False, "chars.bin must contain the 514-byte 64-character C64 charset with its $3800 header."

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    generated_source = BUILD_DIR / "tg_msg_loop.s"
    main_object = BUILD_DIR / "tg_msg_loop.o"
    driver_object = BUILD_DIR / "rs232_up9600.o"
    charset_include = BUILD_DIR / "chars_8x8.inc"
    target_ip = ip if hardware == "nodemcu" else "127.0.0.1"
    host = f"{target_ip}:{PORT}"
    source = SOURCE_TEMPLATE.read_text(encoding="utf-8")
    if "__BRIDGE_HOST__" not in source:
        return False, "The assembly template is missing its bridge host placeholder."
    generated_source.write_text(source.replace("__BRIDGE_HOST__", host), encoding="utf-8")
    charset_bytes = charset[2:]
    charset_include.write_text(
        "; User-provided 64-glyph C64 character set, loaded at $2000 for character mode.\n"
        + "\n".join(
            ".byte " + ", ".join(f"${byte:02x}" for byte in charset_bytes[offset : offset + 16])
            for offset in range(0, len(charset_bytes), 16)
        )
        + "\n",
        encoding="ascii",
    )

    assemble_main = [tools["ca65"], "-I", str(C64_DIR), "-I", str(BUILD_DIR)]
    if hardware == "swiftlink":
        assemble_main.extend(["-D", "SWIFTLINK=1"])
    assemble_main.extend(["-o", str(main_object), str(generated_source)])
    commands = [assemble_main]
    if hardware == "nodemcu":
        commands.append([tools["ca65"], "-I", str(C64_DIR), "-o", str(driver_object), str(C64_DIR / "rs232_up9600.s")])
    commands.append([
            tools["ld65"],
            "-C",
            str(C64_DIR / "tg.cfg"),
            "-o",
            str(PRG_FILE),
            str(main_object),
            *([str(driver_object)] if hardware == "nodemcu" else []),
        ])
    for command in commands:
        result = subprocess.run(
            command,
            cwd=C64_DIR,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode:
            output = (result.stdout + result.stderr).strip()
            return False, output[-3000:] or f"Build command failed with exit code {result.returncode}."
    label = "NodeMCU UP9600" if hardware == "nodemcu" else "VICE SwiftLink"
    return True, f"Built runtime/build/{PRG_FILE.name} for {label} at {host}."


def stop_bridge() -> tuple[bool, str]:
    global bridge_process, c64_connected
    with bridge_lock:
        process = bridge_process
        if process is None or process.poll() is not None:
            bridge_process = None
            c64_connected = False
            with log_lock:
                if bridge_logs and not bridge_logs[-1].startswith("[STOPPED]"):
                    bridge_logs.append("[STOPPED] Bridge is not running.")
            return True, "The bridge is already stopped."
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    with bridge_lock:
        bridge_process = None
        c64_connected = False
    with log_lock:
        bridge_logs.append("[STOPPED] Bridge stopped by user.")
    return True, "The bridge has stopped."


def read_bridge_output(process: subprocess.Popen[str]) -> None:
    global c64_connected, bridge_process
    stream = process.stdout
    if stream is None:
        return
    for line in stream:
        clean = line.rstrip()
        if not clean:
            continue
        with log_lock:
            bridge_logs.append(clean)
        with bridge_lock:
            if clean.startswith("[C64] Connected"):
                c64_connected = True
            elif clean.startswith("[C64] Disconnected"):
                c64_connected = False
    with bridge_lock:
        if bridge_process is process and process.poll() is not None:
            c64_connected = False


def start_bridge() -> tuple[bool, str]:
    global bridge_process, c64_connected
    with bridge_lock:
        if bridge_process is not None and bridge_process.poll() is None:
            return True, "The bridge is already running."
        if not SETTINGS_FILE.is_file() or not PRG_FILE.is_file():
            return False, "Configure Telegram and build the PRG before starting the bridge."
        conflicts = get_port_listener_processes()
        if conflicts:
            first = conflicts[0]
            return False, f"TCP port {PORT} is occupied by {first['name']} (PID {first['pid']}). Stop that listener first."
        with log_lock:
            bridge_logs.clear()
        c64_connected = False
        command = [sys.executable, "-u", str(BRIDGE_SCRIPT), "--settings", str(SETTINGS_FILE)]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            bridge_process = subprocess.Popen(
                command,
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
        except OSError as error:
            bridge_process = None
            return False, f"Could not start the bridge helper: {error}"
        process = bridge_process
    threading.Thread(target=read_bridge_output, args=(process,), daemon=True).start()
    return True, "Bridge helper starting."


def current_state() -> dict[str, object]:
    with bridge_lock:
        process = bridge_process
        running = process is not None and process.poll() is None
        pid = process.pid if running and process is not None else None
        connected = c64_connected
    with log_lock:
        logs = list(bridge_logs)
    configured_ip = read_configured_ip()
    hardware = read_configured_hardware()
    target_ip = configured_ip if hardware == "nodemcu" else "127.0.0.1"
    return {
        "configured": SETTINGS_FILE.is_file(),
        "prg_exists": PRG_FILE.is_file(),
        "prg_name": PRG_FILE.name if PRG_FILE.is_file() else "",
        "prg_path": "runtime/build/tg_telegram_bridge.prg" if PRG_FILE.is_file() else "",
        "configured_ip": configured_ip,
        "hardware": hardware,
        "prg_target_address": f"{target_ip}:{PORT}" if SETTINGS_FILE.is_file() else "",
        "listen_address": read_listen_address() if running else "",
        "bridge_running": running,
        "bridge_pid": pid,
        "c64_connected": connected,
        "logs": logs,
        "port_conflicts": [] if running else get_port_listener_processes(),
        "port": PORT,
        "platform": operating_system_name(),
    }


def read_listen_address() -> str:
    if not SETTINGS_FILE.is_file():
        return ""
    try:
        namespace: dict[str, object] = {}
        exec(compile(SETTINGS_FILE.read_text(encoding="utf-8"), str(SETTINGS_FILE), "exec"), namespace)
        listen_host = namespace.get("LISTEN_HOST", "0.0.0.0")
        return f"{listen_host}:{namespace.get('PORT', PORT)}"
    except (OSError, SyntaxError):
        return ""


def read_configured_ip() -> str:
    if not SETTINGS_FILE.is_file():
        return ""
    try:
        namespace: dict[str, object] = {}
        exec(compile(SETTINGS_FILE.read_text(encoding="utf-8"), str(SETTINGS_FILE), "exec"), namespace)
        return str(namespace.get("PRG_TARGET_IP", namespace.get("LISTEN_IP", "")))
    except (OSError, SyntaxError):
        return ""


def read_configured_hardware() -> str:
    if not SETTINGS_FILE.is_file():
        return "nodemcu"
    try:
        namespace: dict[str, object] = {}
        exec(compile(SETTINGS_FILE.read_text(encoding="utf-8"), str(SETTINGS_FILE), "exec"), namespace)
        value = str(namespace.get("HARDWARE", "nodemcu"))
        return value if value in {"nodemcu", "swiftlink"} else "nodemcu"
    except (OSError, SyntaxError):
        return "nodemcu"


class ConfiguratorHandler(BaseHTTPRequestHandler):
    server_version = "C64TelegramBridge/1.0"

    def log_message(self, format_string: str, *args: object) -> None:
        return

    def send_json(self, status: int, body: dict[str, object]) -> None:
        encoded = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(encoded)

    def read_json(self) -> dict[str, object]:
        length = int(self.headers.get("Content-Length", "0"))
        if length > 16_384:
            raise ValueError("Request is too large.")
        value = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object.")
        return value

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/bootstrap":
            self.send_json(
                200,
                {
                    "platform": operating_system_name(),
                    "interfaces": get_interfaces(),
                    "network_error": "Install the package requirements to detect network interfaces." if psutil is None else "",
                    "tools": tool_paths(),
                    "port": PORT,
                },
            )
            return
        if path == "/api/state":
            self.send_json(200, current_state())
            return
        static_files = {
            "/": WEB_DIR / "index.html",
            "/index.html": WEB_DIR / "index.html",
            "/app.js": WEB_DIR / "app.js",
            "/styles.css": WEB_DIR / "styles.css",
        }
        file_path = static_files.get(path)
        if file_path is None or not file_path.is_file():
            self.send_error(404, "Not found")
            return
        content_type = "text/html; charset=utf-8" if file_path.suffix == ".html" else "text/javascript; charset=utf-8" if file_path.suffix == ".js" else "text/css; charset=utf-8"
        content = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            data = self.read_json()
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as error:
            self.send_json(400, {"ok": False, "error": f"Invalid request: {error}"})
            return

        if path == "/api/configure":
            self.configure(data)
        elif path == "/api/bridge/start":
            ok, message = start_bridge()
            self.send_json(200 if ok else 400, {"ok": ok, "message": message})
        elif path == "/api/bridge/stop":
            ok, message = stop_bridge()
            self.send_json(200 if ok else 500, {"ok": ok, "message": message})
        elif path == "/api/port/stop":
            try:
                pid = int(data.get("pid", 0))
                process_started = float(data.get("process_started", 0))
            except (TypeError, ValueError):
                self.send_json(400, {"ok": False, "error": "Invalid process identifier."})
                return
            ok, message = stop_port_listener(pid, process_started)
            self.send_json(200 if ok else 400, {"ok": ok, "message": message})
        else:
            self.send_json(404, {"ok": False, "error": "Not found."})

    def configure(self, data: dict[str, object]) -> None:
        hardware = str(data.get("hardware", "nodemcu")).strip().lower()
        ip = str(data.get("ip", "")).strip()
        token = str(data.get("token", "")).strip()
        chat_id = str(data.get("chat_id", "")).strip()
        if hardware not in {"nodemcu", "swiftlink"}:
            self.send_json(400, {"ok": False, "error": "Choose NodeMCU or VICE SwiftLink as the C64 connection."})
            return
        valid_ips = {interface["ip"] for interface in get_interfaces()}
        if hardware == "nodemcu" and ip not in valid_ips:
            self.send_json(400, {"ok": False, "error": "Choose an IPv4 address from an active network interface."})
            return
        if hardware == "swiftlink":
            ip = "127.0.0.1"
        if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token):
            self.send_json(400, {"ok": False, "error": "Enter a valid Telegram bot token from BotFather."})
            return
        if not re.fullmatch(r"-?\d{1,32}", chat_id):
            self.send_json(400, {"ok": False, "error": "Enter the numeric Telegram chat ID. Usernames are not accepted."})
            return

        with bridge_lock:
            if bridge_process is not None and bridge_process.poll() is None:
                self.send_json(409, {"ok": False, "error": "Stop the running bridge before changing its settings."})
                return

        missing_tools = [name for name, path in tool_paths().items() if not path]
        if missing_tools:
            self.send_json(
                400,
                {"ok": False, "error": f"Could not find {', '.join(missing_tools)} on PATH. Install CC65 before saving settings."},
            )
            return

        save_settings(ip, token, chat_id, hardware)
        success, message = build_prg(ip, hardware)
        if not success:
            self.send_json(400, {"ok": False, "error": message})
            return
        self.send_json(
            200,
            {
                "ok": True,
                "message": message,
                "host": f"{ip}:{PORT}",
                "hardware": hardware,
                "prg_name": PRG_FILE.name,
                "prg_path": "runtime/build/tg_telegram_bridge.prg",
            },
        )


def main() -> int:
    if psutil is None:
        print("Missing dependency. Run: python -m pip install -r requirements.txt", file=sys.stderr)
        return 1
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    server: ThreadingHTTPServer | None = None
    for port in range(WEB_PORT, WEB_PORT + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), ConfiguratorHandler)
            break
        except OSError:
            continue
    if server is None:
        print("Could not find an available local web port.", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"C64 Telegram Bridge setup is available at {url}")
    print(f"Detected operating system: {operating_system_name()}")
    threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("Stopping configurator...")
    finally:
        stop_bridge()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
