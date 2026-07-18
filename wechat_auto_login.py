import ctypes
import json
import os
import subprocess
import sys
import time
import traceback
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any
import winreg


APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
for dll_dir in (
    APP_DIR / ".build_deps" / "pywin32_system32",
    APP_DIR / ".build_deps" / "pythonwin",
    Path(getattr(sys, "_MEIPASS", "")) / "pywin32_system32",
    Path(getattr(sys, "_MEIPASS", "")) / "pythonwin",
):
    if dll_dir.exists():
        os.add_dll_directory(str(dll_dir))

from pywinauto import Desktop
from pywinauto.findwindows import ElementNotFoundError
import win32api
import win32con
import win32gui
import win32process


CONFIG_PATH = APP_DIR / "config.json"
DEFAULT_CONFIG_PATH = APP_DIR / "config.example.json"
LOG_PATH = APP_DIR / "WeChatAutoLogin.log"


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(wintypes.ULONG)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


@dataclass
class RuntimeState:
    status: str = "准备启动微信..."
    done: bool = False
    active_window: Any = None


def load_config() -> dict[str, Any]:
    config_file = CONFIG_PATH if CONFIG_PATH.exists() else DEFAULT_CONFIG_PATH
    if not config_file.exists():
        raise FileNotFoundError("缺少 config.json，请将配置文件放在程序同一目录。")
    with config_file.open("r", encoding="utf-8") as f:
        config = json.load(f)
    if not isinstance(config, dict):
        raise ValueError("config.json 的顶层内容必须是 JSON 对象。")
    return config


def expand_path(value: str) -> str:
    return os.path.expandvars(os.path.expanduser(value))


def find_wechat_path(config: dict[str, Any]) -> str:
    configured = expand_path(config.get("wechat_path", "")).strip()
    if configured and Path(configured).exists():
        log_message(f"使用配置中的微信路径：{configured}")
        return configured

    for candidate in config.get("wechat_path_candidates", []):
        path = expand_path(candidate)
        if Path(path).exists():
            log_message(f"使用候选微信路径：{path}")
            return path

    discovered = discover_wechat_path()
    if discovered:
        log_message(f"自动发现微信路径：{discovered}")
        return discovered

    raise FileNotFoundError("没有找到 WeChat.exe，请在 config.json 里设置 wechat_path。")


