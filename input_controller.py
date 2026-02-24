from __future__ import annotations

import ctypes
import importlib
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _safe_import(module_name: str) -> Any | None:
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError:
        return None
    except Exception:
        return None


def _is_usable_backend(module: Any | None) -> bool:
    if module is None:
        return False
    has_keyboard = all(hasattr(module, name) for name in ("press", "keyDown", "keyUp"))
    has_mouse = hasattr(module, "click") or (
        hasattr(module, "mouseDown") and hasattr(module, "mouseUp")
    )
    return bool(has_keyboard and has_mouse)


def _load_pydirectinput() -> Any | None:
    # 1) Standard pip package import.
    module = _safe_import("pydirectinput")
    if _is_usable_backend(module):
        return module

    # 2) Fallback for local repo layout: pydirectinput/pydirectinput/__init__.py
    module = _safe_import("pydirectinput.pydirectinput")
    if _is_usable_backend(module):
        return module

    return None


pydirectinput = _load_pydirectinput()
pyautogui = _safe_import("pyautogui")
autoit = _safe_import("autoit")
pywinauto_mouse = _safe_import("pywinauto.mouse")
serial_module = _safe_import("serial")
if not _is_usable_backend(pyautogui):
    pyautogui = None


def _normalize_button(button: str) -> str:
    value = str(button).strip().lower()
    if value in {"left", "primary"}:
        return "left"
    if value in {"right", "secondary"}:
        return "right"
    if value in {"middle"}:
        return "middle"
    return "left"


if os.name == "nt":
    user32 = ctypes.windll.user32
    INPUT_MOUSE = 0
    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_RIGHTDOWN = 0x0008
    MOUSEEVENTF_RIGHTUP = 0x0010
    MOUSEEVENTF_MIDDLEDOWN = 0x0020
    MOUSEEVENTF_MIDDLEUP = 0x0040
    MOUSEEVENTF_WHEEL = 0x0800
    WHEEL_DELTA = 120

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", ctypes.c_ulong),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ulong), ("ii", INPUT_UNION)]

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _get_cursor_pos() -> tuple[int, int] | None:
    if os.name != "nt":
        return None
    point = POINT()
    ok = user32.GetCursorPos(ctypes.byref(point))
    if not ok:
        return None
    return int(point.x), int(point.y)


class WinApiClicker:
    def __init__(self, mode: str) -> None:
        self.mode = mode

    def _flags(self, button: str) -> tuple[int, int]:
        btn = _normalize_button(button)
        if btn == "right":
            return (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)
        if btn == "middle":
            return (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP)
        return (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)

    def _sendinput(self, flags: int) -> None:
        extra = ctypes.c_ulong(0)
        mi = MOUSEINPUT(0, 0, 0, flags, 0, ctypes.pointer(extra))
        inp = INPUT(INPUT_MOUSE, INPUT_UNION(mi=mi))
        user32.SendInput(1, ctypes.pointer(inp), ctypes.sizeof(inp))

    def click(self, button: str, x: int | None, y: int | None, hold_s: float) -> None:
        if x is not None and y is not None:
            user32.SetCursorPos(int(x), int(y))
        down, up = self._flags(button)
        if self.mode == "mouse_event":
            user32.mouse_event(down, 0, 0, 0, 0)
            if hold_s > 0:
                time.sleep(hold_s)
            user32.mouse_event(up, 0, 0, 0, 0)
            return
        self._sendinput(down)
        if hold_s > 0:
            time.sleep(hold_s)
        self._sendinput(up)


