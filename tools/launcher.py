#!/usr/bin/env python
"""data_dog 一键启动器：双击就跑起后端 + 仿真控制台 + 前端控制台。

三块服务怎么连、为什么是三个进程，见 tools/dev.sh 头部说明。**这里不重复实现
那套逻辑**，只负责三件事：挑空端口、把 dev.sh 拉起来、把状态显示出来。
单一事实来源仍然是 dev.sh，改启动行为只去改那一个文件。

为什么双击会"没反应"，以及这里怎么修
------------------------------------
`dev.sh` 遇到端口被占用时**刻意不自动杀进程**——那可能是别人没保存状态的调试
实例——所以它直接 exit 2。从资源管理器双击时那个黑窗口一闪就关，看起来像
什么都没发生。本机 8000 常年被别的项目占着（实测是一个 devmock），于是这条
路径几乎必然踩中。

这里的处置：**调 dev.sh 之前先把三个端口挑空**，并在日志里点名哪个默认端口
被占了、换成了哪个。冲突不再撞上，也不必去猜。

为什么不是 PyInstaller 打的 .exe
--------------------------------
PyInstaller 只能把这个启动器本身包成单文件；后端要的 `src/data_dog`、前端要的
`web/node_modules` 都还在磁盘上，打出来仍是个壳，反而多一份 100MB 产物要维护。
venv 里的 `pythonw.exe` 启动时不分配控制台窗口，双击后的观感与 exe 一致。
真要发单文件 exe，用 PyInstaller 包这一个文件即可，本文件逻辑不用改。

窗口关掉服务不停
----------------
三件套由 dev.sh 的守护进程持有，和这个窗口没有父子关系。关掉窗口后再双击
一次，会直接接上正在跑的那一套，不用重启。
"""

from __future__ import annotations

import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEV_SH = ROOT / "tools" / "dev.sh"
LOGDIR = ROOT / ".dev-logs"

DEFAULTS = {"api": 8000, "sim": 8099, "web": 3000}
LABELS = {"api": "后端 API", "sim": "仿真控制台", "web": "前端控制台"}

# pythonw 本身没有控制台，它再拉 bash 时 Windows 会**给 bash 新建一个黑窗口**。
# CREATE_NO_WINDOW 把这个窗口掐掉，否则双击后还是会有黑框闪一下。
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

BG = "#fbfbfd"
CARD = "#ffffff"
INK = "#1d1d1f"
MUTED = "#6e6e73"
LINE = "#e5e5ea"
ACCENT = "#6d4aff"
OK = "#34c759"
WARN = "#ff9f0a"
BAD = "#ff3b30"
IDLE = "#b0b0b8"


# ---- 环境探测 ---------------------------------------------------------------


def find_bash() -> str | None:
    """找到 Git for Windows 的 bash。

    **不能直接用 `shutil.which("bash")` 的结果当默认值**：Windows 自带
    `System32\\bash.exe` 是 WSL，它看不见 D:\\ 盘，在那里跑 dev.sh 会报
    `execvpe(/bin/bash) failed`。探到的路径含 system32 一律丢弃。
    """
    envs = (
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", ""),
    )
    for base in envs:
        if not base:
            continue
        cand = Path(base) / "Git" / "bin" / "bash.exe"
        if cand.is_file():
            return str(cand)
    found = shutil.which("bash")
    if found and "system32" not in found.lower():
        return found
    return None


def find_python() -> str:
    for rel in (".venv/Scripts/python.exe", ".venv/bin/python"):
        p = ROOT / rel
        if p.is_file():
            return str(p)
    return sys.executable


