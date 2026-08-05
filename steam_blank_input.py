#!/usr/bin/env python3
"""While Deck OSK is open: stop pad-mouse without killing Steam Input.

Same pattern as Steam's own OSK:
  - SetKeyboardActionset(true) + in-Steam ~800ms watchdog while shown
  - SetKeyboardActionset(false) on hide
Plus EVIOCGRAB on kernel lizard pointer nodes.

Does not rewrite controller VDFs or call SetSelectedConfigForApp / forceinput
(those leave Steam Input or pads stuck).

SPDX-License-Identifier: MIT
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import threading
import time
import urllib.request
from http.client import HTTPConnection
from pathlib import Path

from evdev import InputDevice, ecodes, list_devices


STEAM_USERDATA = Path.home() / ".local/share/Steam/steamapps/common/Steam Controller Configs"
BACKUP_DIR = Path.home() / ".local/share/deck-osk/steam-desktop-backup"
BLANK_MARKER = BACKUP_DIR / "ACTIVE"
STEAM_CDP = os.environ.get("STEAM_CDP", "http://127.0.0.1:8080")

CONTROLLER_FILES = {
    "controller_neptune.vdf": ("controller_neptune", "Deck OSK (Neptune)"),
    "controller_steamcontroller_gordon.vdf": (
        "controller_steamcontroller_gordon",
        "Deck OSK (Gordon)",
    ),
    "controller_triton.vdf": ("controller_triton", "Deck OSK (Triton)"),
}
CONFIGSET_FILES = (
    "configset_controller_neptune.vdf",
    "configset_controller_triton.vdf",
    "configset_controller_steamcontroller_gordon.vdf",
)

_OSK_TITLE_RE = re.compile(r'"title"\s+"Deck OSK')
_LIZARD_NAME_HINTS = (
    "valve",
    "steam controller",
    "steam deck",
    "neptune",
    "triton",
    "gordon",
)


def _find_account_config_dir() -> Path | None:
    if not STEAM_USERDATA.is_dir():
        return None
    for acct in sorted(STEAM_USERDATA.iterdir()):
        cfg = acct / "config" / "413080"
        if cfg.is_dir():
            return acct / "config"
    return None


def _is_osk_vdf(text: str) -> bool:
    return bool(_OSK_TITLE_RE.search(text[:1200])) or "Deck OSK:" in text[:1200]


def _restore_desktop_configs() -> None:
    cfg_root = _find_account_config_dir()
    if cfg_root is None:
        return
    desktop = cfg_root / "413080"
    for name in CONTROLLER_FILES:
        bak = BACKUP_DIR / name
        path = desktop / name
        if bak.is_file():
            shutil.copy2(bak, path)
            try:
                bak.unlink()
            except OSError:
                pass
        elif path.is_file() and _is_osk_vdf(path.read_text(errors="ignore")):
            try:
                path.unlink()
            except OSError:
                pass
    for cs_name in CONFIGSET_FILES:
        bak = BACKUP_DIR / cs_name
        if bak.is_file():
            shutil.copy2(bak, cfg_root / cs_name)
            try:
                bak.unlink()
            except OSError:
                pass
        meta = BACKUP_DIR / f"{cs_name}.413080"
        try:
            meta.unlink()
        except OSError:
            pass
    try:
        BLANK_MARKER.unlink()
    except OSError:
        pass


def restore_stale_osk_configs() -> None:
    """Undo leftover OSK VDF swaps from older builds."""
    cfg_root = _find_account_config_dir()
    stale = BLANK_MARKER.is_file()
    if cfg_root is not None:
        desktop = cfg_root / "413080"
        for name in CONTROLLER_FILES:
            path = desktop / name
            if path.is_file() and _is_osk_vdf(path.read_text(errors="ignore")):
                stale = True
                break
    if stale:
        _restore_desktop_configs()
    _steam_unstick_desktop()


def _ws_recv_frame(sock) -> bytes:
    hdr = sock.recv(2)
    if len(hdr) < 2:
        raise OSError("ws closed")
    ln = hdr[1] & 0x7F
    if ln == 126:
        ln = int.from_bytes(sock.recv(2), "big")
    elif ln == 127:
        ln = int.from_bytes(sock.recv(8), "big")
    data = b""
    while len(data) < ln:
        chunk = sock.recv(ln - len(data))
        if not chunk:
            raise OSError("ws closed")
        data += chunk
    return data


def _ws_send_text(sock, text: str) -> None:
    payload = text.encode()
    ln = len(payload)
    mask = os.urandom(4)
    hdr = bytearray([0x81])
    if ln < 126:
        hdr.append(0x80 | ln)
    elif ln < 65536:
        hdr.append(0x80 | 126)
        hdr.extend(ln.to_bytes(2, "big"))
    else:
        hdr.append(0x80 | 127)
        hdr.extend(ln.to_bytes(8, "big"))
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(hdr) + mask + masked)


def _cdp_eval(expression: str, timeout: float = 1.5) -> object | None:
    try:
        with urllib.request.urlopen(f"{STEAM_CDP}/json/list", timeout=1.0) as resp:
            pages = json.load(resp)
    except Exception:
        return None
    page = next(
        (
            p
            for p in pages
            if p.get("title") == "SharedJSContext" and p.get("webSocketDebuggerUrl")
        ),
        None,
    )
    if not page:
        return None
    ws_url = page["webSocketDebuggerUrl"]
    hostport, _, path = ws_url[5:].partition("/")
    host, _, port_s = hostport.partition(":")
    port = int(port_s or "80")
    key = base64.b64encode(os.urandom(16)).decode()
    conn = HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest("GET", "/" + path)
        conn.putheader("Host", hostport)
        conn.putheader("Upgrade", "websocket")
        conn.putheader("Connection", "Upgrade")
        conn.putheader("Sec-WebSocket-Key", key)
        conn.putheader("Sec-WebSocket-Version", "13")
        conn.endheaders()
        resp = conn.getresponse()
        if resp.status != 101:
            return None
        sock = conn.sock
        sock.settimeout(timeout)
        msg_id = 0

        def send(method: str, params: dict | None = None) -> int:
            nonlocal msg_id
            msg_id += 1
            payload: dict = {"id": msg_id, "method": method}
            if params is not None:
                payload["params"] = params
            _ws_send_text(sock, json.dumps(payload))
            return msg_id

        def wait_id(want: int) -> dict:
            deadline = time.time() + timeout
            while time.time() < deadline:
                msg = json.loads(_ws_recv_frame(sock))
                if msg.get("id") == want:
                    return msg
            raise TimeoutError("cdp wait")

        send("Runtime.enable")
        eid = send(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": False, "returnByValue": True},
        )
        msg = wait_id(eid)
        result = msg.get("result", {})
        if result.get("exceptionDetails"):
            return None
        return result.get("result", {}).get("value")
    except Exception:
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _steam_keyboard_watchdog_start() -> bool:
    """Install an in-Steam interval so the keyboard actionset can't lapse."""
    expr = (
        "(() => { try { "
        "if (window.__deckOskKbWatchdog) { "
        "  clearInterval(window.__deckOskKbWatchdog); "
        "  window.__deckOskKbWatchdog = null; "
        "} "
        "SteamClient.Input.SetKeyboardActionset(true, true); "
        "window.__deckOskKbWatchdog = setInterval(function () { "
        "  try { SteamClient.Input.SetKeyboardActionset(true, true); } catch (e) {} "
        "}, 800); "
        "return {ok:true}; } catch (e) { return {ok:false, err:String(e)}; } })()"
    )
    val = _cdp_eval(expr)
    return bool(isinstance(val, dict) and val.get("ok"))


