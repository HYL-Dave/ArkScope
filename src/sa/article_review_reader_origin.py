"""Reader provenance comes from the saved source, never from generated prose."""

from dataclasses import dataclass
from datetime import date, datetime


def article_stamp(key, title, value, precision=None):
    published = None
    if isinstance(value, str) and precision != "unknown":
        try:
            if len(value) == 10:
                date.fromisoformat(value)
            else:
                datetime.fromisoformat(value)
            published = value
        except ValueError:
            pass
    return {"id": str(key), "title": title or str(key), "published": published}


def frozen_stamp(article):
    return article_stamp(article.article_id, article.title, article.publication_value, article.publication_precision)


@dataclass(frozen=True)
class ReaderSource:
    text: str
    origin: dict
