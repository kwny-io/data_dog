"""Offline pilot backup tests. All Docker calls are replaced before invoking the CLI."""

import hashlib
import importlib.util
import json
import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKUP = ROOT / "deploy" / "pilot" / "backup"
SPEC = importlib.util.spec_from_file_location("pilot_backup", BACKUP / "pilot_backup.py")
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

DUMP = b"PGDMP\x00\xff\r\n\x1a" + b"sample" * 200_000
TOC = b"""; Archive created at 2026
215; 1259 16386 TABLE public alembic_version pilot_migrator
216; 1259 16387 TABLE public fleet_devices pilot_migrator
217; 1259 16388 TABLE public fleet_orders pilot_migrator
"""
SECRET = "synthetic-never-journal-this"


class FakeDocker:
    def __init__(self):
        self.calls = []
        self.failure = ""
        self.dump = DUMP
        self.toc = TOC
        self.summary = b"13|5\n"

    def run(self, args, *, stdin, stdout, stderr, timeout, check, env):
        assert stderr == subprocess.DEVNULL and timeout > 0
        assert not check
        assert SECRET not in str(args) + str(env)
        assert "DOCKER_HOST" not in env and env["COMPOSE_DISABLE_ENV_FILE"] == "1"
        self.calls.append(args)
        if self.failure == "timeout":
            raise subprocess.TimeoutExpired(args, timeout, stderr=SECRET)
        if self.failure == "unavailable":
            raise OSError(SECRET)
        if args[:2] == ["docker", "run"]:
            stage = "drill"
            assert stdin.read() == self.dump and stdout == subprocess.PIPE
        else:
            assert args[:2] == ["docker", "compose"]
            prefix = args.index("exec")
            assert args[prefix : prefix + 3] == ["exec", "-T", "db"]
            assert not any(flag in args for flag in ("up", "down", "start", "pull"))
            stage = args[prefix + 3]
            if stage == "pg_dump":
                assert args[prefix + 4 :] == ["-U", "pilot_admin", "-d", "pilot", "-Fc"]
                assert stdin == subprocess.DEVNULL
                stdout.write(self.dump)
            else:
                assert args[prefix + 3 :] == ["pg_restore", "--list"]
                assert stdin.read() == self.dump
                stdout.write(self.toc)
        return SimpleNamespace(
            returncode=1 if self.failure == stage else 0, stderr=SECRET, stdout=self.summary
        )


@pytest.fixture
def site(tmp_path, monkeypatch):
    fake = FakeDocker()
    monkeypatch.setattr(
        tool,
        "subprocess",
        SimpleNamespace(
            run=fake.run,
            DEVNULL=subprocess.DEVNULL,
            PIPE=subprocess.PIPE,
            TimeoutExpired=subprocess.TimeoutExpired,
        ),
    )
    monkeypatch.setenv("DOCKER_HOST", "tcp://example.invalid")
    monkeypatch.setenv("PILOT_DB_ADMIN_PASSWORD", SECRET)
    config = tmp_path / "test-config"
    config.write_text("NOT_A_REAL_CREDENTIAL=" + SECRET, encoding="utf-8")
    config.chmod(0o600)
    directory = tmp_path / "snapshots"
    args = ["create", "--env-file", str(config), "--directory", str(directory)]
    return SimpleNamespace(fake=fake, config=config, root=directory, args=args)


def snapshots(site):
    return sorted(p for p in site.root.iterdir() if tool.NAME.fullmatch(p.name))


def publish(site, *extra):
    old = set(snapshots(site)) if site.root.exists() else set()
    assert tool.main([*site.args, *extra]) == 0
    (new,) = set(snapshots(site)) - old
    return new


def fingerprint(folder):
    return hashlib.sha256((folder / "manifest.json").read_bytes()).hexdigest()