def launch_wechat(exe_path: str) -> None:
    log_message(f"启动微信：{exe_path}")
    subprocess.Popen([exe_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def discover_wechat_path() -> str:
    registry_locations = [
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeChat", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Tencent\WeChat", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Tencent\WeChat", "InstallPath"),
    ]

    for root, subkey, value_name in registry_locations:
        try:
            with winreg.OpenKey(root, subkey) as key:
                value, _value_type = winreg.QueryValueEx(key, value_name)
                path = Path(expand_path(str(value)))
                exe = path / "WeChat.exe" if path.is_dir() else path
                if exe.exists():
                    return str(exe)
        except Exception:
            continue

    search_roots = [
        os.environ.get("ProgramFiles", ""),
        os.environ.get("ProgramFiles(x86)", ""),
        os.environ.get("LOCALAPPDATA", ""),
        os.environ.get("APPDATA", ""),
    ]
    relative_paths = [
        r"Tencent\WeChat\WeChat.exe",
        r"WeChat\WeChat.exe",
        r"Tencent\Weixin\Weixin.exe",
    ]

    for root in search_roots:
        if not root:
            continue
        for relative in relative_paths:
            exe = Path(root) / relative
            if exe.exists():
                return str(exe)

    return ""


def normalize_text(value: Any) -> str:
    return str(value or "").strip()


def text_contains_any(text: str, keywords: list[str]) -> bool:
    return any(keyword and keyword.lower() in text.lower() for keyword in keywords)


def get_process_image_name(pid: int) -> str:
    handle = None
    try:
        handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        return win32process.QueryFullProcessImageName(handle, 0)
    except Exception:
        return ""
    finally:
        if handle:
            win32api.CloseHandle(handle)


def iter_top_level_windows() -> list[int]:
    handles: list[int] = []

    def callback(hwnd: int, _extra: Any) -> bool:
        if win32gui.IsWindow(hwnd):
            handles.append(hwnd)
        return True

    win32gui.EnumWindows(callback, None)
    return handles


def get_window_process_name(hwnd: int) -> str:
    try:
        _thread_id, pid = win32process.GetWindowThreadProcessId(hwnd)
        return Path(get_process_image_name(pid)).name.lower()
    except Exception:
        return ""


def is_wechat_process_name(name: str) -> bool:
    normalized = Path(name).name.lower()
    return normalized in {"wechat.exe", "weixin.exe", "wechatapp.exe"}


def tasklist_has_wechat() -> bool:
    try:
        output = subprocess.check_output(
            ["tasklist", "/fo", "csv", "/nh"],
            text=True,
            encoding="mbcs",
            errors="ignore",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except Exception:
        return False

    for line in output.splitlines():
        name = line.split(",", 1)[0].strip().strip('"').lower()
        if is_wechat_process_name(name):
            return True
    return False


def snapshot_has_wechat() -> bool:
    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot == -1:
        return False

    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return False

        while True:
            name = entry.szExeFile.lower()
            if is_wechat_process_name(name):
                return True
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)

    return False


def window_handle(window: Any) -> int | None:
    if isinstance(window, int):
        return window
    return getattr(window, "handle", None)


def activate_window(window: Any) -> None:
    hwnd = window_handle(window)
    if not hwnd or not win32gui.IsWindow(hwnd):
        return

    try:
        log_message(f"激活微信窗口：hwnd={hwnd}, iconic={bool(win32gui.IsIconic(hwnd))}, visible={bool(win32gui.IsWindowVisible(hwnd))}")
        if win32gui.IsIconic(hwnd):
            ctypes.windll.user32.ShowWindowAsync(hwnd, win32con.SW_RESTORE)
            time.sleep(0.8)
        elif not win32gui.IsWindowVisible(hwnd):
            ctypes.windll.user32.ShowWindowAsync(hwnd, win32con.SW_SHOW)
            time.sleep(0.3)

        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOPMOST,
            0,
            0,
            0,
            0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
        )
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_NOTOPMOST,
            0,
            0,
            0,
            0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
        )
        win32gui.SetForegroundWindow(hwnd)
        win32gui.RedrawWindow(hwnd, None, None, win32con.RDW_INVALIDATE | win32con.RDW_UPDATENOW | win32con.RDW_ALLCHILDREN)
    except Exception as exc:
        log_message(f"激活微信窗口失败：{exc}")


def is_window_usable(hwnd: int) -> bool:
    if not hwnd or not win32gui.IsWindow(hwnd):
        return False

    rect = get_window_rect(hwnd)
    if not rect:
        return False

    width = rect.width()
    height = rect.height()
    if width < 120 or height < 80:
        return False

    return True


def is_wechat_handle(hwnd: int, config: dict[str, Any]) -> bool:
    title = normalize_text(win32gui.GetWindowText(hwnd))
    class_name = normalize_text(win32gui.GetClassName(hwnd))
    keywords = config.get("window_title_keywords", ["微信", "WeChat"])
    image_name = get_window_process_name(hwnd)

    if class_name.startswith("WeChatAutoLoginStatusOverlay"):
        return False

    title_like = text_contains_any(title, keywords)
    class_like = "wechat" in class_name.lower() or "weixin" in class_name.lower()
    qt_wechat_login = title == "微信" and class_name.startswith("Qt")
    process_like = is_wechat_process_name(image_name)

    if not (process_like or (title_like and class_like) or qt_wechat_login):
        return False

    return is_window_usable(hwnd) or qt_wechat_login or process_like


def get_wechat_window_candidates(config: dict[str, Any]) -> list[Any]:
    candidates = []
    seen: set[int] = set()

    for title in config.get("window_title_keywords", ["微信", "WeChat"]):
        hwnd = win32gui.FindWindow(None, title)
        if hwnd and hwnd not in seen:
            seen.add(hwnd)
            if is_wechat_handle(hwnd, config) or title == "微信":
                candidates.append(hwnd)

    for hwnd in iter_top_level_windows():
        if hwnd in seen or not is_wechat_handle(hwnd, config):
            continue
        seen.add(hwnd)
        if get_window_rect(hwnd):
            candidates.append(hwnd)

    return candidates


def as_uia_window(window: Any):
    if isinstance(window, int):
        return Desktop(backend="uia").window(handle=window)
    return window


