#!/usr/bin/env python3
"""TCP-to-Telegram helper for C64 serial transports."""

from __future__ import annotations

import argparse
import errno
import json
import queue
import socketserver
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from runpy import run_path

PORT = 25232
MAX_LINE_LENGTH = 4096


def load_settings(path: Path) -> dict[str, object]:
    settings = run_path(str(path))
    token = str(settings.get("TG_TOKEN", "")).strip()
    chat_id = str(settings.get("TG_CHAT_ID", "")).strip()
    listen_host = str(settings.get("LISTEN_HOST", "0.0.0.0")).strip()
    target_ip = str(settings.get("PRG_TARGET_IP", settings.get("LISTEN_IP", ""))).strip()
    port = int(settings.get("PORT", PORT))
    if not token or not chat_id or not target_ip:
        raise ValueError("The settings file is missing the bot token, chat ID, or C64 target IP.")
    return {"token": token, "chat_id": chat_id, "listen_host": listen_host, "target_ip": target_ip, "port": port}


def send_to_telegram(token: str, chat_id: str, message: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps(
        {"chat_id": chat_id, "text": f"C64: {message}"},
        ensure_ascii=True,
    ).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.loads(response.read().decode("utf-8"))
        if result.get("ok"):
            print("[TELEGRAM] Message delivered.", flush=True)
        else:
            description = str(result.get("description", "Telegram rejected the message."))
            print(f"[ERROR] Telegram API: {description}", flush=True)
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")[:800]
        try:
            description = json.loads(body).get("description", body)
        except (json.JSONDecodeError, AttributeError):
            description = body or "No response body."
        print(f"[ERROR] Telegram returned HTTP {error.code}: {description}", flush=True)
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        print(f"[ERROR] Could not reach Telegram: {error}", flush=True)


def c64_safe_text(message: str) -> str:
    normalized = unicodedata.normalize("NFKD", message)
    ascii_text = normalized.encode("ascii", errors="replace").decode("ascii")
    flattened = " ".join(ascii_text.replace("\r", " ").replace("\n", " ").split())
    return flattened[:80]


def receive_telegram_replies(
    token: str,
    chat_id: str,
    replies: queue.Queue[str],
    stop_event: threading.Event,
) -> None:
    offset: int | None = None
    error_reported = False
    started_at = int(time.time())
    initial_sync = True
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    while not stop_event.is_set():
        payload: dict[str, object] = {
            "timeout": 0 if initial_sync else 10,
            "allowed_updates": ["message"],
        }
        if offset is not None:
            payload["offset"] = offset
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                result = json.loads(response.read().decode("utf-8"))
            if not isinstance(result, dict):
                raise ValueError("Telegram returned an invalid update response.")
            if not result.get("ok"):
                raise RuntimeError(str(result.get("description", "Telegram update polling failed.")))
            updates = result.get("result", [])
            if not isinstance(updates, list):
                raise ValueError("Telegram returned an invalid update list.")
            for update in updates:
                if not isinstance(update, dict):
                    continue
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = max(offset or 0, update_id + 1)
                message = update.get("message", {})
                if not isinstance(message, dict):
                    continue
                source_chat = message.get("chat", {})
                if not isinstance(source_chat, dict):
                    continue
                if str(source_chat.get("id", "")) != chat_id:
                    continue
                message_date = message.get("date", 0)
                if initial_sync and isinstance(message_date, int) and message_date < started_at:
                    continue
                text = message.get("text")
                if not isinstance(text, str) or not text.strip():
                    continue
                safe_text = c64_safe_text(text)
                if not safe_text:
                    safe_text = "[NO ASCII TEXT]"
                try:
                    replies.put_nowait(safe_text)
                except queue.Full:
                    try:
                        replies.get_nowait()
                    except queue.Empty:
                        pass
                    replies.put_nowait(safe_text)
                    print("[TELEGRAM RX] Reply queue full. Dropped the oldest reply.", flush=True)
                print(f"[TELEGRAM RX] Queued {len(safe_text)} characters from chat {chat_id}.", flush=True)
            initial_sync = False
            error_reported = False
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, RuntimeError) as error:
            if not error_reported:
                print(f"[TELEGRAM RX] Could not poll bot updates: {error}", flush=True)
                error_reported = True
            stop_event.wait(5)


def make_handler(token: str, chat_id: str, replies: queue.Queue[str]):
    class C64Handler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            peer = f"{self.client_address[0]}:{self.client_address[1]}"
            print(f"[C64] Connected from {peer}.", flush=True)
            buffer = bytearray()
            escaped = False

            def send_pending_replies() -> None:
                while True:
                    try:
                        message = replies.get_nowait()
                    except queue.Empty:
                        return
                    frame = b"\x02" + message.encode("ascii", errors="replace") + b"\x03"
                    try:
                        self.request.sendall(frame)
                    except OSError:
                        try:
                            replies.put_nowait(message)
                        except queue.Full:
                            pass
                        return
                    print(f"[C64] Delivered {len(message)} reply characters.", flush=True)

            self.request.settimeout(0.25)
            try:
                while True:
                    try:
                        data = self.request.recv(1024)
                    except TimeoutError:
                        send_pending_replies()
                        continue
                    if not data:
                        break
                    for byte in data:
                        if escaped:
                            escaped = False
                            if byte == 0xFF and len(buffer) < MAX_LINE_LENGTH:
                                buffer.append(byte)
                            continue
                        if byte == 0xFF:
                            escaped = True
                            continue
                        if byte in (10, 13):
                            message = buffer.decode("ascii", errors="ignore").strip()
                            buffer.clear()
                            if message:
                                print(f"[C64] Sending {len(message)} characters to Telegram.", flush=True)
                                send_to_telegram(token, chat_id, message)
                            continue
                        if 32 <= byte < 127 and len(buffer) < MAX_LINE_LENGTH:
                            buffer.append(byte)
                    send_pending_replies()
            except OSError as error:
                print(f"[C64] Connection error from {peer}: {error}", flush=True)
            finally:
                print(f"[C64] Disconnected from {peer}.", flush=True)

    return C64Handler


class ReusableThreadingTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the C64 to Telegram TCP helper.")
    parser.add_argument("--settings", required=True, type=Path, help="Generated bridge_settings.py file")
    args = parser.parse_args()
    try:
        settings = load_settings(args.settings.resolve())
        replies: queue.Queue[str] = queue.Queue(maxsize=32)
        server = ReusableThreadingTCPServer(
            (str(settings["listen_host"]), int(settings["port"])),
            make_handler(str(settings["token"]), str(settings["chat_id"]), replies),
        )
    except (OSError, ValueError, TypeError) as error:
        if isinstance(error, OSError) and error.errno == errno.EADDRINUSE:
            print(
                f"[ERROR] TCP port {PORT} is already in use. Use the setup page to stop the existing listener, then start the bridge again.",
                flush=True,
            )
            return 1
        print(f"[ERROR] Could not start the bridge: {error}", flush=True)
        return 1

    print(
        f"[READY] Listening on {settings['listen_host']}:{settings['port']}. "
        f"C64 PRG target: {settings['target_ip']}:{settings['port']}. "
        f"Receiving Telegram replies for chat {settings['chat_id']}. Keep this helper running while using the C64.",
        flush=True,
    )
    stop_event = threading.Event()
    updates_thread = threading.Thread(
        target=receive_telegram_replies,
        args=(str(settings["token"]), str(settings["chat_id"]), replies, stop_event),
        name="telegram-reply-poller",
        daemon=True,
    )
    updates_thread.start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.shutdown()
        server.server_close()
        print("[STOPPED] Bridge stopped.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