@pytest.mark.parametrize("mode", ["standard", "orders"])
def test_binary_snapshot_cli_and_offline_verify(site, mode, capsys):
    path = publish(site, "--mode", mode, "--project", "pilot-abc")
    assert len(site.fake.calls) == 2
    for command in site.fake.calls:
        assert command[2:8] == [
            "--project-name",
            "pilot-abc",
            "--env-file",
            str(site.config),
            "-f",
            str(ROOT / "compose.pilot.yaml"),
        ]
        assert command[8 : command.index("exec")] == (
            ["-f", str(BACKUP.parent / "orders.compose.yaml")] if mode == "orders" else []
        )
    assert (path / tool.DUMP).read_bytes() == DUMP
    assert (path / tool.TOC).read_bytes() == TOC
    assert not list(site.root.glob(".partial-*"))
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == site.root.stat().st_mode & 0o777 == 0o700
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in path.iterdir())
    record = json.loads((path / "manifest.json").read_bytes())
    assert record["project"] == "pilot-abc" and record["mode"] == mode
    assert record["files"]["pilot.dump"] == {
        "bytes": len(DUMP),
        "sha256": hashlib.sha256(DUMP).hexdigest(),
    }
    assert SECRET not in str(record)
    site.config.unlink()
    assert tool.main(["verify", str(path), "--expect-sha256", fingerprint(path)]) == 0
    assert len(site.fake.calls) == 2
    output = capsys.readouterr()
    assert fingerprint(path) in output.out and SECRET not in output.out + output.err


@pytest.mark.parametrize(
    "failure",
    [
        "pg_dump",
        "pg_restore",
        "bad_archive",
        "empty_toc",
        "timeout",
        "unavailable",
        "disk_full",
        "rename",
    ],
)
def test_failed_backup_never_retires_history(site, monkeypatch, failure, capsys):
    previous = publish(site)
    before = fingerprint(previous)
    site.fake.failure = failure
    if failure == "bad_archive":
        site.fake.dump = b"not an archive"
    elif failure == "empty_toc":
        site.fake.toc = b"; empty db\n"
    elif failure == "disk_full":

        def no_space(fd):
            raise OSError(SECRET)

        monkeypatch.setattr(tool.os, "fsync", no_space)
    elif failure == "rename":

        def no_rename(self, target):
            raise OSError(SECRET)

        monkeypatch.setattr(Path, "rename", no_rename)
    assert tool.main([*site.args, "--keep", "1"]) == 1
    assert snapshots(site) == [previous] and fingerprint(previous) == before
    assert not list(site.root.glob(".partial-*"))
    assert tool.main(["verify", str(previous)]) == 0
    output = capsys.readouterr()
    assert SECRET not in output.out + output.err


def test_concurrent_writer_and_bad_settings_fail_before_docker(site):
    with tool.exclusive(site.root):
        assert tool.main(site.args) == 1
    for extra in (["--keep", "-1"], ["--project", "../site"]):
        assert tool.main([*site.args, *extra]) == 1
    assert site.fake.calls == []
    publish(site)


@pytest.mark.parametrize("name", ["pilot.dump", "toc.list", "manifest.json", "COMPLETE"])
def test_tamper_blocks_verify_and_drill(site, name):
    path = publish(site)
    original = fingerprint(path)
    item = path / name
    raw = item.read_bytes()
    item.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    assert tool.main(["verify", str(path)]) == 1
    assert tool.main(["drill", str(path), "--expect-sha256", original]) == 1
    assert len(site.fake.calls) == 2


def simulate_link(monkeypatch, item, mode, links):
    # Windows without the link creation privilege can still check refusal to
    # follow an lstat result. All reads, writes and rotation use real temp files.
    original = Path.lstat

    def lstat(path):
        if path == item:
            return SimpleNamespace(st_mode=mode, st_nlink=links)
        return original(path)

    monkeypatch.setattr(Path, "lstat", lstat)


def test_rotation_only_removes_matching_complete_snapshots(site, monkeypatch):
    old = publish(site)
    foreign = publish(site, "--project", "other")
    other_mode = publish(site, "--mode", "orders")
    incomplete = publish(site)
    (incomplete / "COMPLETE").unlink()
    damaged = publish(site)
    (damaged / tool.DUMP).write_bytes(b"corrupt")
    unexpected = publish(site)
    (unexpected / "handwritten").write_text("preserve", encoding="utf-8")
    linked = publish(site)
    linked_file = site.root / "do-not-remove"
    try:
        os.link(linked / tool.DUMP, linked_file)
    except PermissionError:
        if os.name != "nt":
            raise
        linked_file.write_bytes(DUMP)
        simulate_link(monkeypatch, linked / tool.DUMP, stat.S_IFREG | 0o600, 2)
    partial = site.root / ".partial-abandoned"
    partial.mkdir()
    recent = publish(site)
    assert old.exists()  # by default nothing is pruned
    current = publish(site, "--keep", "2")
    assert not old.exists()
    for folder in (
        foreign,
        other_mode,
        incomplete,
        damaged,
        unexpected,
        linked,
        partial,
        recent,
        current,
    ):
        assert folder.is_dir()
    assert linked_file.read_bytes() == DUMP
    assert (unexpected / "handwritten").exists()
    assert not list(site.root.glob(".retiring-*"))