def score_wechat_window(window: Any, config: dict[str, Any]) -> int:
    score = 0
    enter_texts = login_button_texts(config)
    scan_keywords = config.get("scan_text_keywords", ["扫码登录", "扫描二维码"])

    title = ""
    if isinstance(window, int):
        title = normalize_text(win32gui.GetWindowText(window))
    else:
        title = normalize_text(window.window_text())

    if title == "微信":
        score += 200

    if find_button_by_text(window, enter_texts):
        score += 100
    if window_has_scan_text(window, scan_keywords):
        score += 80

    rect = get_window_rect(window)
    if rect:
        area = max(0, rect.width()) * max(0, rect.height())
        if area < 900_000:
            score += 20

    if text_contains_any(title, config.get("window_title_keywords", ["微信", "WeChat"])):
        score += 10

    return score


def find_wechat_window(config: dict[str, Any]):
    candidates = get_wechat_window_candidates(config)
    if candidates:
        return max(candidates, key=lambda window: score_wechat_window(window, config))

    raise ElementNotFoundError()


def is_wechat_open(config: dict[str, Any]) -> bool:
    return bool(get_wechat_window_candidates(config)) or is_wechat_process_running()


def is_wechat_process_running() -> bool:
    if snapshot_has_wechat():
        return True

    try:
        for pid in win32process.EnumProcesses():
            image_name = Path(get_process_image_name(pid)).name.lower()
            if is_wechat_process_name(image_name):
                return True
    except Exception as exc:
        log_message(f"检查微信进程失败：{exc}")
    return tasklist_has_wechat()


def login_button_texts(config: dict[str, Any]) -> list[str]:
    texts = list(config.get("enter_button_texts", ["进入微信"]))
    texts.extend(["登录", "登入", "进入微信", "Log In", "Login", "Enter WeChat"])
    result = []
    for text in texts:
        if text and text not in result:
            result.append(text)
    return result


def find_button_by_text(window: Any, texts: list[str]):
    try:
        controls = as_uia_window(window).descendants(control_type="Button")
    except Exception:
        return None

    for control in controls:
        try:
            label = normalize_text(control.window_text())
            if text_contains_any(label, texts):
                return control
        except Exception:
            continue
    return None


def window_has_scan_text(window: Any, keywords: list[str]) -> bool:
    try:
        controls = as_uia_window(window).descendants()
    except Exception:
        return False

    for control in controls:
        try:
            text = normalize_text(control.window_text())
            if text and text_contains_any(text, keywords):
                return True
        except Exception:
            continue
    return False


def get_window_rect(window: Any):
    try:
        if isinstance(window, int):
            left, top, right, bottom = win32gui.GetWindowRect(window)
            return Rect(left, top, right, bottom)
        hwnd = getattr(window, "handle", None)
        if hwnd:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            return Rect(left, top, right, bottom)
    except Exception:
        pass

    try:
        return window.rectangle()
    except Exception:
        return None


@dataclass
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    def width(self) -> int:
        return self.right - self.left

    def height(self) -> int:
        return self.bottom - self.top


