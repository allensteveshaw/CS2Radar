"""Windows desktop launcher for the loopback-only dashboard."""
import asyncio
import ctypes
import msvcrt
import os
import queue
import socket
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import desktop_keys
import widget_launch

HOME = Path(os.environ["LOCALAPPDATA"]) / "CS2RadarDesktop"
STORE = HOME / "credentials.dpapi"
DATA = HOME / "data"
ICON = Path(__file__).with_name("radar.ico")
TITLE = "CS2Radar  ·  桌面控制台"
BG, CARD, FG, MUTED, TEAL = "#0d1622", "#172539", "#f4f8ff", "#a8bdda", "#5ce1c4"
FONT = "Microsoft YaHei UI"


def setup():
    HOME.mkdir(parents=True, exist_ok=True)
    lock = (HOME / "instance.lock").open("a+b")
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        user = ctypes.windll.user32
        user.FindWindowW.restype = ctypes.c_void_p
        window = user.FindWindowW(None, TITLE)
        if window:
            user.ShowWindow(ctypes.c_void_p(window), 9)
            user.SetForegroundWindow(ctypes.c_void_p(window))
        return None
    for name in ("CS2RADAR_DB", "CS2RADAR_DEMO", "CS2RADAR_PORT", "CS2RADAR_AI_MODEL",
                 "CS2RADAR_AI_BASE_URL", "CS2RADAR_HOST", "CS2RADAR_BACKUP_DIR"):
        os.environ.pop(name, None)
    os.environ["CS2RADAR_DATA_DIR"] = str(DATA)
    desktop_keys.keys.update(desktop_keys.read(STORE))
    return lock


def edit_credentials(root, target, apply):
    active = getattr(root, "dialog", None)
    if active and active.winfo_exists():
        active.lift()
        active.focus_force()
        return
    dialog = root.dialog = tk.Toplevel(root)
    dialog.title("连接行情" if target == "steamdt" else "设置 AI 解读")
    dialog.transient(root)
    dialog.grab_set()
    dialog.configure(bg=BG, padx=26, pady=20)
    dialog.resizable(False, False)
    previous = desktop_keys.read(STORE)
    is_ai = target == "ai"
    provider = tk.StringVar(value=previous.get("provider", "dashscope"))
    def label(text, color=FG, size=10):
        tk.Label(dialog, text=text, font=(FONT, size), bg=BG, fg=color, justify="left",
                 wraplength=420).pack(anchor="w", pady=6)
    label("可选 · DeepSeek 解读" if is_ai else "连接 SteamDT 行情", TEAL, 15)
    if is_ai:
        label("选择密钥来源。保存不收费，网页中手动启用并请求解读后才会调用。", MUTED)
        for value, text in (("dashscope", "阿里云百炼北京 · 通用按量密钥（1214）"), ("deepseek", "DeepSeek 官方 · 按量密钥（Flash）")):
            tk.Radiobutton(dialog, text=text, variable=provider, value=value, bg=BG, fg=MUTED,
                           activebackground=BG, activeforeground=FG, selectcolor=CARD,
                           font=(FONT, 10)).pack(anchor="w")
    else:
        label("在 SteamDT 登录后，打开个人中心 → API 管理，申请并复制 API Key。不要填写 Steam 密码。", MUTED)
        ttk.Button(dialog, text="查看官方申请说明 ↗", command=lambda: os.startfile("https://doc.steamdt.com/")).pack(anchor="w")
    label("粘贴新的 API Key 以替换已保存的密钥" if previous.get(target) else "粘贴 API Key")
    box = tk.Entry(dialog, show="●", width=43, bg=CARD, fg=FG, insertbackground=FG, font=(FONT, 11))
    box.pack(fill="x", ipady=7, pady=(0, 6))
    label("凭证由当前 Windows 账户加密保存。关闭窗口可取消。", MUTED, 9)
    def submit(clear=False):
        new = dict(previous)
        if clear:
            if not messagebox.askyesno("移除密钥", "从本机移除这一项密钥？其他配置将保留。", parent=dialog):
                return
            new.pop(target, None)
            if is_ai:
                new.pop("provider", None)
        else:
            value = box.get().strip().strip(chr(34)+chr(39)).strip()
            if value.lower().startswith("bearer "):
                value = value[7:].strip()
            if not value.isascii() or not value.isprintable() or " " in value or not 12 <= len(value) <= 4096 or "*" in value:
                messagebox.showwarning("请重新复制", "请粘贴完整密钥，去掉网址、空格和星号。", parent=dialog)
                return
            if is_ai and (not value.startswith("sk-") or value.startswith(("sk-sp-", "sk-cp-"))):
                messagebox.showwarning("密钥类型不符", "请使用对应平台的标准按量 API Key，套餐专用密钥不能在这里使用。", parent=dialog)
                return
            if not is_ai and value.startswith("sk-"):
                messagebox.showwarning("请核对来源", "这看起来像 AI 密钥。这里仅填写 SteamDT 个人中心的 API Key。", parent=dialog)
                return
            new[target] = value
            if is_ai:
                new["provider"] = provider.get()
        try:
            desktop_keys.save(STORE, new)
            apply(new)
        except Exception:
            messagebox.showerror("未能应用", "请检查本地目录权限和服务状态，重新打开软件。", parent=dialog)
            return
        dialog.destroy()
    ttk.Button(dialog, text="保存并应用", command=submit).pack(side="right", pady=10)
    if previous.get(target):
        ttk.Button(dialog, text="移除此密钥", command=lambda: submit(True)).pack(side="left", pady=10)
    box.bind("<Return>", lambda _: submit())
    dialog.lift()
    dialog.after(100, box.focus_force)