class ArduinoSerialClicker:
    def __init__(
        self,
        port: str,
        baudrate: int = 115200,
        timeout_s: float = 1.0,
        connect_delay_s: float = 2.0,
    ) -> None:
        if serial_module is None or not hasattr(serial_module, "Serial"):
            raise RuntimeError("Brak biblioteki pyserial. Zainstaluj: pip install pyserial")
        if not port:
            raise RuntimeError("Brak portu Arduino. Ustaw np. arduino_port='COM6'.")
        try:
            self._serial = serial_module.Serial(
                port=str(port),
                baudrate=int(baudrate),
                timeout=float(timeout_s),
                write_timeout=float(timeout_s),
            )
        except Exception as exc:
            raise RuntimeError(f"Nie mozna otworzyc portu Arduino '{port}': {exc}") from exc
        self._keyboard_supported = False
        self._last_keyboard_probe_ts = 0.0
        if connect_delay_s > 0:
            time.sleep(connect_delay_s)
        self._probe_keyboard_support()

    def _send_line(self, cmd: str) -> None:
        self._serial.write((cmd + "\n").encode("ascii"))
        self._serial.flush()

    def _probe_keyboard_support(self) -> None:
        serial_obj = getattr(self, "_serial", None)
        if serial_obj is None:
            self._keyboard_supported = False
            self._last_keyboard_probe_ts = time.time()
            return
        try:
            if hasattr(serial_obj, "reset_input_buffer"):
                serial_obj.reset_input_buffer()
        except Exception:
            pass
        prev_timeout = getattr(serial_obj, "timeout", 1.0)
        try:
            serial_obj.timeout = 0.25
            self._send_line("PINGKBD")
            supported = False
            for _ in range(3):
                try:
                    raw = serial_obj.readline()
                except Exception:
                    raw = b""
                line = raw.decode("ascii", errors="ignore").strip().upper()
                if line == "OKKBD":
                    supported = True
                    break
            self._keyboard_supported = supported
        except Exception:
            self._keyboard_supported = False
        finally:
            self._last_keyboard_probe_ts = time.time()
            try:
                serial_obj.timeout = prev_timeout
            except Exception:
                pass

    def is_keyboard_supported(self) -> bool:
        return bool(self._keyboard_supported)

    def _ensure_keyboard_supported(self) -> bool:
        if self._keyboard_supported:
            return True
        if time.time() - self._last_keyboard_probe_ts >= 2.0:
            self._probe_keyboard_support()
        return bool(self._keyboard_supported)

    def _normalize_key_name(self, key: str) -> str | None:
        value = str(key).strip().lower()
        if not value:
            return None
        if value in {"space", " ", "spacebar"}:
            return "space"
        if len(value) == 1 and value.isalnum():
            return value
        if value.startswith("f"):
            suffix = value[1:]
            if suffix.isdigit():
                num = int(suffix)
                if 1 <= num <= 12:
                    return f"f{num}"
        return None

    def key_press(self, key: str) -> bool:
        if not self._ensure_keyboard_supported():
            return False
        normalized = self._normalize_key_name(key)
        if normalized is None:
            return False
        self._send_line(f"KPRESS {normalized}")
        return True

    def key_down(self, key: str) -> bool:
        if not self._ensure_keyboard_supported():
            return False
        normalized = self._normalize_key_name(key)
        if normalized is None:
            return False
        self._send_line(f"KDOWN {normalized}")
        return True

    def key_up(self, key: str) -> bool:
        if not self._ensure_keyboard_supported():
            return False
        normalized = self._normalize_key_name(key)
        if normalized is None:
            return False
        self._send_line(f"KUP {normalized}")
        return True

    def _command_for_button(self, button: str) -> str:
        if button == "right":
            return "RCLICK"
        # Sketch obsluguje CLICK (left). Middle fallback -> CLICK.
        return "CLICK"

    def click(self, button: str, _x: int | None, _y: int | None, _hold_s: float) -> None:
        cmd = self._command_for_button(_normalize_button(button))
        self._send_line(cmd)

    def mouse_down(self, button: str) -> None:
        btn = _normalize_button(button)
        if btn == "right":
            self._send_line("RDOWN")
            return
        if btn == "middle":
            self._send_line("MDOWN")
            return
        self._send_line("LDOWN")

    def mouse_up(self, button: str) -> None:
        btn = _normalize_button(button)
        if btn == "right":
            self._send_line("RUP")
            return
        if btn == "middle":
            self._send_line("MUP")
            return
        self._send_line("LUP")

    def move_rel(self, dx: int, dy: int) -> None:
        rx = int(dx)
        ry = int(dy)
        while rx != 0 or ry != 0:
            sx = max(-127, min(127, rx))
            sy = max(-127, min(127, ry))
            self._send_line(f"MOVE {sx} {sy}")
            rx -= sx
            ry -= sy

    def scroll(self, steps: int) -> None:
        remaining = int(steps)
        while remaining != 0:
            chunk = max(-30, min(30, remaining))
            self._send_line(f"SCROLL {chunk}")
            remaining -= chunk

    def close(self) -> None:
        serial_obj = getattr(self, "_serial", None)
        if serial_obj is not None:
            try:
                serial_obj.close()
            except Exception:
                pass
            self._serial = None

    def __del__(self) -> None:
        self.close()