class StatusOverlay:
    def __init__(self, state: RuntimeState, config: dict[str, Any]):
        self.state = state
        self.config = config.get("overlay", {})
        self.width = int(self.config.get("width", 360))
        self.height = int(self.config.get("height", 38))
        self.gap = int(self.config.get("gap", 8))
        self.bg = colorref(self.config.get("background", "#101820"))
        self.fg = colorref(self.config.get("foreground", "#ffffff"))
        self.font = create_font(
            self.config.get("font_family", "Microsoft YaHei UI"),
            int(self.config.get("font_size", 11)),
        )

        class_name = f"WeChatAutoLoginStatusOverlay{os.getpid()}"
        wc = win32gui.WNDCLASS()
        wc.lpfnWndProc = self.wnd_proc
        wc.lpszClassName = class_name
        wc.hInstance = win32api.GetModuleHandle(None)
        self.window_class = wc
        win32gui.RegisterClass(wc)

        ex_style = (
            win32con.WS_EX_TOPMOST
            | win32con.WS_EX_LAYERED
            | win32con.WS_EX_TRANSPARENT
            | win32con.WS_EX_TOOLWINDOW
        )
        self.hwnd = win32gui.CreateWindowEx(
            ex_style,
            class_name,
            "WeChat Auto Login Status",
            win32con.WS_POPUP,
            0,
            0,
            self.width,
            self.height,
            0,
            0,
            wc.hInstance,
            None,
        )
        alpha = max(0, min(255, int(float(self.config.get("opacity", 0.78)) * 255)))
        win32gui.SetLayeredWindowAttributes(self.hwnd, 0, alpha, win32con.LWA_ALPHA)
        self.move_near_window()
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
        win32gui.UpdateWindow(self.hwnd)

    def run(self) -> None:
        try:
            while not self.state.done:
                self.tick()
                pump_messages()
                time.sleep(0.1)
        finally:
            if win32gui.IsWindow(self.hwnd):
                win32gui.DestroyWindow(self.hwnd)

    def tick(self) -> None:
        self.move_near_window()
        win32gui.InvalidateRect(self.hwnd, None, True)
        win32gui.UpdateWindow(self.hwnd)

    def move_near_window(self) -> None:
        rect = get_window_rect(self.state.active_window) if self.state.active_window else None

        if rect:
            x = int(rect.left + max(0, (rect.width() - self.width) / 2))
            y = int(rect.top - self.height - self.gap)
            if y < 0:
                y = int(rect.top + self.gap)
        else:
            screen_width = win32api.GetSystemMetrics(0)
            x = int((screen_width - self.width) / 2)
            y = 24

        win32gui.SetWindowPos(
            self.hwnd,
            win32con.HWND_TOPMOST,
            x,
            y,
            self.width,
            self.height,
            win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
        )

    def wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int):
        if msg == win32con.WM_PAINT:
            hdc, paint_struct = win32gui.BeginPaint(hwnd)
            try:
                rect = win32gui.GetClientRect(hwnd)
                brush = win32gui.CreateSolidBrush(self.bg)
                win32gui.FillRect(hdc, rect, brush)
                win32gui.DeleteObject(brush)
                old_font = win32gui.SelectObject(hdc, self.font)
                win32gui.SetTextColor(hdc, self.fg)
                win32gui.SetBkMode(hdc, win32con.TRANSPARENT)
                text_rect = (14, 0, self.width - 14, self.height)
                win32gui.DrawText(
                    hdc,
                    self.state.status,
                    -1,
                    text_rect,
                    win32con.DT_SINGLELINE | win32con.DT_VCENTER | win32con.DT_LEFT | win32con.DT_END_ELLIPSIS,
                )
                win32gui.SelectObject(hdc, old_font)
            finally:
                win32gui.EndPaint(hwnd, paint_struct)
            return 0
        if msg == win32con.WM_DESTROY:
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


def colorref(hex_color: str) -> int:
    value = hex_color.strip().lstrip("#")
    if len(value) != 6:
        value = "101820"
    red = int(value[0:2], 16)
    green = int(value[2:4], 16)
    blue = int(value[4:6], 16)
    return red | (green << 8) | (blue << 16)


def create_font(family: str, point_size: int) -> int:
    hdc = win32gui.GetDC(0)
    try:
        dpi_y = ctypes.windll.gdi32.GetDeviceCaps(hdc, 90)
    finally:
        win32gui.ReleaseDC(0, hdc)
    height = -int(point_size * dpi_y / 72)
    return ctypes.windll.gdi32.CreateFontW(
        height,
        0,
        0,
        0,
        win32con.FW_NORMAL,
        0,
        0,
        0,
        win32con.DEFAULT_CHARSET,
        win32con.OUT_DEFAULT_PRECIS,
        win32con.CLIP_DEFAULT_PRECIS,
        win32con.DEFAULT_QUALITY,
        win32con.DEFAULT_PITCH,
        family,
    )


def pump_messages() -> None:
    win32gui.PumpWaitingMessages()


def log_error(exc: BaseException) -> None:
    try:
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S"))
            f.write("\n")
            f.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
            f.write("\n")
    except Exception:
        pass


def log_message(message: str) -> None:
    try:
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S"))
            f.write(" ")
            f.write(message)
            f.write("\n")
    except Exception:
        pass


def show_message(title: str, message: str) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(None, message, title, 0x00000040)
    except Exception:
        pass


def describe_candidate_windows(config: dict[str, Any]) -> str:
    rows = []
    for hwnd in iter_top_level_windows():
        try:
            title = normalize_text(win32gui.GetWindowText(hwnd))
            class_name = normalize_text(win32gui.GetClassName(hwnd))
            if title or "wechat" in class_name.lower() or "weixin" in class_name.lower():
                process_name = get_window_process_name(hwnd)
                rows.append(f"{hwnd}|{title}|{class_name}|{process_name}|visible={bool(win32gui.IsWindowVisible(hwnd))}")
        except Exception:
            continue
    return "; ".join(rows[:30])


