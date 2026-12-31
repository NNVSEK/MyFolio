"""Encrypted database (SQLCipher). The key lives outside the data folder."""
import os
import re
import secrets
import threading
from datetime import datetime
from pathlib import Path

from sqlcipher3 import dbapi2 as sqlite

DATA = Path(os.environ.get("DATA_DIR", "/data"))
KEYS = Path(os.environ.get("KEY_DIR", "/keys"))
FILE, PENDING, BACKUPS, KEY = DATA / "myfolio.enc.db", DATA / "pending", DATA / "backups", KEYS / "database.key"
KEEP_BACKUPS = 30
BACKUP_NAME = re.compile(r"^myfolio-\d{8}-\d{6}(-[a-z]+)?\.enc\.db$")
_lock = threading.Lock()

# Everything belongs to a user, so more users can be added without changing the data.
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, password TEXT NOT NULL, recovery TEXT NOT NULL,
  totp TEXT, totp_step INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0,
  locked_until REAL NOT NULL DEFAULT 0, prefs TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  agent TEXT NOT NULL, created REAL NOT NULL, seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  source TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, colour INTEGER NOT NULL,
  shown INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
-- What the app has learned: names seen in screenshots and the account they belong to.
CREATE TABLE IF NOT EXISTS aliases (
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, source TEXT NOT NULL, key TEXT NOT NULL,
  seen TEXT NOT NULL, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  hits INTEGER NOT NULL DEFAULT 1, PRIMARY KEY (user_id, source, key));
CREATE TABLE IF NOT EXISTS uploads (
  id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  sha256 TEXT NOT NULL, filename TEXT NOT NULL, uploaded_at TEXT NOT NULL, taken_at TEXT NOT NULL,
  taken_source TEXT NOT NULL, status TEXT NOT NULL, reading TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS snapshots (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  how TEXT NOT NULL, taken_at TEXT NOT NULL, uploaded_at TEXT NOT NULL,
  cad INTEGER NOT NULL, usd INTEGER NOT NULL DEFAULT 0, UNIQUE (account_id, taken_at));
CREATE TABLE IF NOT EXISTS transfers (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  happened_at TEXT NOT NULL, cad INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '');
-- Stocks and funds inside an account, in their own currency.
CREATE TABLE IF NOT EXISTS holdings (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  symbol TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('stock','fund')), currency TEXT NOT NULL CHECK (currency IN ('cad','usd')),
  colour INTEGER NOT NULL, shown INTEGER NOT NULL DEFAULT 0, UNIQUE (account_id, symbol, currency));
-- units, price and average are exact decimal text; empty when not known. A value of 0 with 0 units means it was sold.
CREATE TABLE IF NOT EXISTS holding_values (
  id INTEGER PRIMARY KEY, holding_id INTEGER NOT NULL REFERENCES holdings(id) ON DELETE CASCADE,
  how TEXT NOT NULL, taken_at TEXT NOT NULL, uploaded_at TEXT NOT NULL, value INTEGER NOT NULL,
  units TEXT NOT NULL DEFAULT '', price TEXT NOT NULL DEFAULT '', average TEXT NOT NULL DEFAULT '',
  rate REAL, UNIQUE (holding_id, taken_at));
CREATE TABLE IF NOT EXISTS goals (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL, target INTEGER NOT NULL, scope TEXT NOT NULL DEFAULT '');
"""


def _key():
    if KEY.exists():
        key = KEY.read_text().strip()
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise RuntimeError(f"{KEY} is damaged. Put back your copy of it.")
        return key
    if FILE.exists():
        # Never make a new key here: it could not open the existing data.
        raise RuntimeError(f"The database exists but its key is missing. Put your copy of database.key in {KEYS}.")
    KEYS.mkdir(parents=True, exist_ok=True)
    key = secrets.token_hex(32)
    KEY.write_text(key + "\n")
    KEY.chmod(0o600)
    return key


def _open(path):
    key = _key()  # before connecting, which creates the file
    con = sqlite.connect(str(path), timeout=20)
    con.execute(f"PRAGMA key = \"x'{key}'\"")
    con.row_factory = sqlite.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def connect():
    return _open(FILE)


def init():
    for folder in (DATA, PENDING, BACKUPS):
        folder.mkdir(parents=True, exist_ok=True)
    con = connect()
    con.executescript(SCHEMA)
    # Columns added after the first version.
    have = {row["name"] for row in con.execute("PRAGMA table_info(snapshots)")}
    for column in ("market", "profit"):
        if column not in have:
            con.execute(f"ALTER TABLE snapshots ADD COLUMN {column} INTEGER")
    con.commit()
    con.close()


def backups():
    return sorted((p for p in BACKUPS.iterdir() if BACKUP_NAME.match(p.name)), reverse=True)


def backup(tag=""):
    """Makes an encrypted copy (same key) and keeps the newest ones."""
    with _lock:
        name = f"myfolio-{datetime.now():%Y%m%d-%H%M%S}{'-' + tag if tag else ''}.enc.db"
        part = BACKUPS / (name + ".part")
        src, dst = connect(), _open(part)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        part.rename(BACKUPS / name)
        for old in backups()[KEEP_BACKUPS:]:
            old.unlink()
        return name


def restore(path):
    """Checks a backup, then copies it over the live database. Raises ValueError if it can't be used."""
    try:
        src = _open(path)
        ok = src.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        users = src.execute("SELECT count(*) FROM users").fetchone()[0] if "users" in tables else 0
    except sqlite.DatabaseError as exc:
        raise ValueError("This backup can't be opened with this app's key.") from exc
    if not ok or not users or not {"accounts", "snapshots", "transfers"} <= tables:
        src.close()
        raise ValueError("This file is not a complete MyFolio backup.")
    backup("beforerestore")
    with _lock:
        dst = connect()
        try:
            src.backup(dst)
            dst.execute("DELETE FROM sessions")
            dst.commit()
        finally:
            dst.close()
            src.close()
    init()
