"""Baza SQLite z indeksem wiadomości (pliki PST pozostają nietknięte)."""
import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("PST_DANE") or os.path.join(BASE_DIR, "dane")
DB_PATH = os.path.join(DATA_DIR, "indeks.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS archives(
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    created TEXT
);
CREATE TABLE IF NOT EXISTS pst_files(
    id INTEGER PRIMARY KEY,
    archive_id INTEGER NOT NULL REFERENCES archives(id),
    path TEXT NOT NULL UNIQUE,
    name TEXT,
    size INTEGER,
    mtime REAL,
    status TEXT,
    started TEXT,
    finished TEXT,
    items INTEGER DEFAULT 0,
    errors INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS folders(
    id INTEGER PRIMARY KEY,
    archive_id INTEGER NOT NULL,
    parent_id INTEGER,
    name TEXT,
    path TEXT NOT NULL,
    kind TEXT,
    items INTEGER DEFAULT 0,
    total INTEGER DEFAULT 0,
    UNIQUE(archive_id, path)
);
CREATE TABLE IF NOT EXISTS messages(
    id INTEGER PRIMARY KEY,
    archive_id INTEGER NOT NULL,
    folder_id INTEGER NOT NULL,
    file_id INTEGER NOT NULL,
    loc TEXT NOT NULL,
    cls TEXT,
    subject TEXT,
    sender_name TEXT,
    sender_email TEXT,
    to_text TEXT,
    cc_text TEXT,
    bcc_text TEXT,
    dt TEXT,
    att_count INTEGER DEFAULT 0,
    size INTEGER,
    internet_id TEXT,
    body_kind TEXT
);
CREATE INDEX IF NOT EXISTS ix_msg_folder_dt ON messages(folder_id, dt);
CREATE INDEX IF NOT EXISTS ix_msg_archive_dt ON messages(archive_id, dt);
CREATE INDEX IF NOT EXISTS ix_msg_dt ON messages(dt);
CREATE UNIQUE INDEX IF NOT EXISTS ix_msg_file_loc ON messages(file_id, loc);
CREATE TABLE IF NOT EXISTS attachments(
    id INTEGER PRIMARY KEY,
    message_id INTEGER NOT NULL,
    idx INTEGER NOT NULL,
    name TEXT,
    size INTEGER,
    mime TEXT,
    cid TEXT,
    method INTEGER,
    hidden INTEGER
);
CREATE INDEX IF NOT EXISTS ix_att_msg ON attachments(message_id);
CREATE TABLE IF NOT EXISTS access_log(
    id INTEGER PRIMARY KEY,
    ts TEXT,
    user TEXT,
    action TEXT,
    message_id INTEGER,
    detail TEXT
);
"""

FTS_COLUMNS = ("subject", "sender", "rcpt", "body", "att")


def has_fts5(conn):
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp._fts5_test USING fts5(x)")
        conn.execute("DROP TABLE IF EXISTS temp._fts5_test")
        return True
    except sqlite3.OperationalError:
        return False


def connect(readonly=False):
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=OFF")
    return conn


def init(conn):
    conn.executescript(SCHEMA)
    exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE name='fts'").fetchone()
    if not exists:
        if has_fts5(conn):
            conn.execute(
                "CREATE VIRTUAL TABLE fts USING fts5(%s, tokenize='unicode61 remove_diacritics 2')"
                % ", ".join(FTS_COLUMNS))
        else:  # awaryjnie: zwykła tabela + LIKE
            conn.execute("CREATE TABLE fts(rowid INTEGER PRIMARY KEY, %s)"
                         % ", ".join(c + " TEXT" for c in FTS_COLUMNS))
    conn.commit()


def fts_is_virtual(conn):
    row = conn.execute("SELECT sql FROM sqlite_master WHERE name='fts'").fetchone()
    return bool(row and "fts5" in (row[0] or "").lower())