class VMultiClicker:
    def __init__(self, dll_path: str) -> None:
        if os.name != "nt":
            raise RuntimeError("VMulti jest dostepne tylko na Windows.")
        self._dll_path = Path(dll_path).expanduser().resolve()
        if not self._dll_path.exists():
            raise RuntimeError(f"Nie znaleziono biblioteki VMulti DLL: {self._dll_path}")

        self._lib = ctypes.WinDLL(str(self._dll_path))
        self._lib.VmultiAlloc.restype = ctypes.c_void_p
        self._lib.VmultiConnect.argtypes = [ctypes.c_void_p]
        self._lib.VmultiConnect.restype = ctypes.c_bool
        self._lib.VmultiDisconnect.argtypes = [ctypes.c_void_p]
        self._lib.VmultiDisconnect.restype = None
        self._lib.VmultiFree.argtypes = [ctypes.c_void_p]
        self._lib.VmultiFree.restype = None
        self._lib.Click.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ushort,
            ctypes.c_ushort,
            ctypes.c_ushort,
            ctypes.c_ushort,
            ctypes.c_int,
        ]
        self._lib.Click.restype = None

        self._client = self._lib.VmultiAlloc()
        if not self._client:
            raise RuntimeError("VMulti alloc failed.")
        if not self._lib.VmultiConnect(self._client):
            self.close()
            raise RuntimeError(
                "VMulti connect failed. Sprawdz czy sterownik 'VMulti HID' jest zainstalowany i aktywny."
            )

    def _normalize(self, x: int, y: int) -> tuple[int, int]:
        width = max(1, int(user32.GetSystemMetrics(0)))
        height = max(1, int(user32.GetSystemMetrics(1)))
        # Keep the same scaling convention as vmulti-mice Python sample.
        nx = int((x / width) * 65535 / 2)
        ny = int((y / height) * 65535 / 2)
        nx = max(0, min(65535, nx))
        ny = max(0, min(65535, ny))
        return nx, ny

    def click(self, _button: str, x: int | None, y: int | None, hold_s: float) -> None:
        if x is None or y is None:
            return
        nx, ny = self._normalize(int(x), int(y))
        press_duration = max(1, int(max(0.01, hold_s) * 100))
        self._lib.Click(self._client, nx, ny, 10, 10, press_duration)

    def close(self) -> None:
        client = getattr(self, "_client", None)
        if client:
            try:
                self._lib.VmultiDisconnect(client)
            except Exception:
                pass
            try:
                self._lib.VmultiFree(client)
            except Exception:
                pass
            self._client = None

    def __del__(self) -> None:
        self.close()


