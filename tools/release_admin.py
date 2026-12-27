"""Offline Data Dog deployment selector. No package code or service commands are executed."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import zipfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}")
DIGEST = re.compile("[0-9a-f]{64}")
SCHEMA = "data_dog.releases.v1"
LIMIT = 512 * 1024 * 1024


class ReleaseError(Exception):
    pass


def require(ok, message="发布信息无效，操作已停止"):
    if not ok:
        raise ReleaseError(message)


def plain(path: Path, directory=False):
    info = path.lstat()
    require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    require(stat.S_ISDIR(info.st_mode) if directory else
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return path


def root_dir(path: Path) -> Path:
    require(path.is_absolute() and ".." not in path.parts, "请指定独立发布目录的绝对路径")
    for part in [*reversed(path.parents), path]:
        plain(part, directory=True)
    root = path.resolve(strict=True)
    require(root != SOURCE and SOURCE not in root.parents and root not in SOURCE.parents,
            "发布目录必须独立于运行中的项目")
    return root


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with plain(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def tree_digest(path: Path) -> str:
    """Include names and bytes, detect added files and refuse links at every depth."""
    items = {}
    plain(path, directory=True)

    def visit(folder):
        for child in folder.iterdir():
            if child.is_dir():
                visit(plain(child, directory=True))
            else:
                items[child.relative_to(path).as_posix()] = digest(child)

    visit(path)
    return hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()


def unpack(archive: Path, dest: Path, version: str, expected: str):
    require(VERSION.fullmatch(version) and DIGEST.fullmatch(expected), "版本号或 SHA-256 格式错误")
    require(plain(archive).stat().st_size <= LIMIT, "压缩包超过 512 MiB")
    # Inspect the same private copy whose digest was checked against the operator's trusted value.
    with tempfile.TemporaryFile(dir=dest.parent) as snapshot:
        hasher = hashlib.sha256()
        with archive.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                require(snapshot.tell() + len(block) <= LIMIT)
                snapshot.write(block)
                hasher.update(block)
        require(hasher.hexdigest() == expected, "离线包 SHA-256 不匹配")
        with zipfile.ZipFile(snapshot) as package:
            entries = package.infolist()
            require(len(entries) <= 8192 and sum(i.file_size for i in entries) <= LIMIT,
                    "离线包超出解包限制")
            seen = set()
            for info in entries:
                name = info.filename.removesuffix("/")
                parts = name.split("/")
                kind = stat.S_IFMT(info.external_attr >> 16)
                require(info.orig_filename == info.filename and len(name) <= 220
                        and not info.flag_bits & 1 and kind in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG)
                        and info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        and name.casefold() not in seen, "不支持重复、加密、链接或特殊条目")
                seen.add(name.casefold())
                for part in parts:
                    require(part and not part.endswith((" ", "."))
                            and not re.search(r'[\\:*?"<>|\x00-\x1f]', part)
                            and not re.fullmatch(r"(?i:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])",
                                                 part.split(".")[0].rstrip())
                            and part.lower() not in {".git", ".env", ".venv", "node_modules"}
                            and (not part.lower().startswith(".env.") or part.lower().endswith(".example"))
                            and not part.lower().endswith((".db", ".sqlite", ".sqlite3", ".key", ".pfx")),
                            "离线包包含不允许的文件名或目录")
                target = dest.joinpath(*parts)
                require(target.resolve().is_relative_to(dest))
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with package.open(info) as src, target.open("xb") as out:
                    shutil.copyfileobj(src, out, length=1024 * 512)
                    require(out.tell() == info.file_size)

    source = dest / "src/data_dog/__init__.py"
    web = dest / "web/package.json"
    require(all(p.is_file() and 0 < p.stat().st_size < 1024 * 1024 for p in (
        source, web, dest / "src/data_dog/service/__main__.py", dest / "alembic.ini",
    )) and any((dest / "alembic/versions").glob("*.py")), "缺少应用、控制台或迁移文件")
    versions = re.findall(r'''(?m)^__version__\s*=\s*['"]([^'"]+)['"]\s*$''',
                          source.read_text(encoding="utf-8"))
    require(versions == [version] and json.loads(web.read_text(encoding="utf-8"))["version"] == version,
            "指定版本与应用或控制台版本不一致")
    return tree_digest(dest)


def read_state(root):
    state_file = plain(root / "state.json")
    require(state_file.stat().st_size <= 1024 * 1024)
    state = json.loads(state_file.read_text(encoding="utf-8"))
    require(state["schema"] == SCHEMA and isinstance(state["history"], list))
    for name, tree in state["versions"].items():
        require(VERSION.fullmatch(name) and DIGEST.fullmatch(tree))
    for key in ("current", "previous", "staged"):
        require(state[key] is None or state[key] in state["versions"])
    return state


def save(root, state, action, version=None, evidence=None):
    try:
        actor = os.getlogin() if os.name == "nt" else str(os.getuid())
    except OSError:
        actor = "local"
    state["history"].append({"at": int(time.time()), "actor": actor, "action": action, "version": version,
                             "current": state["current"], "evidence_sha256": evidence})
    blob = json.dumps(state, sort_keys=True).encode()
    require(len(blob) <= 1024 * 1024, "发布记录达到上限，请先归档")
    with tempfile.TemporaryDirectory(dir=root) as folder:
        tmp = Path(folder) / "state.json"
        with tmp.open("xb") as handle:
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, root / "state.json")


def checked_slot(root, state, version):
    require(VERSION.fullmatch(version) and version in state["versions"], "未找到指定版本")
    folder = plain(root / "versions", directory=True) / version
    require(tree_digest(folder) == state["versions"][version], "版本内容已变化，禁止切换")
    return folder


def sqlite_backup(root: Path, db: Path) -> str:
    require(db.is_absolute() and plain(db).stat().st_size > 0 and root not in db.resolve().parents)
    backups = plain(root / "backups", directory=True)
    with tempfile.TemporaryDirectory(dir=backups) as folder:
        tmp = Path(folder) / "snapshot.sqlite3"
        src = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
        try:
            dest = sqlite3.connect(tmp)
            try:
                src.backup(dest)
                require(dest.execute("PRAGMA quick_check").fetchall() == [("ok",)], "备份校验失败")
            finally:
                dest.close()
        finally:
            src.close()
        sha = digest(tmp)
        output = backups / f"{sha}.sqlite3"
        if output.exists():
            require(digest(output) == sha)
        else:
            tmp.rename(output)
        return sha


def verify_backup(root, sha, pilot):
    require(DIGEST.fullmatch(sha), "请提供已核对的备份摘要")
    if pilot is None:
        backups = plain(root / "backups", directory=True)
        require(digest(backups / f"{sha}.sqlite3") == sha, "备份摘要不匹配")
    else:
        # Reuse the installed pilot tool, never import code from the staged package.
        require(pilot.is_absolute())
        spec = importlib.util.spec_from_file_location(
            "pilot_backup", SOURCE / "deploy/pilot/backup/pilot_backup.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with module.verified(pilot, sha):
            pass

def execute(args):
    root = root_dir(args.root)
    action = args.action
    if action == "current":
        state = read_state(root)
        require(state["current"], "尚未选择版本")
        checked_slot(root, state, state["current"])
        return state["current"]
    if action == "verify":
        with tempfile.TemporaryDirectory(dir=root) as folder:
            unpack(args.archive, Path(folder), args.version, args.sha256)
        return "校验通过 " + args.version

    lock = root / ".release.lock"
    try:
        lock.touch(exist_ok=False)
    except FileExistsError:
        raise ReleaseError("发布目录正在使用，请稍后核对") from None
    try:
        if action == "init":
            require(set(root.iterdir()) == {lock}, "仅可初始化空目录")
            for name in ("versions", "backups"):
                (root / name).mkdir(mode=0o700)
            save(root, {"schema": SCHEMA, "versions": {}, "current": None,
                        "previous": None, "staged": None, "history": []}, action)
            return "发布目录已初始化"

        state = read_state(root)
        current = state["current"]
        if action == "backup":
            sha = sqlite_backup(root, args.sqlite)
            save(root, state, action, current, sha)
            return sha
        version = args.version
        require(VERSION.fullmatch(version), "需要三段数字版本号")
        if action == "stage":
            slot = plain(root / "versions", directory=True) / version
            require(version not in state["versions"] and not os.path.lexists(slot),
                    "该版本已存在，禁止覆盖")
            with tempfile.TemporaryDirectory(dir=root) as folder:
                incoming = Path(folder) / "payload"
                incoming.mkdir()
                tree = unpack(args.archive, incoming, version, args.sha256)
                incoming.rename(slot)
            state["versions"][version] = tree
            state["staged"] = version
            save(root, state, action, version, args.sha256)
            return "已暂存 " + version

        require(args.expect_current == (current or "none"), "当前选择已变化，请重新核对")
        require(action in {"activate", "rollback"})
        checked_slot(root, state, version)
        if action == "activate":
            if current:
                checked_slot(root, state, current)
                require(tuple(map(int, version.split("."))) > tuple(map(int, current.split("."))),
                        "升级必须使用更高版本")
            verify_backup(root, args.backup_sha256, args.pilot_snapshot)
        else:
            require(version == state["previous"], "只允许回退到上一版")
        state.update(current=version, previous=current)
        if state["staged"] == version:
            state["staged"] = None
        save(root, state, action, version, getattr(args, "backup_sha256", None))
        return f"已选择 {version}，进程与数据库未变更"
    finally:
        lock.unlink()


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ReleaseError("命令参数不正确，请使用 --help 核对")


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", required=True, type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("init")
    sub.add_parser("current")
    sub.add_parser("backup").add_argument("--sqlite", type=Path, required=True)
    for name in ("verify", "stage", "activate", "rollback"):
        cmd = sub.add_parser(name, allow_abbrev=False)
        cmd.add_argument("--version", required=True)
        if name in ("verify", "stage"):
            cmd.add_argument("--archive", type=Path, required=True)
            cmd.add_argument("--sha256", required=True)
        else:
            cmd.add_argument("--expect-current", required=True)
        if name == "activate":
            cmd.add_argument("--backup-sha256", required=True)
            cmd.add_argument("--pilot-snapshot", type=Path)
    try:
        print(execute(parser.parse_args(argv)))
        return 0
    except ReleaseError as exc:
        print(str(exc), file=sys.stderr)
    except Exception:
        print("发布操作未完成，请检查目录、备份或归档完整性", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