def test_symlink_is_never_a_backup(site, monkeypatch):
    archive = publish(site)
    item = archive / tool.DUMP
    target = site.root / "offsite"
    item.rename(target)
    try:
        item.symlink_to(target)
    except OSError:
        if os.name != "nt":
            raise
        item.write_bytes(DUMP)
        simulate_link(monkeypatch, item, stat.S_IFLNK | 0o700, 1)
    assert tool.main(["verify", str(archive)]) == 1
    publish(site, "--keep", "1")
    assert item.exists() and target.read_bytes() == DUMP


def test_drill_requires_external_digest_and_has_no_target_option(site, capsys):
    path = publish(site, "--mode", "orders")
    digest = fingerprint(path)
    args = ["drill", str(path), "--expect-sha256", digest]
    with pytest.raises(SystemExit):
        tool.main(["drill", str(path)])
    with pytest.raises(SystemExit):
        tool.main([*args, "--database", "pilot"])
    assert tool.main([*args[:-1], "0" * 64]) == 1
    assert len(site.fake.calls) == 2
    assert tool.main(args) == 0
    command = site.fake.calls[-1]
    assert command[:2] == ["docker", "run"]
    assert {
        "--rm",
        "--pull=never",
        "--network=none",
        "--user=postgres",
        "postgres:16-alpine",
        "type=volume,dst=/var/lib/postgresql/data",
    } <= set(command)
    assert all(arg.endswith(",readonly") for arg in command if arg.startswith("type=bind"))
    assert "compose" not in command and str(site.config) not in command
    assert "restored_devices=13 restored_orders=5" in capsys.readouterr().out
    site.fake.summary = SECRET.encode()
    assert tool.main(args) == 1
    output = capsys.readouterr()
    assert SECRET not in output.out + output.err
    site.fake.failure = "drill"
    assert tool.main(args) == 1
    assert SECRET not in capsys.readouterr().err
    assert tool.main(["verify", str(path)]) == 0


def test_drill_sql_and_timer_are_bounded():
    script = (BACKUP / "restore-drill.sh").read_text(encoding="utf-8")
    assert "mktemp -d /tmp/pilot-socket" in script
    assert "listen_addresses=''" in script
    assert "pg_restore --exit-on-error --single-transaction --dbname=pilot_drill" in script
    assert "--clean" not in script and "drop database" not in script.lower()
    for expected in (
        "pilot_admin",
        "pilot_migrator",
        "pilot_app",
        "alembic_version",
        "fleet_orders",
        "fleet_devices",
        "ON_ERROR_STOP=1",
        "BEGIN READ ONLY",
    ):
        assert expected in script
    service = (BACKUP / "data-dog-pilot-backup.service").read_text(encoding="utf-8")
    timer = (BACKUP / "data-dog-pilot-backup.timer").read_text(encoding="utf-8")
    example = (BACKUP / "backup.conf.example").read_text(encoding="utf-8")
    for expected in (
        "Type=oneshot",
        "UMask=0077",
        "ProtectSystem=strict",
        "pilot_backup.py create",
        "EnvironmentFile=/etc/data-dog/backup.conf",
    ):
        assert expected in service
    assert "KEEP_BACKUPS=0" in example and "PASSWORD" not in service + example
    assert "Persistent=true" in timer and "Unit=data-dog-pilot-backup.service" in timer
    assert "OnCalendar=" in timer and "WantedBy=timers.target" in timer


def test_posix_ownership_and_mode_rejections(monkeypatch):
    monkeypatch.setattr(tool, "os", SimpleNamespace(name="posix", geteuid=lambda: 123))
    info = SimpleNamespace(st_mode=stat.S_IFREG | 0o600, st_nlink=1, st_uid=123)
    file = SimpleNamespace(lstat=lambda: info)
    tool.private(file)
    info.st_uid = 124
    with pytest.raises(tool.BackupError):
        tool.private(file)
    info.st_uid = 123
    info.st_mode = stat.S_IFREG | 0o640
    with pytest.raises(tool.BackupError):
        tool.private(file)
    info.st_mode = stat.S_IFDIR | 0o755
    with pytest.raises(tool.BackupError):
        tool.private(file, directory=True)
