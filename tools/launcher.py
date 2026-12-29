"""Local service picker. Run with the project Python, independently of the three services."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
PORT = 8790
PORTS = {"web": 3000, "api": 8000, "sim": 8099}
PAGE = Path(__file__).with_name("launcher.html")
LOGS = ROOT / ".dev-logs"
IDENTITY = b"data_dog.local.launcher.v1"
WEB_DIST = ".next-launch"
_CHUNK = re.compile(
    rb'<script\b[^>]*?\ssrc=["\'](/_next/static/chunks/'
    rb'(webpack|main-app|app/layout|app/(?:login/)?page)(?:-[a-f0-9]+)?\.js)(?:\?[^"\']*)?["\']'
)


def fetch(port: int, path: str, timeout: float = 3) -> tuple[int, bytes]:
    # Do not send local probes to a configured HTTP proxy or follow redirects.
    conn = HTTPConnection(HOST, port, timeout=timeout)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, response.read(256 * 1024)
    finally:
        conn.close()


def available(port: int) -> bool:
    with socket.socket() as sock:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((HOST, port))
            return True
        except OSError:
            return False


def production_web_ready(web: Path) -> bool:
    """Only reuse a completed local build. Never share the active developer cache."""
    dist = web / WEB_DIST
    try:
        marker = dist / "BUILD_ID"
        if not marker.read_text(encoding="utf8").strip():
            return False
        config = json.loads((dist / "required-server-files.json").read_bytes())["config"]
        if config.get("distDir") != WEB_DIST or config.get("output") in {"standalone", "export"}:
            return False
        if not (dist / "server/app/page.js").is_file() or not (dist / "routes-manifest.json").is_file():
            return False
        if not any((dist / "static/chunks").glob("main-app-*.js")):
            return False
        built = marker.stat().st_mtime_ns
        for path in web.iterdir():
            if path.name in {"app", "components", "lib", "public", "devmock"}:
                # Include directories to detect a removed or renamed source.
                if path.stat().st_mtime_ns > built or any(
                    p.stat().st_mtime_ns > built for p in path.rglob("*")
                ):
                    return False
            elif path.name != "next-env.d.ts" and (
                path.suffix in {".ts", ".tsx", ".js", ".mjs", ".json"} or path.name.startswith(".env")
            ) and path.stat().st_mtime_ns > built:
                return False
        return True
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return False


def web_scripts_ready(port: int, html: bytes) -> bool:
    """A 200 HTML shell without a usable Next client cannot handle clicks."""
    scripts = {name: path for path, name in _CHUNK.findall(html)}
    if b"main-app" not in scripts:
        return False
    for path in scripts.values():
        # Never follow redirects or request arbitrary URLs from the HTML.
        conn = HTTPConnection(HOST, port, timeout=1.5)
        try:
            conn.request("HEAD", path.decode("ascii"))
            response = conn.getresponse()
            if response.status != 200 or response.headers.get_content_type() not in {
                "application/javascript", "text/javascript",
            } or response.getheader("Content-Length") == "0":
                return False
        except (OSError, HTTPException):
            return False
        finally:
            conn.close()
    return True


def probe(key: str) -> str:
    port = PORTS[key]
    if available(port):
        return "off"
    try:
        if key == "web":
            code, body = fetch(port, "/", timeout=12)
            if code in {301, 302, 303, 307, 308}:
                # Login middleware can protect the homepage. Never follow an arbitrary Location.
                code, body = fetch(port, "/login", timeout=6)
            if code == 200 and b"/_next/" in body and "遥测故障调查台".encode() in body:
                return "ready" if web_scripts_ready(port, body) else "assets"
        elif key == "api":
            code, body = fetch(port, "/healthz")
            if code == 200 and json.loads(body).get("service") == "data-dog":
                code, body = fetch(port, "/readyz")
                if code == 200 and json.loads(body).get("status") == "ready":
                    return "ready"
                return "unready"
        else:
            code, body = fetch(port, "/api/state")
            data = json.loads(body)
            if (
                code == 200
                and isinstance(data, dict)
                and {"data_plane", "frame", "postures"} <= data.keys()
            ):
                if data.get("running") is not True:
                    return "stopped"
                try:
                    code, body = fetch(port, "/api/faults")
                    catalog = json.loads(body)
                    if code != 200 or not all(
                        isinstance(catalog.get(k), list) and catalog[k] for k in ("faults", "postures")
                    ):
                        return "catalog"
                except (OSError, HTTPException, ValueError, AttributeError):
                    return "catalog"
                # A live simulation can have a frozen last frame after the renderer
                # ran out of memory. Keep the controls accessible for recovery.
                frame = data["frame"]
                if not isinstance(frame, dict):
                    return "render"
                if frame.get("error"):
                    return "memory" if "MemoryError" in str(frame["error"]) else "render"
                return "ready"
    except (OSError, HTTPException, ValueError, AttributeError):
        pass
    return "busy"


def spawn(key: str) -> subprocess.Popen:
    env = os.environ.copy()
    env.update(PYTHONUTF8="1", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
    cwd = ROOT
    python = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if key == "api":
        # The interactive bootstrap creates this per-user directory. An
        # incomplete explicit configuration must fail closed at the API.
        if (env.get("LOCALAPPDATA") and "DD_ADMIN_DIR" not in env
                and "DD_ADMIN_TENANT" not in env):
            site = Path(env["LOCALAPPDATA"]) / "DataDog" / "tenant-demo"
            if site.is_dir():
                env.update(DD_ADMIN_DIR=str(site), DD_ADMIN_TENANT="tenant-demo")
        env.update(
            DD_SERVICE_HOST=HOST,
            DD_SERVICE_PORT=str(PORTS[key]),
            DD_SERVICE_WORKERS="1",
            DD_DATABASE_URL="sqlite:///" + (ROOT / "data_dog.db").as_posix(),
            DD_INVESTIGATE_OFFLINE="1",
            DD_AUTO_MIGRATE="0",
        )
        command = [str(python), "-m", "data_dog.service"]
    elif key == "sim":
        command = [
            str(python),
            "-m",
            "data_dog.go2_sim.server",
            "--host",
            HOST,
            "--port",
            str(PORTS[key]),
            "--frame-hz",
            "2",
        ]
    elif key == "web":
        cwd = ROOT / "web"
        node = shutil.which("node")
        next_cli = cwd / "node_modules/next/dist/bin/next"
        if not node or not next_cli.is_file():
            raise FileNotFoundError("请检查 Node.js 和 web 目录的依赖")
        env.update(
            DD_WEB_API_BASE_URL=f"http://{HOST}:{PORTS['api']}",
            DD_WEB_TENANT=env.get("DD_ADMIN_TENANT", "tenant-demo"),
            DD_WEB_ALLOW_ANONYMOUS="1",
            NEXT_TELEMETRY_DISABLED="1",
            # Next dev keeps compiled routes in memory while switching between workspaces.
            NODE_OPTIONS="--max-old-space-size=1536",
            RAYON_NUM_THREADS="2",
            UV_THREADPOOL_SIZE="2",
        )
        if env.get("DD_API_KEY"):
            env["DD_WEB_API_KEY"] = env["DD_API_KEY"]
        if production_web_ready(cwd):
            env["NEXT_DIST_DIR"] = WEB_DIST
            mode = "start"
        else:
            # Even an inherited override must not let next dev overwrite a production build.
            env.pop("NEXT_DIST_DIR", None)
            mode = "dev"
        command = [node, str(next_cli), mode, "-H", HOST, "-p", str(PORTS[key])]
    else:
        raise ValueError(key)
    LOGS.mkdir(exist_ok=True)
    with (LOGS / f"launcher-{key}.log").open("wb") as log:
        return subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
        )


class Service:
    """Serialize checks and clicks for one service, without blocking the other two."""

    def __init__(self, key: str):
        self.key = key
        self.lock = threading.Lock()
        self.child: subprocess.Popen | None = None
        self.started = 0.0
        self.error = ""

    def check(self, start: bool = False) -> dict:
        with self.lock:
            state = probe(self.key)
            if state == "off" and self.error:
                state = "failed"
            elif state in {"ready", "render", "memory"}:
                self.error = ""
            detail = self.error if state == "failed" else ""
            if self.child is not None:
                if self.child.poll() is not None:
                    if state == "off" and self.child.returncode:
                        state = "failed"
                        detail = f"进程退出，详见 .dev-logs/launcher-{self.key}.log"
                    elif state in {"ready", "render", "memory"}:
                        self.child = None
                elif state in {"off", "busy", "unready", "failed"}:
                    state = "starting" if time.monotonic() - self.started < 150 else "slow"
            if start and state in {"off", "failed"}:
                try:
                    self.child = spawn(self.key)
                    self.error = ""
                    self.started = time.monotonic()
                    state, detail = "starting", ""
                except OSError as exc:
                    self.error = str(exc)
                    state, detail = "failed", self.error
            return {"state": state, "detail": detail, "port": PORTS[self.key]}


DRILLS = {
    "stress": "fleet_stress.py", "recovery": "fleet_recovery_drill.py",
    "trial": "fleet_single_trial.py",
}
DRILL_SECONDS = 5
TRIAL_SECONDS = 10
SOAK_SECONDS = 30


def trial_outcome(report: dict, returncode: int) -> dict:
    """Export just the bounded v1 simulation report, never arbitrary child output."""
    names = ("nominal", "offset", "gap", "hot")
    cases, soak = report.get("cases"), report.get("soak")
    if (report.get("schema") != "data_dog.single_trial.v1"
            or report.get("serial") != "SIM-TRIAL-01" or report.get("source") != "simulation"
            or report.get("hz") != 5 or report.get("seconds") != TRIAL_SECONDS
            or not isinstance(cases, list) or len(cases) != len(names)
            or not isinstance(soak, dict) or soak.get("mode") != "accelerated"
            or soak.get("simulated_seconds") != SOAK_SECONDS):
        raise ValueError("invalid simulation report")

    def fields(row: dict, counts: str, flags: str, numbers: str) -> dict:
        values = {}
        for k in counts.split():
            x = row.get(k)
            if type(x) is not int or not 0 <= x <= 1_000_000:
                raise ValueError("invalid count")
            values[k] = x
        for k in flags.split():
            if type(row.get(k)) is not bool:
                raise ValueError("invalid status")
            values[k] = row[k]
        for k in numbers.split():
            x = row.get(k)
            if k in row and x is None and k in {"delay_s", "max_abs_temperature_bias_c"}:
                values[k] = None
            elif type(x) in (int, float) and 0 <= x <= 1_000_000:
                values[k] = x
            else:
                raise ValueError("invalid measurement")
        return values

    clean = []
    for name, row in zip(names, cases, strict=True):
        if not isinstance(row, dict) or row.get("scenario") != name:
            raise ValueError("unexpected scenario")
        item = fields(row, "frames expected unique missing duplicates clock_errors calibration_outliers",
                      "ok current_available detected", "coverage max_abs_temperature_bias_c delay_s")
        if (item["frames"] != TRIAL_SECONDS * 5 or item["expected"] != item["frames"] * 12
                or item["missing"] + item["unique"] != item["expected"] or item["coverage"] > 1):
            raise ValueError("inconsistent sample counts")
        clean.append({"scenario": name, **item})
    summary = fields(soak, "simulated_seconds expected stored duplicates missing restarts",
                     "ok", "elapsed_seconds")
    summary["mode"] = "accelerated"
    ok = all(c["ok"] for c in clean) and summary["ok"]
    if report.get("ok") is not ok or returncode != int(not ok):
        raise ValueError("inconsistent result")
    return {
        "state": "passed" if ok else "failed",
        "metrics": {"checks": sum(c["ok"] for c in clean),
                    "rows": summary["stored"], "restarts": summary["restarts"]},
        "trial": {"schema": report["schema"], "serial": report["serial"], "source": "simulation",
                  "ok": ok, "seconds": TRIAL_SECONDS, "hz": 5, "cases": clean, "soak": summary},
    }


def drill_metrics(kind: str, report: dict) -> dict:
    # Keep this public response small. Never forward child stdout, environment or paths.
    if kind == "stress":
        replay = report.get("replay")
        values = {
            "expected": report.get("target_events"),
            "accepted": report.get("accepted"),
            "rows": report.get("rows"),
            "duplicates": replay.get("duplicates") if isinstance(replay, dict) else None,
            "events_per_second": report.get("throughput_events_per_second"),
            "p95_ms": report.get("batch_p95_ms"),
        }
    else:
        stored = report.get("stored")
        stored = stored if isinstance(stored, dict) else {}
        values = {
            "queued": report.get("queued"),
            "replayed": stored.get("replayed"),
            "live": stored.get("live"),
            "rows": stored.get("rows"),
            "duplicates": report.get("duplicates"),
            "pending": report.get("remaining"),
            "dropped": report.get("dropped"),
        }
    metrics = {name: value for name, value in values.items()
               if type(value) in (int, float) and math.isfinite(value) and value >= 0}
    if report.get("ok") is True and len(metrics) != len(values):
        raise ValueError("incomplete report")
    return metrics


def run_drill(kind: str, devices: int) -> dict:
    script = ROOT / "tools" / DRILLS[kind]
    python = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        python = Path(sys.executable)
    if kind == "trial" and devices != 1:
        raise ValueError("single device required")
    args = (["--seconds", str(TRIAL_SECONDS), "--soak-seconds", str(SOAK_SECONDS)]
            if kind == "trial" else ["--devices", str(devices), "--seconds", str(DRILL_SECONDS)])
    cmd = [str(python), str(script), *args, "--json"]
    with tempfile.TemporaryDirectory(prefix="data-dog-drill-") as directory:
        root = Path(directory)
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "PATH", "COMSPEC", "PATHEXT")
               if k in os.environ}
        env.update(
            PYTHONUTF8="1", PYTHONNOUSERSITE="1", PYTHONPATH=str(ROOT / "src"),
            TEMP=directory, TMP=directory, TMPDIR=directory,
            DD_DATABASE_URL="sqlite:///" + (root / "drill.db").as_posix(),
            DD_FLEET_SPOOL_DIR=str(root / "spool"), DD_INVESTIGATE_OFFLINE="1",
            DD_NOTIFY_ENABLED="0", DD_STREAM_ENABLED="0", DD_AUTO_MIGRATE="0",
            OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
        )
        result = subprocess.run(
            cmd, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=180, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        report = json.loads(result.stdout)
        if not isinstance(report, dict):
            raise ValueError("invalid report")
        if kind == "trial":
            return trial_outcome(report, result.returncode)
        metrics = drill_metrics(kind, report)
        expected = devices * (DRILL_SECONDS * 5 + int(kind == "recovery")) * 12
        passed = result.returncode == 0 and report.get("ok") is True and metrics.get("rows") == expected
        outcome = {"state": "passed" if passed else "failed", "metrics": metrics}
        if not metrics:
            outcome["error"] = "演练未产生有效指标，请检查项目依赖或运行命令行诊断。"
        return outcome


class Drill:
    """Only one short local run at a time, independent of the three service locks."""

    def __init__(self):
        self.lock = threading.Lock()
        self.result = {"state": "idle"}

    def status(self) -> dict:
        with self.lock:
            return dict(self.result)

    def start(self, kind: str, devices: int) -> tuple[int, dict]:
        with self.lock:
            if self.result["state"] == "running":
                return 409, dict(self.result)
            self.result = {"state": "running", "kind": kind, "devices": devices,
                           "seconds": TRIAL_SECONDS if kind == "trial" else DRILL_SECONDS,
                           "started_at": time.time()}
            try:
                threading.Thread(target=self._work, args=(kind, devices), daemon=True).start()
            except RuntimeError:
                self.result.update(state="failed", error="无法创建演练任务，请稍后重试。")
                return 503, dict(self.result)
            return 202, dict(self.result)

    def _work(self, kind: str, devices: int):
        start = time.monotonic()
        try:
            outcome = run_drill(kind, devices)
        except subprocess.TimeoutExpired:
            outcome = {"state": "failed", "error": "已达到 180 秒限时，请减少设备数后重试。"}
        except (OSError, ValueError, OverflowError, RecursionError, subprocess.SubprocessError):
            outcome = {"state": "failed", "error": "未能读取演练报告，请检查项目依赖和临时目录。"}
        with self.lock:
            self.result.update(outcome, elapsed_s=round(time.monotonic() - start, 2))


def local_database_ready(path: Path) -> bool:
    if not path.is_file() or not os.access(path, os.R_OK | os.W_OK):
        return False
    try:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            return db.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('alerts','candidates')"
            ).fetchone()[0] == 2
        finally:
            db.close()
    except (OSError, sqlite3.Error):
        return False


def environment(services) -> dict:
    """Inspect only the local API and web prerequisites. Never send probe bodies to the page."""
    api = services["api"].check()["state"]
    web = services["web"].check()["state"]
    python = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    database = ROOT / "data_dog.db"
    next_cli = ROOT / "web/node_modules/next/dist/bin/next"
    try:
        free = shutil.disk_usage(ROOT).free // (1024 * 1024)
    except OSError:
        free = None
    checks = []

    def add(name, ok, note):
        checks.append({"name": name, "ok": bool(ok), "note": note})

    for name, key, state in (("后端 API", "api", api), ("前端控制台", "web", web)):
        note = {"ready": "已就绪", "starting": "启动中", "off": "端口空闲",
                "assets": "前端交互脚本不可用，请核对构建和日志",
                "failed": "可重试", "unready": "依赖未就绪"}.get(state, "请核对端口占用或超时")
        add(f"{name} · {PORTS[key]}", state in {"off", "ready", "starting", "failed"}, note)
    if api != "ready":
        add("项目 Python", python.is_file() and os.access(python, os.X_OK), "需要项目虚拟环境")
        add("本地 SQLite", local_database_ready(database),
            "需已初始化且可读写，启动台不执行迁移")
    if web != "ready":
        add("Node.js 与 Next.js", shutil.which("node") and next_cli.is_file(), "需要本机前端依赖")
    add("启动日志", os.access(LOGS if LOGS.exists() else ROOT, os.W_OK)
        and (not LOGS.exists() or LOGS.is_dir()), "需要可写目录")
    add("磁盘空间", free is not None and free > 0, f"剩余 {free} MiB" if free is not None else "无法读取")
    return {"ok": all(row["ok"] for row in checks), "checks": checks}


class WorkspaceStartup:
    """A single bounded launch attempt. Independent service buttons retain their own locks."""

    def __init__(self, services):
        self.services = services
        self.lock = threading.Lock()
        self.result = {"state": "idle", "note": ""}

    def status(self):
        with self.lock:
            return dict(self.result)

    def start(self):
        with self.lock:
            if self.result["state"] == "running":
                return 409, dict(self.result)
            self.result = {"state": "running", "note": "正在检查启动条件"}
            try:
                threading.Thread(target=self._work, daemon=True).start()
            except RuntimeError:
                self.result = {"state": "failed", "note": "无法创建启动任务，请稍后重试"}
                return 503, dict(self.result)
            return 202, dict(self.result)

    def _set(self, state, note, checks):
        with self.lock:
            self.result = {"state": state, "note": note, "checks": checks}

    def _work(self):
        checks = []
        try:
            result = environment(self.services)
            checks = result["checks"]
            if not result["ok"]:
                self._set("failed", "环境自检未通过，未启动新服务", checks)
                return
            for key, label in (("api", "后端 API"), ("web", "前端控制台")):
                self._set("running", "正在等待" + label + "就绪", checks)
                service = self.services[key]
                end = time.monotonic() + 150
                state = service.check(start=True)["state"]
                while state in {"starting", "unready", "assets"} and time.monotonic() < end:
                    time.sleep(1.5)
                    state = service.check()["state"]
                if state != "ready":
                    self._set("failed", label + "未就绪，已停止后续步骤。请核对服务状态。", checks)
                    return
            self._set("passed", "后端 API 与前端控制台均已就绪", checks)
        except Exception:
            self._set("failed", "启动检查异常，请检查本机依赖和服务日志", checks)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # pythonw has no stderr

    def reply(self, code: int, body: bytes = b"", mime: str = "text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "img-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self, start: bool):
        host = f"{HOST}:{self.server.server_port}"
        if self.headers.get("Host") != host:
            return self.reply(403)
        if start:
            if (
                self.headers.get("Origin") != "http://" + host
                or self.headers.get("X-Data-Dog") != "launcher"
            ):
                return self.reply(403)
        elif self.path == "/":
            return self.reply(200, PAGE.read_bytes(), "text/html")
        elif self.path == "/identity":
            return self.reply(200, IDENTITY)
        elif self.path == "/environment":
            try:
                report = environment(self.server.services)
            except Exception:
                return self.reply(503, b'{"ok":false}', "application/json")
            return self.reply(200, json.dumps(report).encode(), "application/json")
        elif self.path == "/workspace":
            return self.reply(200, json.dumps(self.server.workspace.status()).encode(), "application/json")
        elif self.path == "/drills":
            return self.reply(200, json.dumps(self.server.drill.status()).encode(), "application/json")
        if start and self.path == "/workspace/start":
            code, task = self.server.workspace.start()
            return self.reply(code, json.dumps(task).encode(), "application/json")
        if start and self.path.startswith("/drills/"):
            parts = self.path.split("/")
            if len(parts) != 4 or parts[2] not in DRILLS or parts[3] not in {"1", "5", "10"}:
                return self.reply(404)
            if parts[2] == "trial" and parts[3] != "1":
                return self.reply(404)
            code, task = self.server.drill.start(parts[2], int(parts[3]))
            return self.reply(code, json.dumps(task).encode(), "application/json")
        prefix = "/start/" if start else "/status/"
        service = self.server.services.get(self.path.removeprefix(prefix))
        if not self.path.startswith(prefix) or service is None:
            return self.reply(404)
        result = service.check(start)
        if result["state"] == "failed":
            result["detail"] = "启动失败，请检查本机依赖和服务日志。"
        self.reply(200, json.dumps(result).encode(), "application/json")

    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)


class Launcher(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, port: int = PORT):
        self.services = {key: Service(key) for key in PORTS}
        self.workspace = WorkspaceStartup(self.services)
        self.drill = Drill()
        super().__init__((HOST, port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    url = f"http://{HOST}:{PORT}/"
    try:
        server = Launcher()
    except OSError:
        try:
            existing = fetch(PORT, "/identity") == (200, IDENTITY)
        except (HTTPException, OSError):
            existing = False
        if not existing:
            message = f"无法使用本机端口 {PORT}，请检查端口占用。"
            if os.name == "nt" and sys.stderr is None:
                import ctypes

                ctypes.windll.user32.MessageBoxW(None, message, "Data Dog", 16)
            raise SystemExit(message) from None
        if not args.no_browser:
            webbrowser.open(url)
        return
    with server:
        if not args.no_browser:
            webbrowser.open(url)
        server.serve_forever()


if __name__ == "__main__":
    main()