def port_free(port: int) -> bool:
    """这个端口现在有没有人监听。

    **不能用 bind 判。** Windows 的 bind 语义跟 Linux 不同：不加
    SO_EXCLUSIVEADDRUSE 时，第二个进程绑同一个端口会**静默成功**。实测
    `0.0.0.0:8000` 已有 node 在监听，另起一个 socket 去 bind 仍然返回成功——
    拿它当判据会永远得出"空闲"，避让逻辑就成了摆设。

    改用两条都过才叫空：
      1. `connect_ex` 打得通 = 有进程在监听（这是 dev.sh 里 port_busy 的做法）；
      2. netstat 里有该端口的 LISTENING 行 = 兜住"只绑了非回环网卡"的情况，
         那种情况下 127.0.0.1 连不上，但 0.0.0.0 一样会冲突。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        if s.connect_ex(("127.0.0.1", port)) == 0:
            return False

    if os.name != "nt":
        return True

    try:
        out = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True, timeout=10,
            creationflags=NO_WINDOW,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return True  # 查不了就别拦人，后面 dev.sh 自己还会再探一次
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4 or "LISTEN" not in line.upper():
            continue
        local = parts[1]
        if local.rsplit(":", 1)[-1] == str(port):
            return False
    return True


def pick_port(preferred: int, taken: set[int]) -> int:
    for cand in range(preferred, preferred + 80):
        if cand in taken or not port_free(cand):
            continue
        taken.add(cand)
        return cand
    raise RuntimeError(f"从 {preferred} 起连续 80 个端口都不可用")


def http_contains(url: str, needle: str, timeout: float) -> bool:
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError, ValueError):
        return False
    return needle in body


# ---- 界面 -------------------------------------------------------------------


class Launcher:
    def __init__(self, root) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.root = root
        self.q: queue.Queue = queue.Queue()

        self.bash = find_bash()
        self.python = find_python()
        self.ports: dict[str, int] = dict(DEFAULTS)
        self.state = "idle"
        self.alive = {"api": False, "sim": False, "web": False}
        self.proc: subprocess.Popen | None = None
        self._closing = False

        root.title("data_dog 一键启动")
        root.configure(bg=BG)
        root.geometry("780x620")
        root.minsize(680, 520)

        self._build()

        if self.bash is None:
            self._set_state("failed", "找不到 Git for Windows 的 bash")
            self._log(
                "✗ 没找到 Git for Windows 自带的 bash.exe。\n"
                "  装一个：https://git-scm.com/download/win\n"
                "  装完重开这个窗口即可。\n"
                "  注意：WSL 的 bash（C:\\Windows\\System32\\bash.exe）不能用，它看不见 D: 盘。\n"
            )
        elif not (ROOT / "web" / "node_modules").is_dir():
            self._set_state("failed", "前端依赖没装")
            self._log(
                "✗ web/node_modules 不存在。先装一次前端依赖：\n"
                "    cd web\n"
                "    npm install\n"
            )
        else:
            self._choose_ports()
            self._set_state("idle", "就绪，点「启动」")

        root.after(100, self._drain)
        threading.Thread(target=self._probe_worker, daemon=True).start()
        root.protocol("WM_DELETE_WINDOW", self._on_close)

    # -- 构建控件 ---------------------------------------------------------

    def _build(self) -> None:
        tk, ttk = self.tk, self.ttk

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG, foreground=INK,
                        font=("Microsoft YaHei UI", 10))
        style.configure("Card.TFrame", background=CARD)
        style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                        borderwidth=0, focusthickness=0, padding=(18, 8),
                        font=("Microsoft YaHei UI", 10, "bold"))
        style.map("Accent.TButton",
                  background=[("disabled", "#c9c0f5"), ("active", "#5a37f0")])
        style.configure("Plain.TButton", background="#f2f2f7", foreground=INK,
                        borderwidth=0, padding=(14, 8))
        style.map("Plain.TButton", background=[("disabled", "#f7f7fa"),
                                               ("active", "#e6e6ee")])

        pad = tk.Frame(self.root, bg=BG)
        pad.pack(fill="both", expand=True, padx=22, pady=20)

        head = tk.Frame(pad, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text="data_dog", bg=BG, fg=INK,
                 font=("Microsoft YaHei UI", 17, "bold")).pack(side="left")
        tk.Label(head, text="本地调试三件套", bg=BG, fg=MUTED,
                 font=("Microsoft YaHei UI", 10)).pack(side="left", padx=(10, 0), pady=(6, 0))

        self.banner = tk.Label(pad, text="", bg=BG, fg=MUTED, anchor="w",
                               font=("Microsoft YaHei UI", 11))
        self.banner.pack(fill="x", pady=(6, 14))

        card = tk.Frame(pad, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        card.pack(fill="x")

        self.rows: dict[str, dict] = {}
        for key in ("api", "sim", "web"):
            row = tk.Frame(card, bg=CARD)
            row.pack(fill="x", padx=16, pady=(14 if key == "api" else 8,
                                             14 if key == "web" else 0))
            dot = tk.Label(row, text="●", bg=CARD, fg=IDLE,
                           font=("Microsoft YaHei UI", 11))
            dot.pack(side="left")
            name = tk.Label(row, text=LABELS[key], bg=CARD, fg=INK, width=10,
                            anchor="w", font=("Microsoft YaHei UI", 10, "bold"))
            name.pack(side="left", padx=(8, 0))
            url = tk.Label(row, text="", bg=CARD, fg=ACCENT, anchor="w",
                           font=("Consolas", 10), cursor="hand2")
            url.pack(side="left", padx=(4, 0))
            url.bind("<Button-1>", lambda _e, k=key: self._open(k))
            self.rows[key] = {"dot": dot, "url": url}

        tk.Label(pad, text="日志", bg=BG, fg=MUTED, anchor="w",
                 font=("Microsoft YaHei UI", 9)).pack(fill="x", pady=(16, 4))

        logwrap = tk.Frame(pad, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        logwrap.pack(fill="both", expand=True)
        self.log = tk.Text(logwrap, bg=CARD, fg="#3a3a3c", bd=0, wrap="char",
                           font=("Consolas", 9), padx=12, pady=10,
                           insertbackground=CARD, state="disabled")
        sb = tk.Scrollbar(logwrap, command=self.log.yview, width=10)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)

        foot = tk.Frame(pad, bg=BG)
        foot.pack(fill="x", pady=(16, 0))

        self.btn_start = ttk.Button(foot, text="启动", style="Accent.TButton",
                                    command=self.start)
        self.btn_start.pack(side="left")
        self.btn_stop = ttk.Button(foot, text="停止", style="Plain.TButton",
                                   command=self.stop)
        self.btn_stop.pack(side="left", padx=(8, 0))
        self.btn_stop.state(["disabled"])
        ttk.Button(foot, text="打开控制台", style="Plain.TButton",
                   command=self._open_console).pack(side="left", padx=(8, 0))
        ttk.Button(foot, text="日志目录", style="Plain.TButton",
                   command=self._open_logdir).pack(side="left", padx=(8, 0))

    # -- 小工具 -----------------------------------------------------------

    def _log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _log_clear(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _set_state(self, state: str, text: str) -> None:
        self.state = state
        colour = {"idle": MUTED, "starting": WARN, "running": OK,
                  "stopping": WARN, "failed": BAD}.get(state, MUTED)
        self.banner.configure(text=text, fg=colour)

    def _choose_ports(self) -> None:
        taken: set[int] = set()
        moved = []
        for key in ("api", "sim", "web"):
            want = DEFAULTS[key]
            got = pick_port(want, taken)
            if got != want:
                moved.append(f"{want}→{got}")
            self.ports[key] = got

        for key in ("api", "sim", "web"):
            port = self.ports[key]
            shown = {
                "api": f"http://127.0.0.1:{port}/docs",
                "sim": f"http://127.0.0.1:{port}",
                "web": f"http://127.0.0.1:{port}",
            }[key]
            self.rows[key]["url"].configure(text=shown)

        if moved:
            self._log("· 端口自动避让：" + "、".join(moved)
                      + "（默认端口被别的程序占着，已跳过）\n")

    def _colour_rows(self) -> None:
        for key, on in self.alive.items():
            self.rows[key]["dot"].configure(fg=OK if on else IDLE)

    # -- 后台探针 ---------------------------------------------------------

    def _probe_worker(self) -> None:
        """一直跑着。探针本身是阻塞 IO，必须离开 UI 线程，否则窗口会假死。"""
        while not self._closing:
            ports = dict(self.ports)
            result = {}
            try:
                result["api"] = http_contains(
                    f"http://127.0.0.1:{ports['api']}/healthz", '"service"', 2.0)
                result["sim"] = http_contains(
                    f"http://127.0.0.1:{ports['sim']}/api/state", '"data_plane"', 3.0)
                # next dev 重编译时首页实测要 4.6s，给 8s：宁可慢，也别把
                # "正在编译"错报成"没起来"——那句错话会引导人去杀一个健康的进程。
                result["web"] = http_contains(
                    f"http://127.0.0.1:{ports['web']}/", "/_next/", 8.0)
            except Exception:
                result = {"api": False, "sim": False, "web": False}
            self.q.put(("probe", result))
            time.sleep(2.5)

    def _drain(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "probe":
                    self._on_probe(payload)
                elif kind == "log":
                    self._log(payload)
                elif kind == "proc":
                    self.proc = payload
                elif kind == "done":
                    self._on_start_done(payload)
                elif kind == "failed":
                    self._set_state("failed", str(payload))
                    self._log(f"✗ {payload}\n")
                    self.btn_start.state(["!disabled"])
                    self.btn_stop.state(["disabled"])
                elif kind == "stopped":
                    self._on_stop_done(payload)
        except queue.Empty:
            pass
        try:
            self.root.after(100, self._drain)
        except Exception:
            pass  # 窗口已销毁，定时器自然结束

    def _on_probe(self, result: dict) -> None:
        changed = result != self.alive
        self.alive = result
        if changed:
            self._colour_rows()

        up = all(result.values())
        if self.state in ("starting", "running"):
            if up:
                if self.state == "starting":
                    self._set_state("running", "全部就绪")
                    self._log("\n✓ 三件套已就绪\n")
                self.btn_start.state(["disabled"])
                self.btn_stop.state(["!disabled"])
            elif self.state == "running":
                self._set_state("starting", "有服务掉线，正在重连…")

    # -- 启动 / 停止 ------------------------------------------------------

    def start(self) -> None:
        if self.state in ("starting", "running", "stopping"):
            return
        if self.bash is None:
            self._set_state("failed", "找不到 bash")
            return

        self._log_clear()
        self._choose_ports()
        self._set_state("starting", "启动中…（首次要编译前端，约 40–60 秒）")
        self.btn_start.state(["disabled"])
        self.btn_stop.state(["!disabled"])

        env = os.environ.copy()
        env["PORT"] = str(self.ports["api"])
        env["SIM_PORT"] = str(self.ports["sim"])
        env["WEB_PORT"] = str(self.ports["web"])
        env["PY"] = self.python
        # 仿真器上报用的租户必须和前端查询用的租户是同一个值，否则数据确实
        # 落了库、控制台却永远显示空列表，看起来像接口坏了。
        env.setdefault("DD_WEB_TENANT", "tenant-demo")

        ports = dict(self.ports)
        self._log(f"→ 后端 {ports['api']} · 仿真 {ports['sim']} · 前端 {ports['web']}\n\n")

        threading.Thread(target=self._run_start, args=(env,), daemon=True).start()

    def _run_start(self, env: dict) -> None:
        if self.bash is None:
            self.q.put(("failed", "找不到 bash"))
            return
        try:
            proc = subprocess.Popen(
                [self.bash, str(DEV_SH), "start"],
                cwd=str(ROOT), env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                bufsize=0, creationflags=NO_WINDOW,
            )
        except OSError as exc:
            self.q.put(("failed", f"无法执行 dev.sh：{exc}"))
            return

        self.q.put(("proc", proc))
        assert proc.stdout is not None
        try:
            while True:
                chunk = proc.stdout.read(256)
                if not chunk:
                    break
                self.q.put(("log", chunk.decode("utf-8", "replace")))
        finally:
            proc.stdout.close()
        self.q.put(("done", proc.wait()))

    def _on_start_done(self, rc: int) -> None:
        if rc == 0:
            if all(self.alive.values()):
                self._set_state("running", "全部就绪")
                self._open("web")
            else:
                # dev.sh 说成功但探针还没通过：多半是刚返回到就绪之间有几秒差。
                self._set_state("starting", "等待服务应答…")
                self.btn_stop.state(["!disabled"])
        else:
            self._set_state("failed", f"启动失败（dev.sh exit={rc}）")
            self._log(f"\n✗ dev.sh 退出码 {rc}。上面的日志里通常已写明原因。\n")
            self.btn_start.state(["!disabled"])
            self.btn_stop.state(["!disabled"])

    def stop(self) -> None:
        if self.state == "stopping" or self.bash is None:
            return
        self._set_state("stopping", "正在停止…")
        self.btn_stop.state(["disabled"])

        env = os.environ.copy()
        env["PORT"] = str(self.ports["api"])
        env["SIM_PORT"] = str(self.ports["sim"])
        env["WEB_PORT"] = str(self.ports["web"])
        env["PY"] = self.python

        bash = self.bash

        def work() -> None:
            try:
                proc = subprocess.run(
                    [bash, str(DEV_SH), "stop"],
                    cwd=str(ROOT), env=env, capture_output=True,
                    creationflags=NO_WINDOW, timeout=90,
                )
                out = proc.stdout.decode("utf-8", "replace")
                err = proc.stderr.decode("utf-8", "replace")
                self.q.put(("log", out + err))
                self.q.put(("stopped", proc.returncode))
            except (OSError, subprocess.TimeoutExpired) as exc:
                self.q.put(("stopped", exc))

        threading.Thread(target=work, daemon=True).start()

    def _on_stop_done(self, rc) -> None:
        # dev.sh stop 在"端口仍被占着"时会 exit 1，并把是哪几个端口打进了日志。
        # 那不是这里的错，照实说成停完了反而误导，所以分开报。
        if rc == 0:
            self._set_state("idle", "已停止")
        elif isinstance(rc, int):
            self._set_state("failed", f"停止未完成（dev.sh exit={rc}），端口可能仍被占着")
        else:
            self._set_state("failed", f"停止时出错：{rc}")
        self.btn_start.state(["!disabled"])
        self.btn_stop.state(["disabled"])

    # -- 打开入口 ---------------------------------------------------------

    def _open(self, key: str) -> None:
        port = self.ports[key]
        url = {"api": f"http://127.0.0.1:{port}/docs",
               "sim": f"http://127.0.0.1:{port}",
               "web": f"http://127.0.0.1:{port}"}[key]
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()

    def _open_console(self) -> None:
        self._open("web")

    def _open_logdir(self) -> None:
        if os.name == "nt":
            subprocess.Popen(["explorer.exe", str(LOGDIR)])

    # -- 关窗 -------------------------------------------------------------

    def _on_close(self) -> None:
        if self._closing:
            return
        self._closing = True

        from tkinter import messagebox

        if self.state in ("running", "starting"):
            answer = messagebox.askyesnocancel(
                "服务还在跑",
                "三件套仍在后台运行。\n\n"
                "是 —— 停掉服务再关窗口\n"
                "否 —— 让服务继续跑，只关窗口\n"
                "取消 —— 不关了",
                parent=self.root,
            )
            if answer is None:
                self._closing = False
                return
            if answer:
                self.stop()
                # 等到状态真的落到 idle（或超时）再关，别在 taskkill 半路把窗口
                # 拆了——那时 dev.sh stop 刚发出去，谁也说不清停没停。
                self._set_state("stopping", "正在停止，停完自动关闭…")
                self.root.after(200, self._wait_then_close)
                return
        self.root.destroy()

    def _wait_then_close(self, waited: float = 0.0) -> None:
        if self.state in ("idle", "failed") or waited > 60:
            self.root.destroy()
            return
        self.root.after(300, lambda: self._wait_then_close(waited + 0.3))


def main() -> None:
    import tkinter as tk

    try:
        from ctypes import windll

        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    # 双击入口是个 .bat，它调的是 pythonw.exe；可要是谁手滑用 python.exe 跑了，
    # 后面只要有一个 exception，黑窗口就会跟着一起关，什么都看不到。
    if os.name == "nt" and sys.stdout is not None:
        crash = LOGDIR / "launcher-crash.log"
        LOGDIR.mkdir(exist_ok=True)

        def dump(exc_type, exc, tb):
            import traceback

            text = "".join(traceback.format_exception(exc_type, exc, tb))
            crash.write_text(text, encoding="utf-8")
            try:
                from tkinter import messagebox

                messagebox.showerror(
                    "启动器出错",
                    f"{exc_type.__name__}: {exc}\n\n详情已写入\n{crash}",
                )
            except Exception:
                pass

        sys.excepthook = dump

    root = tk.Tk()
    Launcher(root)
    root.mainloop()


if __name__ == "__main__":
    main()
