"""Windows desktop launcher for the loopback-only dashboard."""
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


def edit_credentials(root):
    dialog = tk.Toplevel(root)
    dialog.title("本机 API 设置")
    dialog.transient(root)
    dialog.grab_set()
    dialog.configure(bg=BG, padx=25, pady=20)
    dialog.resizable(False, False)
    previous = desktop_keys.read(STORE)
    provider = tk.StringVar(value=previous.get("provider", "dashscope"))
    fields = {}
    def label(text, color=FG):
        tk.Label(dialog, text=text, font=(FONT, 10), bg=BG, fg=color).pack(anchor="w", pady=5)
    label("凭证由当前 Windows 用户加密保存，留空保留原值。", MUTED)
    for name, title in (("steamdt", "SteamDT 行情"), ("ai", "DeepSeek 按量 API")):
        label(title + ("   ·  已保存" if previous.get(name) else "   ·  未配置"))
        if name == "ai":
            for value, text in (("dashscope", "百炼北京  /  DeepSeek 1214"), ("deepseek", "DeepSeek 官方  /  Flash")):
                tk.Radiobutton(dialog, text=text, variable=provider, value=value, bg=BG, fg=MUTED,
                               activebackground=BG, activeforeground=FG, selectcolor=CARD,
                               font=(FONT, 10)).pack(anchor="w")
        box = tk.Entry(dialog, show="●", width=45, bg=CARD, fg=FG, insertbackground=FG, font=(FONT, 11))
        box.pack(fill="x", ipady=5, pady=(0, 8))
        fields[name] = box
    def submit(clear=False):
        if clear:
            if not messagebox.askyesno("移除凭证", "清除桌面版保存的两个密钥？重启后生效。", parent=dialog):
                return
            new = {}
        else:
            new = dict(previous)
            for name, box in fields.items():
                value = box.get().strip()
                if value:
                    if (not value.isascii() or not value.isprintable() or " " in value or len(value) < 12
                            or (name == "ai" and (not value.startswith("sk-") or value.startswith(("sk-sp-", "sk-cp-"))))):
                        messagebox.showwarning("无法保存", "请检查密钥格式。AI 仅支持通用按量 API。", parent=dialog)
                        return
                    new[name] = value
            if previous.get("ai") and provider.get() != previous.get("provider") and not fields["ai"].get().strip():
                messagebox.showwarning("需要新密钥", "更换 AI 供应商时请填写对应密钥。", parent=dialog)
                return
            new["provider"] = provider.get()
        try:
            desktop_keys.save(STORE, new)
        except Exception:
            messagebox.showerror("保存失败", "请检查当前用户对本地数据目录的写入权限。", parent=dialog)
            return
        dialog.destroy()
        messagebox.showinfo("已保存", "请停止并重新启动桌面版。AI 还需在网页设置中手动启用。", parent=root)
    ttk.Button(dialog, text="保存配置", command=submit).pack(side="right", pady=10)
    ttk.Button(dialog, text="清除凭证", command=lambda: submit(True)).pack(side="left", pady=10)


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
    label("关闭浏览器后仍会继续运行。退出此窗口可停止服务。", MUTED)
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
    button("配置密钥", lambda: edit_credentials(root))
    button("数据目录", lambda: os.startfile(str(HOME)))
    def download():
        catalog.configure(state="disabled")
        note.configure(text="正在从 GitHub 获取公共饰品目录，可继续使用看板。")
        def work():
            try:
                import build_item_catalog
                build_item_catalog.DATA = DATA
                build_item_catalog.main([])
                events.put(("catalog", "图鉴更新完成。请停止并重新打开程序以加载目录。"))
            except Exception:
                events.put(("catalog", "下载未完成，请检查 GitHub 网络连接后重试。"))
        threading.Thread(target=work, daemon=True).start()
    catalog = button("下载图鉴", download)
    note = label("已安装公共饰品图鉴" if (DATA / "item-catalog.json").is_file() else
                 "首次使用可下载图鉴，重启后支持中英文搜索和饰品图片。", MUTED)
    def stop():
        stopped.set()
        status.configure(text="正在保存并停止服务…")
        dashboard.configure(state="disabled")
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
                state["url"] = f"http://127.0.0.1:{settings.port}/"
                application = create_app(settings)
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
            if kind == "catalog":
                note.configure(text=text)
                catalog.configure(state="normal")
            if kind == "error":
                messagebox.showerror("启动失败", "本机服务未能启动，请检查数据目录和端口。\n" + text, parent=root)
        if not stopped.is_set() and not state.get("ready") and getattr(state.get("server"), "started", False):
            state["ready"] = True
            dashboard.configure(state="normal")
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