@dataclass
class InputController:
    backend_name: str
    module: Any
    click_backend_name: str
    click_module: Any | None

    def _call(self, method_name: str, /, *args: Any, **kwargs: Any) -> Any:
        method = getattr(self.module, method_name)
        try:
            return method(*args, _pause=False, **kwargs)
        except TypeError:
            return method(*args, **kwargs)

    def press(self, key: str) -> None:
        if self.click_backend_name == "arduino" and self.click_module is not None:
            if hasattr(self.click_module, "key_press"):
                try:
                    result = self.click_module.key_press(key)
                except Exception as exc:
                    raise RuntimeError(f"Arduino key_press({key!r}) raised: {exc}") from exc
                if bool(result):
                    return
                raise RuntimeError(f"Arduino key_press({key!r}) not sent (keyboard not supported or key unrecognized)")
        self._call("press", key)

    def key_down(self, key: str) -> None:
        if self.click_backend_name == "arduino" and self.click_module is not None:
            if hasattr(self.click_module, "key_down"):
                try:
                    if bool(self.click_module.key_down(key)):
                        return
                except Exception:
                    pass
        self._call("keyDown", key)

    def key_up(self, key: str) -> None:
        if self.click_backend_name == "arduino" and self.click_module is not None:
            if hasattr(self.click_module, "key_up"):
                try:
                    if bool(self.click_module.key_up(key)):
                        return
                except Exception:
                    pass
        self._call("keyUp", key)

    def mouse_down(self, button: str = "left") -> None:
        normalized_button = _normalize_button(button)
        if self.click_backend_name == "arduino" and self.click_module is not None:
            if hasattr(self.click_module, "mouse_down"):
                self.click_module.mouse_down(normalized_button)
                return
        if os.name == "nt":
            if normalized_button == "right":
                user32.mouse_event(MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
                return
            if normalized_button == "middle":
                user32.mouse_event(MOUSEEVENTF_MIDDLEDOWN, 0, 0, 0, 0)
                return
            user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
            return
        if hasattr(self.module, "mouseDown"):
            self._call("mouseDown", button=normalized_button)
            return
        raise RuntimeError("Backend input nie obsluguje mouseDown.")

    def mouse_up(self, button: str = "left") -> None:
        normalized_button = _normalize_button(button)
        if self.click_backend_name == "arduino" and self.click_module is not None:
            if hasattr(self.click_module, "mouse_up"):
                self.click_module.mouse_up(normalized_button)
                return
        if os.name == "nt":
            if normalized_button == "right":
                user32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
                return
            if normalized_button == "middle":
                user32.mouse_event(MOUSEEVENTF_MIDDLEUP, 0, 0, 0, 0)
                return
            user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            return
        if hasattr(self.module, "mouseUp"):
            self._call("mouseUp", button=normalized_button)
            return
        raise RuntimeError("Backend input nie obsluguje mouseUp.")

    def move_to(self, x: int, y: int) -> None:
        if self.click_backend_name == "arduino" and self.click_module is not None:
            if hasattr(self.click_module, "move_rel"):
                target_x = int(x)
                target_y = int(y)
                # Arduino path: move the HID cursor with relative steps and
                # perform a short corrective loop for pixel-level precision.
                for _ in range(4):
                    current = _get_cursor_pos()
                    if current is None:
                        break
                    dx = target_x - current[0]
                    dy = target_y - current[1]
                    if abs(dx) <= 1 and abs(dy) <= 1:
                        return
                    self.click_module.move_rel(int(dx), int(dy))
                    time.sleep(0.002)
                current = _get_cursor_pos()
                if current is not None:
                    dx = target_x - current[0]
                    dy = target_y - current[1]
                    if dx != 0 or dy != 0:
                        self.click_module.move_rel(int(dx), int(dy))
                return
        if os.name == "nt":
            user32.SetCursorPos(int(x), int(y))
            return
        if hasattr(self.module, "moveTo"):
            try:
                self._call("moveTo", int(x), int(y))
            except TypeError:
                self._call("moveTo", int(x), int(y), duration=0)
            return
        raise RuntimeError("Backend input nie obsluguje moveTo.")

    def move_rel(self, dx: int, dy: int) -> None:
        if self.click_backend_name == "arduino" and self.click_module is not None:
            if hasattr(self.click_module, "move_rel"):
                self.click_module.move_rel(int(dx), int(dy))
                return
        if os.name == "nt":
            user32.mouse_event(MOUSEEVENTF_MOVE, int(dx), int(dy), 0, 0)
            return
        if hasattr(self.module, "moveRel"):
            try:
                self._call("moveRel", int(dx), int(dy))
            except TypeError:
                self._call("moveRel", int(dx), int(dy), duration=0)
            return
        raise RuntimeError("Backend input nie obsluguje moveRel.")

    def scroll(self, steps: int) -> None:
        delta_steps = int(steps)
        if delta_steps == 0:
            return
        if self.click_backend_name == "arduino" and self.click_module is not None:
            if hasattr(self.click_module, "scroll"):
                self.click_module.scroll(delta_steps)
                return
        if os.name == "nt":
            user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, int(delta_steps * WHEEL_DELTA), 0)
            return
        if hasattr(self.module, "scroll"):
            self._call("scroll", delta_steps)
            return
        raise RuntimeError("Backend input nie obsluguje scroll.")

    def click(
        self,
        x: int | None = None,
        y: int | None = None,
        button: str = "left",
        hold_s: float = 0.03,
    ) -> None:
        normalized_button = _normalize_button(button)

        if self.click_backend_name in {"winapi_sendinput", "winapi_mouse_event"} and self.click_module is not None:
            self.click_module.click(normalized_button, x, y, hold_s)
            return

        if self.click_backend_name == "vmulti" and self.click_module is not None:
            self.click_module.click(normalized_button, x, y, hold_s)
            return

        if self.click_backend_name == "arduino" and self.click_module is not None:
            if x is not None and y is not None:
                self.move_to(int(x), int(y))
            self.click_module.click(normalized_button, x, y, hold_s)
            return

        if self.click_backend_name == "autoit" and self.click_module is not None:
            if x is not None and y is not None:
                self.click_module.mouse_move(int(x), int(y), 0)
            self.click_module.mouse_down(normalized_button)
            if hold_s > 0:
                time.sleep(hold_s)
            self.click_module.mouse_up(normalized_button)
            return

        if self.click_backend_name == "pywinauto" and self.click_module is not None:
            coords: tuple[int, int] | None = None
            if x is not None and y is not None:
                coords = (int(x), int(y))
                self.click_module.move(coords=coords)
            if coords is not None:
                self.click_module.press(button=normalized_button, coords=coords)
            else:
                self.click_module.press(button=normalized_button)
            if hold_s > 0:
                time.sleep(hold_s)
            if coords is not None:
                self.click_module.release(button=normalized_button, coords=coords)
            else:
                self.click_module.release(button=normalized_button)
            return
        # Prefer backend-native click first (especially for pydirectinput).
        if x is not None and y is not None and hasattr(self.module, "moveTo"):
            try:
                self._call("moveTo", x, y)
            except TypeError:
                # Some backends accept duration kwarg only.
                self._call("moveTo", x, y, duration=0)

        if hasattr(self.module, "click"):
            kwargs: dict[str, Any] = {"button": normalized_button}
            if x is not None and y is not None:
                kwargs["x"] = x
                kwargs["y"] = y
            self._call("click", **kwargs)
            return

        # Fallback to explicit down/up when click helper is unavailable.
        if hasattr(self.module, "mouseDown") and hasattr(self.module, "mouseUp"):
            if x is not None and y is not None:
                self._call("mouseDown", x, y, button=normalized_button)
            else:
                self._call("mouseDown", button=normalized_button)
            if hold_s > 0:
                time.sleep(hold_s)
            if x is not None and y is not None:
                self._call("mouseUp", x, y, button=normalized_button)
            else:
                self._call("mouseUp", button=normalized_button)
            return

        raise RuntimeError("Backend input nie obsluguje click/mouseDown/mouseUp.")


