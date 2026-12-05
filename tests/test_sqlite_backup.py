"""Shared SQLite backup safety and its current installation consumer."""

from contextlib import closing
import hashlib
from importlib import import_module
from pathlib import Path
import sqlite3
import stat

import pytest


ROOT = Path(__file__).resolve().parents[1]
AT = "2026-09-08T00:00:00Z"


def backup_owner():
    assert (ROOT / "src/sqlite_backup.py").is_file(), "shared SQLite backup owner is missing"
    return import_module("src.sqlite_backup")


@pytest.mark.parametrize("name", ("lifecycle_web_schema.py", "lifecycle_web_migration.py"))
def test_current_journal_has_no_obsolete_schema_owner(name):
    assert not (ROOT / "src" / name).exists()


def test_backup_captures_committed_wal_rows_without_changing_the_source(tmp_path):
    backup_connection = backup_owner().backup_connection
    source = tmp_path / "source.db"
    backup = tmp_path / "private" / "backup.db"
    with closing(sqlite3.connect(source)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE retained(id INTEGER PRIMARY KEY, payload BLOB)")
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("INSERT INTO retained VALUES (1,?)", (b"committed-in-wal",))
        conn.commit()
        assert Path(str(source) + "-wal").stat().st_size > 0
        with closing(sqlite3.connect(source.as_uri() + "?immutable=1", uri=True)) as main_only:
            assert main_only.execute("SELECT * FROM retained").fetchall() == []
        assert backup_connection(conn, backup) is None
        assert conn.execute("SELECT * FROM retained").fetchall() == [(1, b"committed-in-wal")]
        with closing(sqlite3.connect(backup)) as restored:
            assert restored.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert restored.execute("SELECT * FROM retained").fetchall() == [(1, b"committed-in-wal")]
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600


def test_backup_never_overwrites_an_existing_destination(tmp_path):
    backup_connection = backup_owner().backup_connection
    existing = tmp_path / "backup.db"
    existing.write_bytes(b"owned-backup")
    with closing(sqlite3.connect(":memory:")) as conn:
        with pytest.raises(FileExistsError):
            backup_connection(conn, existing)
    assert existing.read_bytes() == b"owned-backup"


def test_backup_rejects_a_dangling_destination_symlink(tmp_path):
    backup_connection = backup_owner().backup_connection
    target = tmp_path / "must-not-create.db"
    backup = tmp_path / "backup.db"
    backup.symlink_to(target)
    with closing(sqlite3.connect(":memory:")) as conn:
        with pytest.raises(FileExistsError):
            backup_connection(conn, backup)
    assert backup.is_symlink() and not target.exists()


@pytest.mark.parametrize("failure", (False, True))
def test_backup_explicitly_closes_destination_on_success_and_failure(tmp_path, monkeypatch, failure):
    module = backup_owner()
    real_connect = sqlite3.connect
    destinations = []

    class FailingBackup(sqlite3.Connection):
        def backup(self, destination, **kwargs):
            raise OSError("synthetic backup failure")

    def connect(*args, **kwargs):
        destination = real_connect(*args, **kwargs)
        destinations.append(destination)
        return destination

    with closing(real_connect(":memory:", factory=FailingBackup if failure else sqlite3.Connection)) as conn:
        monkeypatch.setattr(module.sqlite3, "connect", connect)
        if failure:
            with pytest.raises(OSError, match="synthetic backup failure"):
                module.backup_connection(conn, tmp_path / "backup.db")
        else:
            module.backup_connection(conn, tmp_path / "backup.db")
        assert conn.execute("SELECT 1").fetchone() == (1,)
    assert len(destinations) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        destinations[0].execute("SELECT 1")
