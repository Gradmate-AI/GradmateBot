"""SQLite queue and state machine. Every status change is a guarded compare-and-set,
so a double click or a restart cannot publish the same thing twice."""
import json
import sqlite3
import threading
from datetime import datetime, timezone

from .config import DATA

# making -> review -> approved -> publishing -> posted | partial | failed
#              \-> rejected / replaced (a newer version exists)
TRANSITIONS = {
    "making": {"review", "failed"},
    "review": {"approved", "rejected", "replaced"},
    "approved": {"publishing", "review", "rejected"},
    "publishing": {"posted", "partial", "failed", "approved"},
    "partial": {"publishing"},
    "failed": {"publishing", "rejected", "review"},
    "rejected": {"review"},
    "replaced": {"review"},
    "posted": set(),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS items(
  id INTEGER PRIMARY KEY, root_id INTEGER, parent_id INTEGER,
  kind TEXT NOT NULL, format TEXT NOT NULL, status TEXT NOT NULL,
  source_key TEXT, data TEXT NOT NULL DEFAULT '{}',
  title TEXT DEFAULT '', caption TEXT DEFAULT '', media TEXT DEFAULT '[]',
  targets TEXT, scheduled_for TEXT, error TEXT,
  thread_id INTEGER, message_id INTEGER, approved_by TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS publications(
  item_id INTEGER NOT NULL, integration_id TEXT NOT NULL, platform TEXT, name TEXT,
  status TEXT NOT NULL, post_id TEXT, url TEXT, error TEXT, updated_at TEXT NOT NULL,
  PRIMARY KEY(item_id, integration_id));
CREATE TABLE IF NOT EXISTS runs(key TEXT PRIMARY KEY, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS clips(
  id INTEGER PRIMARY KEY, path TEXT NOT NULL, note TEXT, author TEXT,
  used INTEGER DEFAULT 0, created_at TEXT NOT NULL);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path=None):
        self.con = sqlite3.connect(str(path or DATA / "studio.db"), check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock, self.con:
            self.con.executescript(SCHEMA)

    def q(self, sql, *args):
        with self.lock:
            return [dict(r) for r in self.con.execute(sql, args).fetchall()]

    def x(self, sql, *args):
        with self.lock, self.con:
            return self.con.execute(sql, args)

    # items ---------------------------------------------------------------
    @staticmethod
    def _row(r):
        r = dict(r)
        for k in ("data", "media", "targets"):
            r[k] = json.loads(r[k]) if r[k] else None
        return r

    def create(self, kind, fmt, parent=None, **fields) -> dict:
        cur = self.x("INSERT INTO items(kind,format,status,parent_id,root_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                     kind, fmt, "making", parent and parent["id"], parent and parent["root_id"], now(), now())
        if not parent:
            self.x("UPDATE items SET root_id=id WHERE id=?", cur.lastrowid)
        return self.update(cur.lastrowid, **fields)

    def get(self, item_id) -> dict | None:
        rows = self.q("SELECT * FROM items WHERE id=?", item_id)
        return self._row(rows[0]) if rows else None

    def update(self, item_id, **fields) -> dict:
        if "status" in fields:
            raise ValueError("use move() to change status")
        if fields:
            vals = [json.dumps(v) if k in ("data", "media", "targets") and v is not None else v for k, v in fields.items()]
            self.x(f"UPDATE items SET {','.join(k + '=?' for k in fields)}, updated_at=? WHERE id=?", *vals, now(), item_id)
        return self.get(item_id)

    def move(self, item_id, to, *, frm=None, **fields) -> bool:
        """Atomically move to a new status. False if the item was not in an allowed state."""
        allowed = [s for s, t in TRANSITIONS.items() if to in t and (frm is None or s in ([frm] if isinstance(frm, str) else frm))]
        if not allowed:
            return False
        cur = self.x(f"UPDATE items SET status=?, updated_at=? WHERE id=? AND status IN ({','.join('?' * len(allowed))})",
                     to, now(), item_id, *allowed)
        if cur.rowcount != 1:
            return False
        if fields:
            self.update(item_id, **fields)
        return True

    def by_status(self, *statuses):
        return [self._row(r) for r in self.con.execute(
            f"SELECT * FROM items WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY id", statuses).fetchall()]

    def versions(self, root_id):
        return [self._row(r) for r in self.con.execute("SELECT * FROM items WHERE root_id=? ORDER BY id", (root_id,)).fetchall()]

    def used_keys(self, kind) -> set:
        """Sources already used. Failed attempts do not burn a source."""
        return {r["source_key"] for r in self.q(
            "SELECT source_key FROM items WHERE kind=? AND source_key IS NOT NULL AND status!='failed'", kind)}

    # schedule bookkeeping --------------------------------------------------
    def claim_run(self, key) -> bool:
        return self.x("INSERT OR IGNORE INTO runs(key,at) VALUES(?,?)", key, now()).rowcount == 1

    def setting(self, key, default=None):
        r = self.q("SELECT value FROM settings WHERE key=?", key)
        return json.loads(r[0]["value"]) if r else default

    def set_setting(self, key, value):
        self.x("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, json.dumps(value))

    # publications ------------------------------------------------------------
    def set_pub(self, item_id, integ, status, *, post_id=None, url=None, error=None):
        self.x("""INSERT INTO publications VALUES(?,?,?,?,?,?,?,?,?)
                  ON CONFLICT(item_id,integration_id) DO UPDATE SET status=excluded.status,
                  post_id=COALESCE(excluded.post_id,post_id), url=COALESCE(excluded.url,url),
                  error=excluded.error, updated_at=excluded.updated_at""",
               item_id, integ["id"], integ.get("identifier"), integ.get("name"), status, post_id, url, error, now())

    def pubs(self, item_id):
        return self.q("SELECT * FROM publications WHERE item_id=? ORDER BY platform", item_id)