def _steam_keyboard_watchdog_stop() -> bool:
    expr = (
        "(() => { try { "
        "if (window.__deckOskKbWatchdog) { "
        "  clearInterval(window.__deckOskKbWatchdog); "
        "  window.__deckOskKbWatchdog = null; "
        "} "
        "SteamClient.Input.SetKeyboardActionset(false, false); "
        "try { SteamClient.Input.StandaloneKeyboardDismissed(); } catch (e) {} "
        "try { SteamClient.Input.ModalKeyboardDismissed(); } catch (e) {} "
        "return {ok:true}; } catch (e) { return {ok:false, err:String(e)}; } })()"
    )
    val = _cdp_eval(expr)
    return bool(isinstance(val, dict) and val.get("ok"))


def _steam_keyboard_actionset(enabled: bool) -> bool:
    if enabled:
        return _steam_keyboard_watchdog_start()
    return _steam_keyboard_watchdog_stop()


def _steam_unstick_desktop() -> None:
    """Undo cursor/keyboard actionsets left stuck by earlier OSK builds."""
    _cdp_eval(
        "(() => { try { "
        "SteamClient.Input.SetKeyboardActionset(false, false); "
        "SteamClient.Input.SetCursorActionset(true); "
        "SteamClient.Input.SetCursorActionset(true, true); "
        "try { SteamClient.Input.StandaloneKeyboardDismissed(); } catch (e) {} "
        "try { SteamClient.Input.ModalKeyboardDismissed(); } catch (e) {} "
        "return {ok:true}; } catch (e) { return {ok:false, err:String(e)}; } })()"
    )