def run():
    root = tk.Tk()
    root.title(TITLE)
    root.iconbitmap(str(ICON))
    root.configure(bg=BG, padx=26, pady=22)
    root.resizable(False, False)
    root.option_add("*Font", (FONT, 10))
    events = queue.Queue()
    stopped = threading.Event()
    state = {}
    def label(text, color=FG, size=10, weight="normal"):
        el = tk.Label(root, text=text, bg=BG, fg=color, font=(FONT, size, weight), anchor="w")
        el.pack(fill="x", pady=3)
        return el
    label("CS2Radar", TEAL, 23, "bold")
    status = label("正在启动本机服务…", FG, 12)
    label("第一次使用？点「新手引导」。浏览器关闭后可从这里重新打开。", MUTED)
    row = tk.Frame(root, bg=BG)
    row.pack(fill="x", pady=(18, 12))
    def button(text, cmd, primary=False):
        btn = tk.Button(row, text=text, command=cmd, relief="flat", bd=0, cursor="hand2",
                        bg=TEAL if primary else CARD, fg=BG if primary else FG,
                        activebackground="#9aeede", activeforeground=BG, padx=15, pady=9)
        btn.pack(side="left", padx=(0, 7))
        return btn
    dashboard = button("打开看板", lambda: os.startfile(state["url"]), True)
    dashboard.configure(state="disabled")
    guide = button("新手引导", lambda: os.startfile(state["url"] + "start"))
    guide.configure(state="disabled")
    def open_widget():
        try:
            widget_launch.launch(state["port"])
            note.configure(text="桌面大盘已打开。右键面板可设置提醒或退出，双击切换极简模式。")
        except OSError:
            note.configure(text="大盘未启动。请先退出旧组件，再重试。源码版请先运行 widget\\build.cmd。")
    widget = button("桌面大盘", open_widget)
    widget.configure(state="disabled")
    button("数据目录", lambda: os.startfile(str(HOME)))
    def apply(new):
        app = state["app"]
        future = asyncio.run_coroutine_threadsafe(app.state.service.apply_desktop_settings(new), app.state.loop)
        note.configure(text="已保存，正在应用设置…")
        def check():
            if not future.done():
                root.after(250, check)
            elif future.exception():
                note.configure(text="未能立即应用，请重启程序后检查设置。")
            else:
                note.configure(text="已应用。请回到看板查看连接状态。")
        root.after(250, check)
    keys = tk.Frame(root, bg=BG)
    keys.pack(fill="x")
    for target, name in (("steamdt", "配置行情密钥"), ("ai", "配置 AI 密钥")):
        tk.Button(keys, text=name, command=lambda t=target: events.put(("edit", t)),
                  bg=BG, fg=TEAL, relief="flat", cursor="hand2").pack(side="left", padx=(0, 8))
    note = label("已内置中文图鉴。关闭本窗口会停止本机服务。", MUTED)
    def stop():
        stopped.set()
        status.configure(text="正在保存并停止服务…")
        dashboard.configure(state="disabled")
        widget.configure(state="disabled")
        if "server" in state:
            state["server"].should_exit = True
    root.protocol("WM_DELETE_WINDOW", stop)
    tk.Button(root, text="停止并退出", bg=BG, fg="#ffb397", relief="flat", cursor="hand2",
              activebackground=CARD, activeforeground=FG, command=stop).pack(anchor="e", pady=(10, 0))

    def serve():
        try:
            import uvicorn
            from cs2radar import config
            from cs2radar.app import create_app
            config.BACKUP_DIR = HOME / "backups"
            settings = config.Settings.default()
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                try:
                    sock.bind(("127.0.0.1", 8765))
                except OSError:
                    sock.bind(("127.0.0.1", 0))
                settings.port = sock.getsockname()[1]
                state["port"] = settings.port
                state["url"] = f"http://127.0.0.1:{settings.port}/"
                application = state["app"] = create_app(settings)
                application.state.request_dialog = lambda target: events.put(("edit", target))
                cfg = uvicorn.Config(application, host="127.0.0.1", port=settings.port, loop="asyncio",
                                     http="h11", ws="none", lifespan="on", access_log=False,
                                     log_config=None, timeout_graceful_shutdown=6)
                server = state["server"] = uvicorn.Server(cfg)
                if not stopped.is_set():
                    server.run(sockets=[sock])
                    if not server.started and not stopped.is_set():
                        raise RuntimeError("server startup")
        except BaseException as exc:
            events.put(("error", type(exc).__name__))
        finally:
            events.put(("done", ""))
    def poll():
        while not events.empty():
            kind, text = events.get()
            if kind == "done":
                root.destroy()
                return
            if kind == "edit":
                if not state.get("ready"):
                    note.configure(text="请等待服务启动后再配置。")
                else:
                    root.deiconify()
                    root.lift()
                    edit_credentials(root, text, apply)
            if kind == "error":
                messagebox.showerror("启动失败", "本机服务未能启动，请检查数据目录和端口。\n" + text, parent=root)
        if not stopped.is_set() and not state.get("ready") and getattr(state.get("server"), "started", False):
            state["ready"] = True
            dashboard.configure(state="normal")
            guide.configure(state="normal")
            widget.configure(state="normal")
            status.configure(text="●  服务运行中    " + state["url"])
            if "--no-browser" not in sys.argv:
                try:
                    os.startfile(state["url"])
                except OSError:
                    note.configure(text="请手动在浏览器输入上方地址。")
        root.after(180, poll)
    threading.Thread(target=serve, daemon=True).start()
    root.after(100, poll)
    root.mainloop()


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    try:
        handle = setup()
        if handle:
            run()
    except Exception as error:
        ctypes.windll.user32.MessageBoxW(None, "无法启动，请检查 Windows 用户权限和本地凭证。\n" +
                                        type(error).__name__, "CS2Radar", 16)
