"""Offline-verifiable backups for the Linux single-site Compose deployment."""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PILOT = HERE.parent
ROOT = PILOT.parents[1]
VERSION = "data-dog-pilot-pg/v1"
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
NAME = re.compile(r"pilot-pg-(\d{8}T\d{12}Z)-[a-f0-9]{12}")
MODES = ("standard", "orders")
DUMP = "pilot.dump"
TOC = "toc.list"
FILES = ("COMPLETE", "manifest.json", TOC, DUMP)


class BackupError(Exception):
    """Safe for the journal. Never include subprocess output or user configuration."""


def require(ok, message="invalid or incomplete backup"):
    if not ok:
        raise BackupError(message)


def private(path, *, directory=False):
    info = path.lstat()
    if directory:
        require(stat.S_ISDIR(info.st_mode), "expected a real directory")
    else:
        require(
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "expected a private regular file"
        )
    if os.name == "posix":
        require(
            info.st_uid == os.geteuid() and not info.st_mode & 0o077,
            "check owner and private permissions (0700 directories, 0600 files)",
        )


def sync_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def exclusive(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(directory, directory=True)
    lock = directory / ".pilot-pg.lock"
    if lock.exists() or lock.is_symlink():
        private(lock)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(lock, flags, 0o600), "r+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise BackupError("backup directory busy or lock unavailable") from exc
        yield  # descriptor close releases the kernel lock, even after a crash


@contextmanager
def output(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as stream:
        yield stream
        stream.flush()
        os.fsync(stream.fileno())


def run(stage, command, *, source=subprocess.DEVNULL, dest=subprocess.DEVNULL):
    # Compose receives the site's explicit config path only. Never pass passwords,
    # propagate a remote DOCKER_HOST, or send raw server errors to the journal.
    env = {"PATH": os.defpath + ":/usr/local/bin", "COMPOSE_DISABLE_ENV_FILE": "1"}
    try:
        result = subprocess.run(
            command,
            stdin=source,
            stdout=dest,
            stderr=subprocess.DEVNULL,
            timeout=7200,
            check=False,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BackupError(f"{stage} unavailable or timed out") from exc
    require(result.returncode == 0, f"{stage} failed (exit {result.returncode})")
    return result.stdout


def metadata(stream):
    stream.seek(0)
    digest = hashlib.sha256()
    size = 0
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
        size += len(chunk)
    stream.seek(0)
    return {"bytes": size, "sha256": digest.hexdigest()}


def manifest(folder, name, project, mode, dump):
    match = NAME.fullmatch(name)
    require(match and isinstance(project, str) and PROJECT.fullmatch(project) and mode in MODES)
    created = datetime.strptime(match[1], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
    require(dump.read(5) == b"PGDMP", "not a PostgreSQL custom archive")
    with (folder / TOC).open("rb") as toc:
        # A successfully listed empty or wrong database must not displace a good backup.
        wanted = {b"alembic_version", b"fleet_devices", b"fleet_orders"}
        for line in toc:
            fields = line.split()
            if (
                len(fields) == 7
                and fields[3:5] == [b"TABLE", b"public"]
                and fields[6] == b"pilot_migrator"
            ):
                wanted.discard(fields[5])
        require(not wanted, "archive lacks required pilot tables or owners")
        files = {TOC: metadata(toc), DUMP: metadata(dump)}
    record = {
        "format": VERSION,
        "id": name,
        "created_utc": created.isoformat(),
        "project": project,
        "mode": mode,
        "database": "pilot",
        "files": files,
    }
    return (json.dumps(record, sort_keys=True, indent=2) + "\n").encode("ascii")


def seal(raw):
    return hashlib.sha256(raw).hexdigest()


@contextmanager
def verified(folder, expected=None):
    """Read-only, no Docker. Keep the checked file open for the optional drill."""
    private(folder, directory=True)
    require(NAME.fullmatch(folder.name) and {item.name for item in folder.iterdir()} == set(FILES))
    for file in FILES:
        private(folder / file)
    require((folder / "manifest.json").stat().st_size < 4096)
    require((folder / "COMPLETE").stat().st_size == 65)
    raw = (folder / "manifest.json").read_bytes()
    digest = seal(raw)
    require((folder / "COMPLETE").read_bytes() == (digest + "\n").encode("ascii"))
    require(expected is None or expected == digest, "unexpected manifest digest")
    try:
        record = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise BackupError("invalid manifest") from exc
    require(isinstance(record, dict))
    with (folder / DUMP).open("rb", buffering=0) as archive:
        require(
            raw == manifest(folder, folder.name, record.get("project"), record.get("mode"), archive)
        )
        yield record, digest, archive


def prune(directory, latest, project, mode, keep):
    """Only verified, older snapshots from this exact deployment can be retired."""
    if keep == 0:
        return 0
    remaining = keep - 1  # latest was just durably published
    retire = []
    for item in sorted(directory.iterdir(), reverse=True, key=lambda p: p.name):
        if not NAME.fullmatch(item.name) or item.name >= latest:
            continue
        try:
            with verified(item) as (record, _, _archive):
                if (record["project"], record["mode"]) != (project, mode):
                    continue
        except (BackupError, ValueError):
            # Unknown, damaged, foreign and partial snapshots do not count towards keep.
            continue
        if remaining:
            remaining -= 1
        else:
            retire.append((item, item.lstat()))
    for item, original in retire:
        hidden = directory / (".retiring-" + uuid.uuid4().hex)
        item.rename(hidden)
        private(hidden, directory=True)
        require(os.path.samestat(original, hidden.lstat()), "retention target changed")
        # Never recurse or follow directory contents supplied by a manifest.
        for filename in FILES:
            (hidden / filename).unlink()
        hidden.rmdir()
    sync_directory(directory)
    return len(retire)


def create(args):
    require(PROJECT.fullmatch(args.project) and args.keep >= 0, "invalid project or retention")
    require(args.env_file.is_absolute() and args.directory.is_absolute(), "use absolute paths")
    private(args.env_file)
    command = [
        "docker",
        "compose",
        "--project-name",
        args.project,
        "--env-file",
        str(args.env_file),
        "-f",
        str(ROOT / "compose.pilot.yaml"),
    ]
    if args.mode == "orders":
        command.extend(["-f", str(PILOT / "orders.compose.yaml")])
    command.extend(["exec", "-T", "db"])
    root = args.directory
    with exclusive(root):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        name = f"pilot-pg-{stamp}-{uuid.uuid4().hex[:12]}"
        with tempfile.TemporaryDirectory(dir=root, prefix=".partial-") as temp:
            stage = Path(temp)
            with output(stage / DUMP) as dump:
                run(
                    "pg_dump",
                    command + ["pg_dump", "-U", "pilot_admin", "-d", "pilot", "-Fc"],
                    dest=dump,
                )
            with (stage / DUMP).open("rb") as archive, output(stage / TOC) as toc:
                run(
                    "pg_restore --list",
                    command + ["pg_restore", "--list"],
                    source=archive,
                    dest=toc,
                )
            with (stage / DUMP).open("rb") as archive:
                raw = manifest(stage, name, args.project, args.mode, archive)
            with output(stage / "manifest.json") as dest:
                dest.write(raw)
            with output(stage / "COMPLETE") as dest:
                dest.write((seal(raw) + "\n").encode("ascii"))
            sync_directory(stage)
            stage.rename(root / name)
            sync_directory(root)
        print(f"published {name} manifest_sha256={seal(raw)}", flush=True)
        try:
            removed = prune(root, name, args.project, args.mode, args.keep)
        except OSError as exc:
            raise BackupError("backup published but retention did not finish") from exc
        print(f"retired={removed}")


def drill(archive):
    # No site config, network, existing volume, connection string or target argument.
    command = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--user=postgres",
        "--mount",
        "type=volume,dst=/var/lib/postgresql/data",
        "--mount",
        f"type=bind,src={PILOT / '01-roles.sql'},dst=/roles.sql,readonly",
        "--mount",
        f"type=bind,src={HERE / 'restore-drill.sh'},dst=/drill.sh,readonly",
        "--entrypoint",
        "/bin/sh",
        "-i",
        "postgres:16-alpine",
        "/drill.sh",
    ]
    summary = run("isolated restore and checks", command, source=archive, dest=subprocess.PIPE)
    match = re.fullmatch(rb"([0-9]{1,20})\|([0-9]{1,20})\n?", summary)
    require(match, "invalid drill result")
    print(f"restored_devices={int(match[1])} restored_orders={int(match[2])}")


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    actions = cli.add_subparsers(dest="action", required=True)
    backup = actions.add_parser("create", help="snapshot the existing pilot db service")
    backup.add_argument("--directory", required=True, type=Path)
    backup.add_argument("--env-file", required=True, type=Path)
    backup.add_argument("--project", default="data-dog-pilot")
    backup.add_argument("--mode", choices=MODES, default="standard")
    backup.add_argument(
        "--keep", type=int, default=0, help="successful snapshots to retain, 0 disables pruning"
    )
    for action in ("verify", "drill"):
        check = actions.add_parser(action)
        check.add_argument("snapshot", type=Path)
        check.add_argument(
            "--expect-sha256",
            required=action == "drill",
            help="manifest digest from a trusted record of the original backup",
        )
    args = cli.parse_args(argv)
    try:
        if args.action == "create":
            create(args)
        else:
            with verified(args.snapshot, args.expect_sha256) as (_, digest, archive):
                if args.action == "drill":
                    drill(archive)
                print(f"{args.action} passed {args.snapshot.name} manifest_sha256={digest}")
    except BackupError as exc:
        print(f"pilot backup: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print(
            "pilot backup: check paths, storage, permissions and backup contents", file=sys.stderr
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