def _is_lizard_pointer(dev: InputDevice) -> bool:
    name = (dev.name or "").lower()
    if not any(hint in name for hint in _LIZARD_NAME_HINTS):
        return False
    return ecodes.EV_REL in dev.capabilities()


def _open_lizard_pointers() -> list[InputDevice]:
    out: list[InputDevice] = []
    for path in list_devices():
        try:
            dev = InputDevice(path)
        except OSError:
            continue
        if not _is_lizard_pointer(dev):
            try:
                dev.close()
            except OSError:
                pass
            continue
        out.append(dev)
    return out


class SteamBlankInput:
    """Keyboard actionset + lizard mouse grab while OSK is visible."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._grabs: list[InputDevice] = []
        self._gen = 0

    def start(self) -> str:
        self._gen += 1
        gen = self._gen
        self._stop.clear()
        n = self._refresh_grabs()
        kb = _steam_keyboard_watchdog_start()
        self._thread = threading.Thread(
            target=self._heartbeat, args=(gen,), name="steam-osk-pads", daemon=True
        )
        self._thread.start()
        return f"grab:{n} keyboard:{'on' if kb else 'fail'}"

    def stop(self) -> None:
        self._gen += 1
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None
        self._release_grabs()
        _steam_keyboard_watchdog_stop()
        _steam_unstick_desktop()

    def _refresh_grabs(self) -> int:
        held = {dev.path for dev in self._grabs}
        for dev in _open_lizard_pointers():
            if dev.path in held:
                try:
                    dev.close()
                except OSError:
                    pass
                continue
            try:
                dev.grab()
            except OSError:
                try:
                    dev.close()
                except OSError:
                    pass
                continue
            self._grabs.append(dev)
            held.add(dev.path)
        return len(self._grabs)

    def _release_grabs(self) -> None:
        for dev in self._grabs:
            try:
                dev.ungrab()
            except OSError:
                pass
            try:
                dev.close()
            except OSError:
                pass
        self._grabs.clear()

    def _drain_grabs(self) -> None:
        for dev in list(self._grabs):
            try:
                while dev.read_one() is not None:
                    pass
            except (OSError, BlockingIOError):
                pass

    def _heartbeat(self, gen: int) -> None:
        last_kb = 0.0
        last_scan = 0.0
        while not self._stop.is_set() and gen == self._gen:
            self._drain_grabs()
            now = time.monotonic()
            # Rescanning /dev/input every tick is expensive — only occasionally.
            if now - last_scan >= 2.0 or not self._grabs:
                self._refresh_grabs()
                last_scan = now
            if self._stop.is_set() or gen != self._gen:
                break
            # Re-arm the in-Steam watchdog if CDP dropped or Steam restarted it.
            if now - last_kb >= 5.0:
                _steam_keyboard_watchdog_start()
                last_kb = now
            self._stop.wait(0.5)
