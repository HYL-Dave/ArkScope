"""Immutable, local ownership of an asset root by one physical DB journal.

This is not review, spending, or promotion authority. Constructors only inspect;
explicit preparation claims a fresh journal. A verified restore issues a new
binding instead of copying the source's physical ownership marker.
"""

from __future__ import annotations

import os
from pathlib import Path
import stat

from src.sa.article_review_assets import ReviewAssets, _json_bytes, _private


_NAME = "journal.json"
_LIMIT = 4096


def _database_identity(path: Path) -> tuple[int, int]:
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("review_asset_journal_database_unsafe")
    return info.st_dev, info.st_ino


class AssetJournal:
    def __init__(self, db_path: Path, assets: ReviewAssets, identity: dict):
        self.db_path = db_path
        self.assets = assets
        self.database_identity = _database_identity(db_path)
        self.payload = _json_bytes(dict(kind="review_asset_journal_v1", identity=identity,
            database_path=str(db_path), database_device=self.database_identity[0],
            database_inode=self.database_identity[1]))
        if len(self.payload) > _LIMIT:
            raise ValueError("review_asset_journal_invalid")

    def check_database(self):
        if _database_identity(self.db_path) != self.database_identity:
            raise ValueError("review_asset_journal_database_replaced")

    def _matches(self, directory):
        try:
            info = os.stat(_NAME, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return False
        _private(info, directory=False)
        if info.st_size > _LIMIT or self.assets._read(directory, _NAME) != self.payload:
            raise ValueError("review_asset_journal_mismatch")
        return True

    def validate(self, *, required=False):
        self.check_database()
        try:
            with self.assets._directory((), create=False) as (_, directory):
                matched = self._matches(directory)
        except FileNotFoundError:
            matched = False
        if required and not matched:
            raise ValueError("review_asset_journal_unbound")
        return matched

    def claim(self):
        self.check_database()
        with self.assets._directory((), create=True) as (chain, directory):
            if not self._matches(directory):
                self.assets._publish(chain, directory, _NAME, self.payload)
            self.check_database()
            if not self._matches(directory):
                raise ValueError("review_asset_journal_unbound")