def _configure_module(module: Any, failsafe: bool) -> None:
    if hasattr(module, "FAILSAFE"):
        module.FAILSAFE = failsafe
    if hasattr(module, "PAUSE"):
        module.PAUSE = 0


def create_input_controller(
    prefer_direct: bool = True,
    failsafe: bool = True,
    prefer_autoit_click: bool = False,
    prefer_pywinauto_click: bool = False,
    click_backend: str = "",
    vmulti_dll_path: str = ".temp\\vmulti-mice\\DLL\\mice.dll",
    arduino_port: str = "COM6",
    arduino_baudrate: int = 115200,
    arduino_timeout_s: float = 1.0,
    arduino_connect_delay_s: float = 2.0,
) -> InputController:
    backend_name = ""
    module: Any | None = None
    if prefer_direct and pydirectinput is not None:
        backend_name = "pydirectinput"
        module = pydirectinput
    elif pyautogui is not None:
        backend_name = "pyautogui"
        module = pyautogui
    elif pydirectinput is not None:
        backend_name = "pydirectinput"
        module = pydirectinput

    if module is None:
        raise RuntimeError(
            "Brak backendu input. Zainstaluj pakiety: pip install pydirectinput pyautogui"
        )

    _configure_module(module, failsafe=failsafe)

    requested_click_backend = str(click_backend).strip().lower()
    click_backend_name = backend_name
    click_module: Any | None = None
    click_backend_error = ""

    def _set_autoit() -> bool:
        nonlocal click_backend_name, click_module
        if autoit is None or not hasattr(autoit, "mouse_down") or not hasattr(autoit, "mouse_up"):
            return False
        if hasattr(autoit, "opt"):
            # Use absolute screen coordinates for mouse actions.
            try:
                autoit.opt("MouseCoordMode", 1)
            except Exception:
                pass
        click_backend_name = "autoit"
        click_module = autoit
        return True

    def _set_pywinauto() -> bool:
        nonlocal click_backend_name, click_module
        if pywinauto_mouse is None:
            return False
        if not all(hasattr(pywinauto_mouse, name) for name in ("press", "release", "move")):
            return False
        click_backend_name = "pywinauto"
        click_module = pywinauto_mouse
        return True

    def _set_winapi(mode: str) -> bool:
        nonlocal click_backend_name, click_module
        if os.name != "nt":
            return False
        click_backend_name = f"winapi_{mode}"
        click_module = WinApiClicker(mode=mode)
        return True

    def _set_vmulti() -> bool:
        nonlocal click_backend_name, click_module
        try:
            click_module = VMultiClicker(vmulti_dll_path)
        except Exception:
            return False
        click_backend_name = "vmulti"
        return True

    def _set_arduino() -> bool:
        nonlocal click_backend_name, click_module, click_backend_error
        try:
            click_module = ArduinoSerialClicker(
                port=arduino_port,
                baudrate=arduino_baudrate,
                timeout_s=arduino_timeout_s,
                connect_delay_s=arduino_connect_delay_s,
            )
        except Exception as exc:
            click_backend_error = str(exc)
            return False
        click_backend_name = "arduino"
        return True

    if requested_click_backend:
        success = False
        if requested_click_backend == "autoit":
            success = _set_autoit()
        elif requested_click_backend == "pywinauto":
            success = _set_pywinauto()
        elif requested_click_backend == "vmulti":
            success = _set_vmulti()
        elif requested_click_backend == "arduino":
            success = _set_arduino()
        elif requested_click_backend == "winapi_sendinput":
            success = _set_winapi("sendinput")
        elif requested_click_backend == "winapi_mouse_event":
            success = _set_winapi("mouse_event")
        if not success:
            details = f" ({click_backend_error})" if click_backend_error else ""
            raise RuntimeError(
                f"Nie udalo sie aktywowac click_backend='{requested_click_backend}'{details}."
            )
    elif prefer_autoit_click:
        _set_autoit()
    elif prefer_pywinauto_click:
        _set_pywinauto()

    return InputController(
        backend_name=backend_name,
        module=module,
        click_backend_name=click_backend_name,
        click_module=click_module,
    )
