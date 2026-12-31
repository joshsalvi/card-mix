import sqlite3
import threading
from contextlib import contextmanager

from . import config

_write = threading.RLock()

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS albums(
  id TEXT PRIMARY KEY, title TEXT, artist TEXT, year TEXT, art TEXT, source TEXT, added REAL);
CREATE TABLE IF NOT EXISTS tracks(
  id INTEGER PRIMARY KEY, source TEXT, path TEXT UNIQUE, part TEXT DEFAULT '', album_id TEXT,
  title TEXT, artist TEXT, album TEXT, track_no INTEGER, disc_no INTEGER, duration REAL,
  codec TEXT, bitrate INTEGER, size INTEGER, mtime REAL, seen INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS t_album ON tracks(album_id, disc_no, track_no);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(title, artist, album, tokenize='unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS cards(id TEXT PRIMARY KEY, data TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS icons(id TEXT PRIMARY KEY, source TEXT, label TEXT, link TEXT, author TEXT, created REAL);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def connect() -> sqlite3.Connection:
    c = sqlite3.connect(config.CONFIG / "cardmix.db", timeout=30)
    c.row_factory = sqlite3.Row
    return c


@contextmanager
def read():
    c = connect()
    try:
        yield c
    finally:
        c.close()


@contextmanager
def write():
    with _write:
        c = connect()
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()


def init():
    with write() as c:
        c.executescript(SCHEMA)


def get_meta(k, default=""):
    with read() as c:
        r = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return r["v"] if r else default


def set_meta(k, v):
    with write() as c:
        c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v)))