def test_overlay(config: dict[str, Any]) -> None:
    state = RuntimeState(status="悬浮状态窗测试：如果看到这行，透明窗口显示正常。")
    overlay = StatusOverlay(state, config)
    end_at = time.time() + 8
    try:
        while time.time() < end_at:
            remaining = int(end_at - time.time()) + 1
            state.status = f"悬浮状态窗测试：剩余 {remaining} 秒"
            overlay.tick()
            pump_messages()
            time.sleep(0.1)
    finally:
        state.done = True
        if win32gui.IsWindow(overlay.hwnd):
            win32gui.DestroyWindow(overlay.hwnd)


def monitor_login(state: RuntimeState, config: dict[str, Any]) -> None:
    deadline = time.time() + float(config.get("startup_timeout_seconds", 60))
    interval = float(config.get("poll_interval_seconds", 0.5))
    enter_texts = login_button_texts(config)
    scan_keywords = config.get("scan_text_keywords", ["扫码登录", "扫描二维码"])
    settle_seconds = max(0.0, float(config.get("window_settle_seconds", 3.0)))
    first_window_seen_at: float | None = None
    last_activated_hwnd: int | None = None

    while time.time() < deadline:
        try:
            window = find_wechat_window(config)
            state.active_window = window
            hwnd = window_handle(window)
            if first_window_seen_at is None:
                first_window_seen_at = time.time()
            if hwnd != last_activated_hwnd:
                activate_window(window)
                last_activated_hwnd = hwnd
            button = find_button_by_text(window, enter_texts)

            if button:
                state.status = "发现登录按钮，正在点击..."
                if config.get("click_enter_when_found", True):
                    button.click_input()
                state.status = "已点击登录，程序即将退出。"
                time.sleep(float(config.get("exit_after_enter_seconds", 1.5)))
                state.done = True
                return

            if window_has_scan_text(window, scan_keywords):
                state.status = "需要扫码登录，请用手机微信扫码。"
                time.sleep(3)
                state.done = True
                return
            elif time.time() - first_window_seen_at >= settle_seconds:
                state.status = "微信已打开，可能已登录，程序即将退出。"
                time.sleep(1.5)
                state.done = True
                return
            else:
                state.status = "微信窗口已出现，正在等待登录控件加载..."

        except ElementNotFoundError:
            state.active_window = None
            first_window_seen_at = None
            last_activated_hwnd = None
            state.status = "正在等待微信窗口出现..."
            log_message("未找到微信窗口。当前窗口：" + describe_candidate_windows(config))
        except Exception as exc:
            state.status = f"检测中遇到问题：{exc}"

        time.sleep(interval)

    state.status = "超时：没有找到可自动进入的微信登录状态。"
    time.sleep(2)
    state.done = True


def main() -> int:
    state = RuntimeState()

    try:
        log_message(f"程序启动：APP_DIR={APP_DIR}, CONFIG_PATH={CONFIG_PATH}")
        config = load_config()
        log_message("配置读取成功")
        if "--test-overlay" in sys.argv:
            test_overlay(config)
            return 0
        exe_path = find_wechat_path(config)
        candidates = get_wechat_window_candidates(config)
        log_message(f"微信窗口候选：{candidates}")
        if candidates:
            state.status = "检测到微信已经打开，正在检查登录窗口..."
            try:
                state.active_window = max(candidates, key=lambda window: score_wechat_window(window, config))
            except ElementNotFoundError:
                state.active_window = None
        elif is_wechat_process_running():
            state.status = "检测到微信已在后台运行，程序即将退出。"
            log_message("检测到微信进程，但没有可恢复窗口；不重复启动微信。")
            show_message("微信自动登录", "检测到微信已在后台运行，但没有找到可恢复的微信窗口。程序不会重复启动微信。")
            time.sleep(2)
            return 0
        else:
            state.status = "正在启动微信..."
            log_message("未检测到微信窗口或进程，准备启动微信。")
            launch_wechat(exe_path)
        if config.get("overlay", {}).get("enabled", True):
            import threading

            worker = threading.Thread(target=monitor_login, args=(state, config), daemon=True)
            worker.start()
            StatusOverlay(state, config).run()
            worker.join(timeout=1)
        else:
            monitor_login(state, config)
        return 0
    except Exception as exc:
        log_error(exc)
        state.status = f"启动失败：{exc}"
        show_message("微信自动登录启动失败", str(exc))
        time.sleep(3)
        return 1


if __name__ == "__main__":
    sys.exit(main())
