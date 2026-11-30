import sqlite3

import pytest

from src import sa_capture_store as store


@pytest.mark.parametrize("migrator", [store._migrate_v2_to_v3,
                                      store._migrate_v3_to_v4, store._migrate_v4_to_v5,
                                      store._migrate_v5_to_v6])
def test_previous_migrator_accepts_another_connection_already_at_v7(migrator):
    with sqlite3.connect(":memory:") as conn:
        conn.execute("PRAGMA user_version = 7")
        migrator(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
