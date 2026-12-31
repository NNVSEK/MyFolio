"""Encrypted database (SQLCipher). The key lives outside the data folder."""
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import available_timezones

from sqlcipher3 import dbapi2 as sqlite

DATA = Path(os.environ.get("DATA_DIR", "/data"))
KEYS = Path(os.environ.get("KEY_DIR", "/keys"))
FILE, PENDING, BACKUPS, UPDATES, KEY = DATA / "myfolio.enc.db", DATA / "pending", DATA / "backups", DATA / "updates", KEYS / "database.key"
BACKUP_NAME = re.compile(r"^myfolio-(\d{8}-\d{6})(-beforerestore)?(-password)?\.enc\.db$")
EVERY = {"daily": 1, "weekly": 7, "monthly": 30}
KEEP = {"31", "92", "183", "365", "0"}  # days; 0 keeps everything
DEFAULTS = {"every": "weekly", "keep": "365", "tz": "", "backup_password": ""}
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
-- Settings of the whole app: backups and time zone.
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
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


def _open(path, password=""):
    """Opens with the key file, or with a password for a password backup."""
    key = _key()  # before connecting, which creates the file
    con = sqlite.connect(str(path), timeout=20)
    if password:
        con.execute("PRAGMA key = '" + password.replace("'", "''") + "'")
    else:
        con.execute(f"PRAGMA key = \"x'{key}'\"")
    con.row_factory = sqlite.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def connect():
    return _open(FILE)


def init():
    for folder in (DATA, PENDING, BACKUPS, UPDATES):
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
    use_time_zone()


# ---------- settings ----------

def settings():
    con = connect()
    try:
        return DEFAULTS | {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM settings")}
    finally:
        con.close()


def save_settings(values):
    con = connect()
    try:
        con.executemany("INSERT INTO settings VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", values.items())
        con.commit()
    finally:
        con.close()
    use_time_zone()


START_ZONE = os.environ.get("TZ", "")


def time_zone():
    """The zone chosen in the app, then the TZ setting. Empty until one is known; UTC counts as not chosen."""
    return settings()["tz"] or (START_ZONE if START_ZONE in available_timezones() and START_ZONE not in ("UTC", "Etc/UTC") else "")


def use_time_zone():
    os.environ["TZ"] = time_zone() or "UTC"
    time.tzset()


# ---------- backups ----------

def made(path):
    """Local time. Names are in UTC, so they stay in order when the time zone changes."""
    at = datetime.strptime(BACKUP_NAME.match(path.name)[1], "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
    return at.astimezone().replace(tzinfo=None)


def backup_due(at):
    """After 2 a.m., when the last ordinary backup is a day, a week or a month old."""
    last = next((made(p) for p in backups() if "beforerestore" not in p.name), None)
    return at.hour >= 2 and (last is None or (at.date() - last.date()).days >= EVERY[settings()["every"]])


def clean_up(at):
    """Deletes backups older than the chosen period. The newest one always stays."""
    keep = int(settings()["keep"])
    for old in backups()[1:] if keep else []:
        if made(old) < at - timedelta(days=keep):
            old.unlink()


def backups():
    return sorted((p for p in BACKUPS.iterdir() if BACKUP_NAME.match(p.name)), reverse=True)


def backup(tag=""):
    """Makes an encrypted copy, with the backup password if there is one, then deletes old ones."""
    with _lock:
        password = settings()["backup_password"]
        name = f"myfolio-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}{'-' + tag if tag else ''}{'-password' if password else ''}.enc.db"
        part = BACKUPS / (name + ".part")
        src, dst = connect(), _open(part, password)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        part.rename(BACKUPS / name)
        clean_up(datetime.now())
        return name


def _open_backup(path, password):
    """Tries the key file, the password given, then the one saved in the app."""
    for secret in dict.fromkeys(("", password, settings()["backup_password"])):
        src = _open(path, secret)
        try:
            src.execute("SELECT count(*) FROM sqlite_master").fetchone()
            return src
        except sqlite.DatabaseError:
            src.close()
    raise ValueError("That backup password doesn't open this backup." if password else
                     "This backup can't be opened with this app's key. If it was made with a backup password, enter it.")


def restore(path, password=""):
    """Checks a backup, then copies it over the live database. Raises ValueError if it can't be used."""
    src = _open_backup(path, password)
    try:
        ok = src.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        users = src.execute("SELECT count(*) FROM users").fetchone()[0] if "users" in tables else 0
    except sqlite.DatabaseError as exc:
        src.close()
        raise ValueError("This backup is damaged.") from exc
    if not ok or not users or not {"accounts", "snapshots", "transfers"} <= tables:
        src.close()
        raise ValueError("This file is not a complete MyFolio backup.")
    backup("beforerestore")
    chosen = connect()
    mine = {r["key"]: r["value"] for r in chosen.execute("SELECT key, value FROM settings")}
    chosen.close()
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
    save_settings(mine)  # what is set here wins over what was set when the backup was made
