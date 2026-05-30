# -*- coding: utf-8 -*-
"""
悬浮自动按键器 (Floating Auto Key Presser)
- 设置要按的键
- 设置重复速度 (毫秒间隔)
- 鼠标点击开关启动/停止
- 窗口悬浮置顶, 可拖动
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import threading
import time
import tkinter as tk

# 配置文件 (与脚本放在同一目录)
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "autokey_config.json")

# ---------------- 底层按键发送 (Windows SendInput) ----------------

SendInput = ctypes.windll.user32.SendInput
MapVirtualKey = ctypes.windll.user32.MapVirtualKeyW

INPUT_KEYBOARD = 1
INPUT_MOUSE = 0
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010

# 虚拟键码表 (VK codes)
VK_MAP = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "shift": 0x10,
    "ctrl": 0x11, "control": 0x11, "alt": 0x12,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
    "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79,
    "f11": 0x7A, "f12": 0x7B,
}


class KBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _INPUTunion(ctypes.Union):
    _fields_ = [("ki", KBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTunion)]


def _vk_from_name(name):
    name = name.strip().lower()
    if not name:
        return None
    if name in VK_MAP:
        return VK_MAP[name]
    if len(name) == 1:
        ch = name.upper()
        # 字母数字直接用 VkKeyScan
        vk = ctypes.windll.user32.VkKeyScanW(ord(ch)) & 0xFF
        if vk != 0xFF:
            return vk
    return None


def _send_key(vk, keyup):
    # 使用扫描码方式, 兼容大多数游戏
    scan = MapVirtualKey(vk, 0)
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if keyup else 0)
    inp = INPUT(type=INPUT_KEYBOARD,
                u=_INPUTunion(ki=KBDINPUT(wVk=0, wScan=scan, dwFlags=flags,
                                          time=0, dwExtraInfo=None)))
    SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def press_key(vk):
    _send_key(vk, False)
    time.sleep(0.01)
    _send_key(vk, True)


def _send_mouse(flags):
    inp = INPUT(type=INPUT_MOUSE,
                u=_INPUTunion(mi=MOUSEINPUT(dx=0, dy=0, mouseData=0,
                                            dwFlags=flags, time=0,
                                            dwExtraInfo=None)))
    SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def click_mouse(right=False):
    down = MOUSEEVENTF_RIGHTDOWN if right else MOUSEEVENTF_LEFTDOWN
    up = MOUSEEVENTF_RIGHTUP if right else MOUSEEVENTF_LEFTUP
    _send_mouse(down)
    time.sleep(0.01)
    _send_mouse(up)


# 通过窗口消息点击 (对部分窗口化游戏有效, 绕过 SendInput 被忽略的情况)
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
MK_LBUTTON, MK_RBUTTON = 0x0001, 0x0002

PostMessage = ctypes.windll.user32.PostMessageW
WindowFromPoint = ctypes.windll.user32.WindowFromPoint
WindowFromPoint.restype = wt.HWND
GetCursorPos = ctypes.windll.user32.GetCursorPos
ScreenToClient = ctypes.windll.user32.ScreenToClient


def click_window(right=False):
    pt = wt.POINT()
    GetCursorPos(ctypes.byref(pt))
    hwnd = WindowFromPoint(pt)          # POINT 按值传递
    if not hwnd:
        return
    cli = wt.POINT(pt.x, pt.y)
    ScreenToClient(hwnd, ctypes.byref(cli))
    lparam = (cli.y << 16) | (cli.x & 0xFFFF)
    if right:
        down, up, mk = WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON
    else:
        down, up, mk = WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON
    PostMessage(hwnd, WM_MOUSEMOVE, 0, lparam)
    PostMessage(hwnd, down, mk, lparam)
    time.sleep(0.01)
    PostMessage(hwnd, up, 0, lparam)


# ---------------- 按键循环线程 ----------------

class Presser:
    def __init__(self):
        self._thread = None
        self._stop = threading.Event()
        self.mode = "key"   # "key" / "left" / "right"
        self.vk = None
        self.interval = 0.1  # 秒
        self.use_window = False  # 鼠标用窗口消息方式

    def start(self, mode, vk, interval, use_window=False):
        self.stop()
        self.mode = mode
        self.vk = vk
        self.interval = max(0.005, interval)
        self.use_window = use_window
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            if self.mode == "key":
                press_key(self.vk)
            elif self.use_window:
                click_window(right=(self.mode == "right"))
            else:
                click_mouse(right=(self.mode == "right"))
            self._stop.wait(self.interval)

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=0.5)
            self._thread = None

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()


# ---------------- 悬浮界面 ----------------

class App:
    BG = "#1e1e28"
    FG = "#e0e0e0"
    ACCENT = "#5b9bd5"

    def __init__(self):
        self.presser = Presser()
        self.capturing = False
        self.counting = False        # 鼠标启动倒计时中
        self._after_id = None
        self.START_DELAY = 1         # 鼠标模式启动倒计时(秒)
        self.cfg = self._load_config()

        self.root = tk.Tk()
        self.root.title("自动按键器")
        self.root.overrideredirect(True)       # 无边框
        self.root.attributes("-topmost", True)  # 置顶
        self.root.configure(bg=self.BG)
        self.root.geometry("+200+200")

        self._build_ui()
        self._on_mode()                      # 按保存的模式设置输入框状态
        self._make_draggable(self.title_bar)
        self.root.bind("<Escape>", lambda e: self._quit())

    @staticmethod
    def _load_config():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_config(self):
        try:
            data = {
                "mode": self.mode_var.get(),
                "key": self.key_var.get(),
                "interval": self.speed_var.get(),
                "use_window": self.win_var.get(),
            }
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _build_ui(self):
        # 标题栏 (拖动 + 关闭)
        self.title_bar = tk.Frame(self.root, bg="#2d2d3a", height=26)
        self.title_bar.pack(fill="x")
        tk.Label(self.title_bar, text="⌨ 自动按键器", bg="#2d2d3a", fg=self.FG,
                 font=("Microsoft YaHei", 9, "bold")).pack(side="left", padx=8)
        tk.Button(self.title_bar, text="✕", bg="#2d2d3a", fg=self.FG, bd=0,
                  activebackground="#e04848", activeforeground="white",
                  font=("Arial", 9), command=self._quit, cursor="hand2"
                  ).pack(side="right", padx=2)

        body = tk.Frame(self.root, bg=self.BG)
        body.pack(fill="both", expand=True, padx=12, pady=10)

        # 模式选择: 键盘 / 鼠标左键 / 鼠标右键
        self.mode_var = tk.StringVar(value=self.cfg.get("mode", "key"))
        mode_row = tk.Frame(body, bg=self.BG)
        mode_row.pack(fill="x", pady=(0, 4))
        for text, val in (("键盘", "key"), ("左键", "left"), ("右键", "right")):
            tk.Radiobutton(mode_row, text=text, value=val, variable=self.mode_var,
                           bg=self.BG, fg=self.FG, selectcolor="#2d2d3a",
                           activebackground=self.BG, activeforeground=self.ACCENT,
                           font=("Microsoft YaHei", 9), command=self._on_mode,
                           cursor="hand2").pack(side="left", padx=(0, 6))

        # 游戏模式: 鼠标点击改用窗口消息 (PostMessage) 发送
        self.win_var = tk.BooleanVar(value=self.cfg.get("use_window", False))
        self.win_chk = tk.Checkbutton(
            body, text="发送到窗口 (游戏模式)", variable=self.win_var,
            bg=self.BG, fg=self.FG, selectcolor="#2d2d3a",
            activebackground=self.BG, activeforeground=self.ACCENT,
            font=("Microsoft YaHei", 8), cursor="hand2")
        self.win_chk.pack(anchor="w", pady=(0, 2))

        # 按键设置 (仅键盘模式)
        row1 = tk.Frame(body, bg=self.BG)
        row1.pack(fill="x", pady=4)
        tk.Label(row1, text="按键:", bg=self.BG, fg=self.FG,
                 font=("Microsoft YaHei", 9)).pack(side="left")
        self.key_var = tk.StringVar(value=self.cfg.get("key", "space"))
        self.key_entry = tk.Entry(row1, textvariable=self.key_var, width=8,
                                  justify="center", bg="#2d2d3a", fg=self.FG,
                                  insertbackground=self.FG, relief="flat")
        self.key_entry.pack(side="left", padx=6)
        self.cap_btn = tk.Button(row1, text="捕获", bg="#3a3a4a", fg=self.FG, bd=0,
                                 activebackground=self.ACCENT, cursor="hand2",
                                 font=("Microsoft YaHei", 8), command=self._capture_key)
        self.cap_btn.pack(side="left")

        # 速度设置
        row2 = tk.Frame(body, bg=self.BG)
        row2.pack(fill="x", pady=4)
        tk.Label(row2, text="间隔:", bg=self.BG, fg=self.FG,
                 font=("Microsoft YaHei", 9)).pack(side="left")
        self.speed_var = tk.StringVar(value=self.cfg.get("interval", "100"))
        tk.Entry(row2, textvariable=self.speed_var, width=8, justify="center",
                 bg="#2d2d3a", fg=self.FG, insertbackground=self.FG,
                 relief="flat").pack(side="left", padx=6)
        tk.Label(row2, text="毫秒", bg=self.BG, fg="#888",
                 font=("Microsoft YaHei", 8)).pack(side="left")

        # 开关按钮 (鼠标点击)
        self.toggle_btn = tk.Button(body, text="● 启动", bg="#2e7d32", fg="white",
                                    bd=0, height=2, cursor="hand2",
                                    activebackground="#388e3c",
                                    font=("Microsoft YaHei", 11, "bold"),
                                    command=self._toggle)
        self.toggle_btn.pack(fill="x", pady=(8, 2))

        self.status = tk.Label(body, text="已停止", bg=self.BG, fg="#888",
                               font=("Microsoft YaHei", 8))
        self.status.pack()

    def _on_mode(self):
        # 鼠标模式下禁用按键输入框
        is_key = self.mode_var.get() == "key"
        state = "normal" if is_key else "disabled"
        self.key_entry.config(state=state)
        self.cap_btn.config(state=state)
        # 窗口模式仅对鼠标有意义
        self.win_chk.config(state="disabled" if is_key else "normal")

    # 捕获下一个按下的键
    def _capture_key(self):
        if self.capturing:
            return
        self.capturing = True
        self.key_var.set("按一个键…")
        self._cap_bind = self.root.bind_all("<Key>", self._on_capture)

    def _on_capture(self, event):
        if not self.capturing:
            return
        name = event.keysym.lower()
        # 规范化常见名字
        aliases = {"return": "enter", "prior": "pageup", "next": "pagedown"}
        name = aliases.get(name, name)
        self.key_var.set(name)
        self.capturing = False
        self.root.unbind_all("<Key>")
        return "break"

    def _toggle(self):
        if self.presser.running or self.counting:
            self._stop_pressing()
        else:
            self._start_pressing()

    def _start_pressing(self):
        mode = self.mode_var.get()
        vk = None
        if mode == "key":
            vk = _vk_from_name(self.key_var.get())
            if vk is None:
                self.status.config(text="无效按键!", fg="#e04848")
                return
        try:
            interval = float(self.speed_var.get()) / 1000.0
        except ValueError:
            self.status.config(text="间隔无效!", fg="#e04848")
            return
        self._pending = (mode, vk, interval)
        self.toggle_btn.config(text="■ 取消", bg="#c62828",
                               activebackground="#d32f2f")
        if mode == "key":
            self._begin(0)              # 键盘模式无需倒计时
        else:
            self.counting = True
            self._countdown(self.START_DELAY)

    def _countdown(self, n):
        if not self.counting:
            return
        if n <= 0:
            self.counting = False
            self._begin()
            return
        self.status.config(text=f"移动鼠标到目标… {n}", fg="#ffb74d")
        self._after_id = self.root.after(1000, lambda: self._countdown(n - 1))

    def _begin(self, _=None):
        mode, vk, interval = self._pending
        self.presser.start(mode, vk, interval, use_window=self.win_var.get())
        self.toggle_btn.config(text="■ 停止", bg="#c62828",
                               activebackground="#d32f2f")
        label = {"key": "运行中…", "left": "左键连点中…", "right": "右键连点中…"}[mode]
        self.status.config(text=label, fg="#66bb6a")

    def _stop_pressing(self):
        if self._after_id is not None:
            self.root.after_cancel(self._after_id)
            self._after_id = None
        self.counting = False
        self.presser.stop()
        self.toggle_btn.config(text="● 启动", bg="#2e7d32",
                               activebackground="#388e3c")
        self.status.config(text="已停止", fg="#888")

    def _make_draggable(self, widget):
        def start(e):
            self._dx, self._dy = e.x, e.y
        def move(e):
            x = self.root.winfo_x() + e.x - self._dx
            y = self.root.winfo_y() + e.y - self._dy
            self.root.geometry(f"+{x}+{y}")
        widget.bind("<Button-1>", start)
        widget.bind("<B1-Motion>", move)
        for child in widget.winfo_children():
            if not isinstance(child, tk.Button):
                child.bind("<Button-1>", start)
                child.bind("<B1-Motion>", move)

    def _quit(self):
        self._save_config()
        self.presser.stop()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def _ensure_admin():
    """以管理员权限重新启动 (鼠标点击需要发往高权限窗口时需要)。"""
    try:
        if ctypes.windll.shell32.IsUserAnAdmin():
            return
    except Exception:
        return
    # 重新以管理员身份启动自身
    params = '"%s"' % os.path.abspath(__file__)
    rc = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", sys.executable, params, None, 1)
    if rc > 32:          # 提权成功, 退出当前非管理员实例
        sys.exit(0)
    # rc <= 32: 用户取消 UAC, 继续以普通权限运行 (键盘仍可用)


if __name__ == "__main__":
    _ensure_admin()
    App().run()
