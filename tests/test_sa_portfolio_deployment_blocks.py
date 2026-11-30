"""Rehearse the documented backup helper on synthetic WAL databases only."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3

from markdown_it import MarkdownIt
import pytest


def operator():
    document = Path("docs/maintenance/SA_PORTFOLIO_COMMENT_DEPLOYMENT.md").read_text()
    blocks = [token.content for token in MarkdownIt().parse(document)
              if token.type == "fence" and token.info == "python"]
    assert len(blocks) == 1
    namespace = {"__name__": "portfolio_deployment_rehearsal"}
    exec(compile(blocks[0], "portfolio-deployment-backup", "exec"), namespace)
    return namespace


def test_documented_backup_includes_wal_and_refuses_overwrite(tmp_path):
    source, destination = tmp_path / "source.db", tmp_path / "cold" / "copy.db"
    op = operator()
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("PRAGMA user_version=12")
        writer.execute("CREATE TABLE retained(id INTEGER PRIMARY KEY, value BLOB)")
        writer.execute("INSERT INTO retained VALUES(1,?)", (b"retained-from-wal",))
        writer.commit()
        assert Path(str(source) + "-wal").stat().st_size > 0
        before = list(writer.iterdump())
        result = op["cold_backup"](source, destination)
        assert result["schema_version"] == 12
        assert result["file_sha256"] == sha256(destination.read_bytes()).hexdigest()
        assert destination.stat().st_mode & 0o777 == 0o600
        with closing(op["readonly"](destination)) as backup:
            assert backup.execute("SELECT * FROM retained").fetchall() == [(1, b"retained-from-wal")]
            assert list(backup.iterdump()) == before
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                backup.execute("DELETE FROM retained")
        with pytest.raises(AssertionError):
            op["cold_backup"](source, destination)
        assert list(writer.iterdump()) == before
        assert result["file_sha256"] == sha256(destination.read_bytes()).hexdigest()


def test_documented_backup_stops_on_foreign_key_failure(tmp_path):
    source, destination = tmp_path / "source.db", tmp_path / "cold.db"
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("CREATE TABLE parent(id INTEGER PRIMARY KEY)")
        writer.execute("CREATE TABLE child(parent_id REFERENCES parent(id))")
        writer.execute("INSERT INTO child VALUES(99)")
        writer.commit()
        before = list(writer.iterdump())
        with pytest.raises(AssertionError):
            operator()["cold_backup"](source, destination)
        assert list(writer.iterdump()) == before
        assert not destination.exists()
