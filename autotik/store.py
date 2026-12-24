import json
from pathlib import Path
import sqlite3
import threading
import uuid
import time

from .models import DEFAULT_SETTINGS, AppError, parse_proxy
from .security import SecretBox


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.vault = SecretBox(self.path.parent)
        self.guard = threading.RLock()
        self.creating_profiles = set()
        self.closing_owners = set()
        self.cleanup_failures = {}
        self.proxy_aliases = {}
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS schema_migrations(name TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS account_groups(
                id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE);
            CREATE TABLE IF NOT EXISTS accounts(
                key TEXT PRIMARY KEY, account_id TEXT NOT NULL, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                secret TEXT NOT NULL, profile_id TEXT NOT NULL DEFAULT '', profile_name TEXT NOT NULL DEFAULT '',
                proxy_secret TEXT NOT NULL DEFAULT '', info TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'Sẵn sàng', media_dir TEXT NOT NULL DEFAULT '');
            CREATE UNIQUE INDEX IF NOT EXISTS account_profile ON accounts(profile_id) WHERE profile_id != '';
            CREATE TABLE IF NOT EXISTS trash(key TEXT PRIMARY KEY, account_id TEXT,
                email TEXT UNIQUE COLLATE NOCASE, profile_id TEXT, profile_name TEXT, data TEXT,
                deleted_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS proxies(key TEXT PRIMARY KEY, secret TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS leases(resource TEXT PRIMARY KEY, owner TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(profile_id TEXT PRIMARY KEY, cdp TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, account_key TEXT, mode TEXT, state TEXT,
                detail TEXT DEFAULT '', created TEXT DEFAULT CURRENT_TIMESTAMP, updated TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, account_key TEXT, message TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS errors(id INTEGER PRIMARY KEY AUTOINCREMENT, account_id TEXT,
                mode TEXT, message TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS media_claims(digest TEXT, account_key TEXT, state TEXT,
                job_id TEXT, path TEXT, caption TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(digest,account_key));
            CREATE TABLE IF NOT EXISTS media_cleanup(digest TEXT,path TEXT,not_before REAL,
                state TEXT DEFAULT 'pending',last_error TEXT DEFAULT '',PRIMARY KEY(digest,path));
            CREATE TABLE IF NOT EXISTS media_cleanup_requests(job_id TEXT,digest TEXT,path TEXT,PRIMARY KEY(job_id,digest,path));
            CREATE TABLE IF NOT EXISTS profile_deletions(id TEXT PRIMARY KEY,account_key TEXT UNIQUE,
                account_id TEXT,profile_id TEXT,profile_name TEXT,endpoint TEXT,gpm_path TEXT,gpm_mode TEXT,
                excluded_ids TEXT,state TEXT DEFAULT 'pending',last_error TEXT DEFAULT '',next_try REAL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, mode TEXT, secret TEXT, state TEXT, paused INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS update_requests(id TEXT PRIMARY KEY, run_id TEXT, version TEXT, state TEXT);
            CREATE TABLE IF NOT EXISTS profile_creations(account_key TEXT PRIMARY KEY,
                token TEXT NOT NULL, endpoint TEXT NOT NULL, before_ids TEXT NOT NULL,
                state TEXT NOT NULL, profile_id TEXT DEFAULT '');
        """)
        if "confirmed_at" not in {r[1] for r in self.db.execute("PRAGMA table_info(media_claims)")}:
            self.db.execute("ALTER TABLE media_claims ADD COLUMN confirmed_at TEXT")
        self.db.execute("""UPDATE media_claims SET confirmed_at=created
            WHERE confirmed_at IS NULL AND state IN ('confirmed','confirmed_manual')""")
        self.db.execute("CREATE INDEX IF NOT EXISTS confirmed_media ON media_claims(account_key,job_id) WHERE confirmed_at IS NOT NULL")
        columns = {row[1] for row in self.db.execute('PRAGMA table_info(jobs)')}
        for name, declaration in (("run_id", "TEXT DEFAULT ''"), ("checkpoint", "TEXT DEFAULT ''")):
            if name not in columns:
                self.db.execute(f'ALTER TABLE jobs ADD COLUMN {name} {declaration}')
        if "group_id" not in {r[1] for r in self.db.execute('PRAGMA table_info(accounts)')}:
            self.db.execute("ALTER TABLE accounts ADD COLUMN group_id INTEGER REFERENCES account_groups(id) ON DELETE SET NULL")
        if "workflow" not in {r[1] for r in self.db.execute('PRAGMA table_info(accounts)')}:
            self.db.execute("ALTER TABLE accounts ADD COLUMN workflow TEXT DEFAULT 'full'")
        if "opened" not in {r[1] for r in self.db.execute('PRAGMA table_info(sessions)')}:
            self.db.execute("ALTER TABLE sessions ADD COLUMN opened REAL DEFAULT 0")
        if "process" not in {r[1] for r in self.db.execute('PRAGMA table_info(sessions)')}:
            self.db.execute("ALTER TABLE sessions ADD COLUMN process TEXT DEFAULT ''")
        for name in ("core_version", "error_kind"):
            if name not in {r[1] for r in self.db.execute('PRAGMA table_info(profile_creations)')}:
                self.db.execute(f"ALTER TABLE profile_creations ADD COLUMN {name} TEXT DEFAULT ''")
        # A crash must never silently release browser/proxy ownership or retry a submitted post.
        self.db.execute("UPDATE jobs SET state='interrupted',updated=CURRENT_TIMESTAMP WHERE state IN ('queued','running')")
        self.db.execute("""DELETE FROM media_claims WHERE state='reserved' AND (
            job_id IN (SELECT id FROM jobs WHERE state='interrupted')
            OR (instr(job_id,':')>0 AND substr(job_id,1,instr(job_id,':')-1) IN (SELECT id FROM jobs WHERE state='interrupted')))""")
        self.db.execute("UPDATE media_cleanup SET state='pending' WHERE state='working'")
        self.db.execute("UPDATE profile_deletions SET state='pending' WHERE state='working'")
        if self.db.execute("INSERT OR IGNORE INTO schema_migrations(name) VALUES('error_history_v1')").rowcount:
            self.db.execute("""INSERT INTO errors(account_id,mode,message,created)
                SELECT a.account_id,j.mode,j.detail,j.updated FROM jobs j LEFT JOIN accounts a ON a.key=j.account_key
                WHERE j.state IN ('failed','needs_manual','uncertain') AND j.detail!='' ORDER BY j.updated""")
        self.db.commit()
        self._migrate_proxy_identity()
        bootstrap = self.path.parent / "mail-bootstrap.enc"
        if bootstrap.is_file():
            self.save_settings({"mail_api_key": self.vault.unseal(bootstrap.read_text(encoding="ascii"))})
            bootstrap.unlink()
        machine_bootstrap = self.path.parent / "mail-bootstrap-machine.enc"
        if machine_bootstrap.is_file():
            from .security import unseal
            self.save_settings({"mail_api_key": unseal(machine_bootstrap.read_text(encoding="ascii"))})
            machine_bootstrap.unlink()

    def close(self):
        with self.guard:
            self.db.close()

    def _remember_proxy(self, spec):
        if spec.raw:
            with self.guard:
                self.proxy_aliases[spec.locks[0]] = "proxy:" + spec.endpoint

    def conflict_resources(self, resources):
        with self.guard:
            return set(resources) | {self.proxy_aliases[r] for r in resources if r in self.proxy_aliases}

    def _migrate_proxy_identity(self):
        """Recover credential variants that the previous endpoint-only inventory overwrote."""
        with self.guard, self.db:
            old = list(self.db.execute("SELECT key,secret FROM proxies ORDER BY rowid"))
            accounts = list(self.db.execute("SELECT profile_id,proxy_secret FROM accounts WHERE proxy_secret!=''"))
            records = []
            by_profile = {}
            for row in old:
                spec = parse_proxy(self.vault.unseal(row["secret"]), allow_empty=True)
                if spec.raw:
                    records.append((spec, row["secret"]))
                    self._remember_proxy(spec)
            for row in accounts:
                spec = parse_proxy(self.vault.unseal(row["proxy_secret"]), allow_empty=True)
                if spec.raw:
                    records.append((spec, row["proxy_secret"]))
                    self._remember_proxy(spec)
                    if row["profile_id"]:
                        by_profile[row["profile_id"]] = spec
            if self.db.execute("SELECT 1 FROM schema_migrations WHERE name='proxy_credentials_v2'").fetchone():
                return
            for spec, encoded in records:
                self.db.execute("INSERT OR IGNORE INTO proxies VALUES(?,?)", (spec.storage_key, encoded))
            for row in old:
                spec = parse_proxy(self.vault.unseal(row["secret"]), allow_empty=True)
                if row["key"] != spec.storage_key:
                    self.db.execute("DELETE FROM proxies WHERE key=?", (row["key"],))
            leases = list(self.db.execute("SELECT * FROM leases"))
            for lease in leases:
                profiles = [r[0][8:] for r in leases if r["owner"] == lease["owner"] and r["resource"].startswith("profile:")]
                for pid in profiles:
                    spec = by_profile.get(pid)
                    if not spec or lease["resource"] != "proxy:" + spec.endpoint:
                        continue
                    existing = self.db.execute("SELECT owner FROM leases WHERE resource=?", (spec.locks[0],)).fetchone()
                    if existing and existing[0] != lease["owner"]:
                        continue
                    self.db.execute("INSERT OR IGNORE INTO leases VALUES(?,?)", (spec.locks[0], lease["owner"]))
                    self.db.execute("DELETE FROM leases WHERE resource=? AND owner=?", (lease["resource"], lease["owner"]))
            self.db.execute("INSERT INTO schema_migrations VALUES('proxy_credentials_v2')")

    def settings(self):
        with self.guard:
            result = dict(DEFAULT_SETTINGS)
            stored_keys = set()
            for row in self.db.execute("SELECT * FROM settings"):
                stored_keys.add(row["key"])
                value = json.loads(row["value"])
                result[row["key"]] = self.vault.unseal(value) if row["key"] in ("mail_api_key", "github_token") else value
            if "photo_count" in stored_keys:
                if "photo_min" not in stored_keys:
                    result["photo_min"] = result["photo_count"]
                if "photo_max" not in stored_keys:
                    result["photo_max"] = result["photo_count"]
            if not result["github_repo"]:
                from .release_config import DEFAULT_GITHUB_REPO
                result["github_repo"] = DEFAULT_GITHUB_REPO
            return result

    def save_settings(self, values):
        with self.guard, self.db:
            for key, value in values.items():
                if key not in DEFAULT_SETTINGS:
                    continue
                if key in ("mail_api_key", "github_token"):
                    value = self.vault.seal(value)
                self.db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(value, ensure_ascii=False)))

    def import_accounts(self, credentials):
        if len({c.email.lower() for c in credentials}) != len(credentials):
            raise AppError("Danh sách có email trùng. Chưa nhập dữ liệu.")
        with self.guard, self.db:
            trashed = {r[0].lower() for r in self.db.execute("SELECT email FROM trash")}
            if any(c.email.lower() in trashed for c in credentials):
                raise AppError("Có tài khoản đang nằm trong Thùng rác. Khôi phục hoặc xóa vĩnh viễn trước khi nhập lại.")
            for c in credentials:
                secret = self.vault.seal(json.dumps({"password": c.password, "mail_password": c.mail_password, "provider": c.provider}))
                # Fill in a row that "Đồng bộ GPM" listed for this id, keeping its profile.
                placeholders = list(self.db.execute(
                    "SELECT key FROM accounts WHERE account_id=? AND email LIKE '%@gpm.local'", (c.account_id,)))
                if len(placeholders) == 1 and not self.db.execute("SELECT 1 FROM accounts WHERE email=?", (c.email,)).fetchone():
                    self.db.execute("UPDATE accounts SET email=?,secret=? WHERE key=?", (c.email, secret, placeholders[0][0]))
                    continue
                self.db.execute("""INSERT INTO accounts(key,account_id,email,secret) VALUES(?,?,?,?)
                    ON CONFLICT(email) DO UPDATE SET account_id=excluded.account_id,secret=excluded.secret""",
                    (uuid.uuid4().hex, c.account_id, c.email, secret))

    def groups(self):
        with self.guard:
            return {r["id"]: r["name"] for r in self.db.execute("SELECT * FROM account_groups ORDER BY name COLLATE NOCASE")}

    def save_group(self, name, group_id=None):
        name = name.strip()
        if not name or len(name) > 80 or name.casefold() == "chưa phân nhóm":
            raise AppError("Nhập tên nhóm từ 1 đến 80 ký tự, khác tên Chưa phân nhóm.")
        with self.guard, self.db:
            if any(n.casefold() == name.casefold() and i != group_id for i, n in self.groups().items()):
                raise AppError("Tên nhóm đã tồn tại.")
            if group_id is None:
                return self.db.execute("INSERT INTO account_groups(name) VALUES(?)", (name,)).lastrowid
            self.db.execute("UPDATE account_groups SET name=? WHERE id=?", (name, group_id))
            return group_id

    def delete_group(self, group_id):
        with self.guard, self.db:
            self.db.execute("DELETE FROM account_groups WHERE id=?", (group_id,))

    def assign_group(self, keys, group_id):
        with self.guard, self.db:
            if group_id and group_id not in self.groups():
                raise AppError("Nhóm đã bị xóa.")
            self.db.executemany("UPDATE accounts SET group_id=? WHERE key=?",
                                [(group_id or None, key) for key in keys])

    def accounts(self):
        with self.guard:
            rows = [dict(r) for r in self.db.execute("SELECT a.*,CASE WHEN c.state!='linked' THEN 1 ELSE 0 END AS creation_pending FROM accounts a LEFT JOIN profile_creations c ON c.account_key=a.key ORDER BY a.rowid")]
        for r in rows:
            r.update(json.loads(self.vault.unseal(r.pop("secret"))))
            r["proxy"] = self.vault.unseal(r.pop("proxy_secret"))
            r["info"] = json.loads(r["info"])
        return rows

    def account(self, key):
        return next((r for r in self.accounts() if r["key"] == key), None)

    def update(self, key, **fields):
        allowed = {"profile_id", "profile_name", "status", "info", "proxy", "media_dir", "workflow"}
        if not fields or set(fields) - allowed:
            raise ValueError("Invalid account fields")
        if "proxy" in fields:
            self._remember_proxy(parse_proxy(fields["proxy"], allow_empty=True))
            fields["proxy_secret"] = self.vault.seal(fields.pop("proxy"))
        if "info" in fields:
            fields["info"] = json.dumps(fields["info"], ensure_ascii=False)
        with self.guard, self.db:
            try:
                self.db.execute("UPDATE accounts SET " + ",".join(k + "=?" for k in fields) + " WHERE key=?",
                                (*fields.values(), key))
            except sqlite3.IntegrityError:
                raise AppError("Profile này đã gắn với tài khoản khác.") from None

    def set_workflows(self, keys, mode):
        with self.guard, self.db:
            self.db.executemany("UPDATE accounts SET workflow=? WHERE key=?", [(mode, key) for key in keys])

    def add_proxies(self, proxies):
        with self.guard, self.db:
            for spec in proxies:
                self._remember_proxy(spec)
                self.db.execute("INSERT OR REPLACE INTO proxies VALUES(?,?)",
                                (spec.storage_key, self.vault.seal(spec.raw + ("|" + spec.rotate_url if spec.rotate_url else ""))))

    def proxies(self):
        with self.guard:
            return [parse_proxy(self.vault.unseal(r[0])) for r in self.db.execute("SELECT secret FROM proxies ORDER BY rowid")]

    def acquire(self, resources, owner):
        with self.guard, self.db:
            if any(self.db.execute("SELECT 1 FROM leases WHERE resource=?", (r,)).fetchone() for r in self.conflict_resources(resources)):
                return False
            self.db.executemany("INSERT INTO leases VALUES(?,?)", ((r, owner) for r in resources))
            return True

    def adopt_manual(self, resources, job_id, account_key):
        """Transfer only this app's idle/manual session, never an active worker."""
        with self.guard, self.db:
            target = self.db.execute("SELECT account_key,state FROM jobs WHERE id=?", (job_id,)).fetchone()
            profile = next((r for r in resources if r.startswith("profile:")), None)
            lease = self.db.execute("SELECT owner FROM leases WHERE resource=?", (profile,)).fetchone()
            if not target or target[0] != account_key or target[1] != "queued" or not lease:
                return False
            if not self.db.execute("SELECT 1 FROM sessions WHERE profile_id=?", (profile[8:],)).fetchone():
                return False
            old_owner = lease[0]
            if old_owner in self.closing_owners:
                return False
            old_job = self.db.execute("SELECT account_key,state FROM jobs WHERE id=?", (old_owner,)).fetchone()
            if not old_owner.startswith("manual:") and not (old_job and old_job[0] == account_key and old_job[1] in ("manual", "needs_manual")):
                return False
            held = {r[0] for r in self.db.execute("SELECT resource FROM leases WHERE owner=?", (old_owner,))}
            if held != set(resources):
                return False
            self.db.execute("UPDATE leases SET owner=? WHERE owner=?", (job_id, old_owner))
            if old_job:
                self.db.execute("UPDATE jobs SET state='closed',detail='Chuyển phiên thủ công sang tác vụ mới' WHERE id=?", (old_owner,))
            return True

    def release(self, owner):
        with self.guard, self.db:
            self.cleanup_failures.pop(owner, None)
            self.db.execute("DELETE FROM leases WHERE owner=?", (owner,))

    def leases(self):
        with self.guard:
            return [dict(r) for r in self.db.execute("SELECT * FROM leases")]

    def lease_snapshots(self):
        with self.guard:
            groups = {}
            for row in self.db.execute("SELECT * FROM leases"):
                groups.setdefault(row["owner"], []).append(row["resource"])
            result = []
            for owner, resources in groups.items():
                profiles = [r[8:] for r in resources if r.startswith("profile:")]
                sessions = []
                for pid in profiles:
                    row = self.db.execute("SELECT * FROM sessions WHERE profile_id=?", (pid,)).fetchone()
                    if row:
                        sessions.append(dict(row))
                job = self.db.execute("SELECT state,mode,run_id,account_key FROM jobs WHERE id=?", (owner,)).fetchone()
                result.append({"owner": owner, "resources": sorted(resources), "sessions": sessions,
                               "active": bool(job and job[0] in ("running", "queued", "update_wait")),
                               "state": job[0] if job else "", "mode": job[1] if job else "manual",
                               "run_id": job[2] if job else "", "account_key": job[3] if job else ""})
            return result

    def claim_lease_cleanup(self, snapshot):
        with self.guard:
            owner = snapshot["owner"]
            if owner in self.closing_owners:
                return False
            current = next((s for s in self.lease_snapshots() if s["owner"] == owner), None)
            if current != snapshot or snapshot["active"]:
                return False
            self.closing_owners.add(owner)
            return True

    def end_lease_cleanup(self, owner):
        with self.guard:
            self.closing_owners.discard(owner)

    def release_idle_lease(self, snapshot, engine_idle=False, finishing_cleanup=False):
        """Release exactly the inspected generation; never clear a newly opened session.

        engine_idle is only supplied by the UI while its scheduler is stopped and
        starting another run is blocked by the foreground task.
        """
        owner = snapshot["owner"]
        with self.guard, self.db:
            if owner in self.closing_owners and not finishing_cleanup:
                return False
            current = sorted(r[0] for r in self.db.execute("SELECT resource FROM leases WHERE owner=?", (owner,)))
            if not current or current != snapshot["resources"]:
                return False
            job = self.db.execute("SELECT state FROM jobs WHERE id=?", (owner,)).fetchone()
            if not engine_idle and job and job[0] in ("running", "queued", "update_wait"):
                return False
            profiles = [r[8:] for r in current if r.startswith("profile:")]
            expected = {s["profile_id"]: s for s in snapshot["sessions"]}
            for pid in profiles:
                row = self.db.execute("SELECT * FROM sessions WHERE profile_id=?", (pid,)).fetchone()
                if (dict(row) if row else None) != expected.get(pid):
                    return False
            self.db.execute("DELETE FROM leases WHERE owner=?", (owner,))
            self.cleanup_failures.pop(owner, None)
            for pid in profiles:
                self.db.execute("DELETE FROM sessions WHERE profile_id=?", (pid,))
                self.db.execute("UPDATE accounts SET status='Đã gỡ khóa phiên cũ' WHERE profile_id=?", (pid,))
            if job and job[0] in ("running", "queued"):
                self.db.execute("UPDATE jobs SET state='interrupted',detail='Đã gỡ khóa phiên cũ khi lượt chạy đã dừng' WHERE id=?", (owner,))
                self.db.execute("DELETE FROM media_claims WHERE (job_id=? OR job_id LIKE ?) AND state='reserved'", (owner, owner + ":%"))
            return True

    def save_session(self, profile_id, cdp, process=None):
        if not isinstance(process, dict):
            process = None
        with self.guard, self.db:
            previous = self.db.execute("SELECT cdp,process FROM sessions WHERE profile_id=?", (profile_id,)).fetchone()
            encoded = json.dumps(process) if process else previous[1] if previous and previous[0] == cdp else ""
            self.db.execute("INSERT OR REPLACE INTO sessions(profile_id,cdp,opened,process) VALUES(?,?,?,?)", (profile_id, cdp, time.time(), encoded))

    def session_process(self, profile_id):
        with self.guard:
            row = self.db.execute("SELECT process FROM sessions WHERE profile_id=?", (profile_id,)).fetchone()
            return json.loads(row[0]) if row and row[0] else None

    def session(self, profile_id):
        with self.guard:
            row = self.db.execute("SELECT cdp FROM sessions WHERE profile_id=?", (profile_id,)).fetchone()
            return row[0] if row else None

    def sessions(self):
        with self.guard:
            return [dict(r) for r in self.db.execute("SELECT * FROM sessions")]

    def externally_closed(self, profile_id, expected_cdp):
        with self.guard, self.db:
            current = self.db.execute("SELECT cdp FROM sessions WHERE profile_id=?", (profile_id,)).fetchone()
            if not current or current[0] != expected_cdp:
                return False
            leases = list(self.db.execute("SELECT owner FROM leases WHERE resource=?", ("profile:" + profile_id,)))
            for lease in leases:
                if lease[0] in self.closing_owners:
                    return False
                row = self.db.execute("SELECT state FROM jobs WHERE id=?", (lease[0],)).fetchone()
                if row and row[0] in ("running", "queued", "update_wait"):
                    return False
            for lease in leases:
                self.db.execute("DELETE FROM leases WHERE owner=?", (lease[0],))
                self.db.execute("UPDATE jobs SET state='closed',detail='Đã tự đóng cửa sổ profile' WHERE id=?", (lease[0],))
            self.db.execute("DELETE FROM sessions WHERE profile_id=?", (profile_id,))
            self.db.execute("UPDATE accounts SET status='Profile đã đóng' WHERE profile_id=?", (profile_id,))
            return True

    def delete_account(self, key):
        with self.guard, self.db:
            self.db.execute("DELETE FROM profile_creations WHERE account_key=?", (key,))
            self.db.execute("DELETE FROM accounts WHERE key=?", (key,))

    def move_to_trash(self, keys):
        """Hide accounts but keep their data and GPM profile so they can be restored."""
        with self.guard, self.db:
            moved = 0
            for key in keys:
                row = self.db.execute("SELECT * FROM accounts WHERE key=?", (key,)).fetchone()
                if not row:
                    continue
                creation = self.db.execute("SELECT * FROM profile_creations WHERE account_key=?", (key,)).fetchone()
                data = json.dumps({"account": dict(row), "creation": dict(creation) if creation else None}, ensure_ascii=False)
                self.db.execute("INSERT OR REPLACE INTO trash(key,account_id,email,profile_id,profile_name,data) VALUES(?,?,?,?,?,?)",
                                (key, row["account_id"], row["email"], row["profile_id"], row["profile_name"], data))
                self.db.execute("UPDATE jobs SET state='cancelled',detail='Người dùng đã xóa tài khoản' WHERE account_key=? AND state IN ('queued','update_wait')", (key,))
                self.db.execute("""DELETE FROM media_claims WHERE account_key=? AND state='reserved' AND (
                    job_id IN (SELECT id FROM jobs WHERE state='cancelled')
                    OR (instr(job_id,':')>0 AND substr(job_id,1,instr(job_id,':')-1) IN (SELECT id FROM jobs WHERE state='cancelled')))""", (key,))
                self.db.execute("DELETE FROM profile_creations WHERE account_key=?", (key,))
                self.db.execute("DELETE FROM accounts WHERE key=?", (key,))
                self.db.execute("INSERT INTO events(account_key,message) VALUES(?,?)", (key, "Đã chuyển vào thùng rác " + row["account_id"]))
                moved += 1
            return moved

    def trash(self):
        with self.guard:
            return [dict(r) for r in self.db.execute(
                "SELECT key,account_id,email,profile_id,profile_name,datetime(deleted_at,'localtime') AS deleted_at FROM trash ORDER BY deleted_at DESC, rowid DESC")]

    def trashed_profile_ids(self):
        with self.guard:
            return {r[0] for r in self.db.execute("SELECT profile_id FROM trash WHERE profile_id!=''")}

    def _insert_row(self, table, row):
        columns = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
        row = {k: v for k, v in row.items() if k in columns}
        self.db.execute(f"INSERT INTO {table}({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))

    def restore_from_trash(self, keys):
        with self.guard, self.db:
            restored = 0
            for key in keys:
                entry = self.db.execute("SELECT data FROM trash WHERE key=?", (key,)).fetchone()
                if not entry:
                    continue
                data = json.loads(entry[0])
                account = dict(data["account"], status="Sẵn sàng")
                if account.get("group_id") not in self.groups():
                    account["group_id"] = None
                try:
                    self._insert_row("accounts", account)
                except sqlite3.IntegrityError:
                    raise AppError("Email hoặc profile này đã được tài khoản khác sử dụng; chưa khôi phục.") from None
                if data["creation"]:
                    self._insert_row("profile_creations", data["creation"])
                self.db.execute("DELETE FROM trash WHERE key=?", (key,))
                restored += 1
            return restored

    def purge_from_trash(self, keys, settings):
        """Permanent delete: queue removal of the GPM profile and forget the account."""
        purged = 0
        for key in keys:
            with self.guard:
                entry = self.db.execute("SELECT data FROM trash WHERE key=?", (key,)).fetchone()
                if not entry:
                    continue
                account = json.loads(entry[0])["account"]
                with self.db:
                    self.db.execute("DELETE FROM trash WHERE key=?", (key,))
                self.request_profile_delete(account, settings)
                purged += 1
        return purged

    def request_profile_delete(self, account, settings):
        """Forget the selected row immediately; retain only the GPM deletion target."""
        with self.guard, self.db:
            existing = self.db.execute("SELECT id FROM profile_deletions WHERE account_key=?", (account["key"],)).fetchone()
            if existing:
                return existing[0]
            request = uuid.uuid4().hex
            excluded = [r[0] for r in self.db.execute("SELECT profile_id FROM accounts WHERE key!=? AND profile_id!=''", (account["key"],))]
            excluded += list(self.trashed_profile_ids() - {account["profile_id"]})
            self.db.execute("""INSERT INTO profile_deletions(id,account_key,account_id,profile_id,profile_name,endpoint,gpm_path,gpm_mode,excluded_ids)
                VALUES(?,?,?,?,?,?,?,?,?)""", (request, account["key"], account["account_id"], account["profile_id"],
                account["profile_name"], settings["gpm_url"].rstrip("/"), settings.get("gpm_path", ""), settings.get("gpm_mode", "auto"), json.dumps(excluded)))
            self.db.execute("UPDATE jobs SET state='cancelled',detail='Người dùng đã xóa tài khoản' WHERE account_key=? AND state IN ('queued','update_wait')", (account["key"],))
            self.db.execute("""DELETE FROM media_claims WHERE account_key=? AND state='reserved' AND (
                job_id IN (SELECT id FROM jobs WHERE state='cancelled')
                OR (instr(job_id,':')>0 AND substr(job_id,1,instr(job_id,':')-1) IN (SELECT id FROM jobs WHERE state='cancelled')))""", (account["key"],))
            self.db.execute("DELETE FROM profile_creations WHERE account_key=?", (account["key"],))
            self.db.execute("DELETE FROM accounts WHERE key=?", (account["key"],))
            self.db.execute("INSERT INTO events(account_key,message) VALUES(?,?)", (account["key"], "Đã xóa tài khoản " + account["account_id"] + "; đang dọn profile GPM"))
            return request

    def profile_deletion_requests(self, ids=None):
        with self.guard:
            rows = [dict(r) for r in self.db.execute("SELECT * FROM profile_deletions WHERE state='pending' AND next_try<=?", (time.time(),))]
        return [r for r in rows if ids is None or r["id"] in ids]

    def claim_profile_deletion(self, request):
        with self.guard, self.db:
            if request["account_key"] in self.creating_profiles:
                return False
            if self.db.execute("SELECT 1 FROM jobs WHERE account_key=? AND state='running'", (request["account_key"],)).fetchone():
                return False
            return self.db.execute("UPDATE profile_deletions SET state='working' WHERE id=? AND state='pending'", (request["id"],)).rowcount == 1

    def profile_deletion_result(self, request_id, done, error=""):
        with self.guard, self.db:
            if not done and error:
                self.db.execute("""INSERT INTO errors(account_id,mode,message)
                    SELECT account_id,'delete',? FROM profile_deletions WHERE id=? AND last_error!=?""",
                    (error, request_id, error))
            self.db.execute("UPDATE profile_deletions SET state=?,last_error=?,next_try=? WHERE id=?",
                            ("done" if done else "pending", error, 0 if done else time.time()+15, request_id))
            if done:
                self.db.execute("DELETE FROM profile_creations WHERE account_key=(SELECT account_key FROM profile_deletions WHERE id=?)", (request_id,))
                self.db.execute("UPDATE media_claims SET state='abandoned' WHERE account_key=(SELECT account_key FROM profile_deletions WHERE id=?) AND state IN ('reserved','submitted')", (request_id,))

    def profile_deletion_pending(self, account_id, endpoint):
        with self.guard:
            return bool(self.db.execute("SELECT 1 FROM profile_deletions WHERE (account_id=? OR profile_name=?) AND endpoint=? AND state!='done'", (account_id, account_id, endpoint.rstrip("/"))).fetchone())

    def deleting_profile_ids(self, endpoint):
        with self.guard:
            return {r[0] for r in self.db.execute("SELECT profile_id FROM profile_deletions WHERE endpoint=? AND state!='done' AND profile_id!=''", (endpoint.rstrip("/"),))}

    def creation_attempt(self, key):
        with self.guard:
            row = self.db.execute("SELECT * FROM profile_creations WHERE account_key=?", (key,)).fetchone()
            return dict(row) if row else None

    def creation_started(self, key):
        with self.guard:
            if not self.db.execute("SELECT 1 FROM accounts WHERE key=?", (key,)).fetchone():
                return False
            self.creating_profiles.add(key)
            return True

    def creation_finished(self, key):
        with self.guard:
            self.creating_profiles.discard(key)

    def begin_creation(self, key, token, endpoint, before_ids, core_version=""):
        with self.guard, self.db:
            if not self.db.execute("SELECT 1 FROM accounts WHERE key=?", (key,)).fetchone():
                return False
            try:
                self.db.execute("INSERT INTO profile_creations(account_key,token,endpoint,before_ids,state,core_version) VALUES(?,?,?,?,?,?)",
                                (key, token, endpoint, json.dumps(before_ids), "submitted", core_version))
                return True
            except sqlite3.IntegrityError:
                raise AppError("Đã có lần tạo profile chưa xử lý. Khôi phục liên kết trước khi tạo lại.") from None

    def failed_creation(self, key, kind):
        with self.guard, self.db:
            self.db.execute("UPDATE profile_creations SET state=?,error_kind=? WHERE account_key=? AND state!='linked'",
                            ("rejected" if kind == "rejected" else "uncertain", kind, key))

    def clear_creation_after_check(self, key, expected_token):
        with self.guard, self.db:
            current = self.db.execute("SELECT profile_id FROM accounts WHERE key=?", (key,)).fetchone()
            if not current or current[0]:
                raise AppError("Tài khoản đã thay đổi liên kết. Tải lại bảng trước khi thử lại.")
            cursor = self.db.execute("DELETE FROM profile_creations WHERE account_key=? AND token=? AND state!='linked'", (key, expected_token))
            if cursor.rowcount != 1:
                raise AppError("Lần tạo profile đã thay đổi. Kiểm tra lại trước khi thử lại.")
            self.db.execute("INSERT INTO events(account_key,message) VALUES(?,?)", (key, "Người dùng xác nhận thử tạo lại sau khi đối chiếu GPM không thấy profile tương ứng"))

    def link_created_profile(self, key, profile_id, name):
        with self.guard, self.db:
            current = self.db.execute("SELECT profile_id FROM accounts WHERE key=?", (key,)).fetchone()
            if not current or (current[0] and current[0] != str(profile_id)):
                raise AppError("Liên kết tài khoản đã thay đổi; tải lại bảng trước khi khôi phục.")
            try:
                self.db.execute("UPDATE accounts SET profile_id=?,profile_name=?,status=? WHERE key=? AND profile_id=''",
                                (str(profile_id), name, "Đã liên kết profile GPM", key))
                self.db.execute("UPDATE profile_creations SET state='linked',profile_id=? WHERE account_key=?",
                                (str(profile_id), key))
            except sqlite3.IntegrityError:
                raise AppError("Profile này đã gắn với tài khoản khác.") from None

    def relink_profile(self, key, profile_id, name):
        """Point an account at a profile found in this machine's GPM."""
        with self.guard, self.db:
            try:
                self.db.execute("UPDATE accounts SET profile_id=?,profile_name=?,status=? WHERE key=?",
                                (str(profile_id), name, "Đã đồng bộ từ GPM", key))
            except sqlite3.IntegrityError:
                raise AppError("Profile này đã gắn với tài khoản khác.") from None
            self.db.execute("DELETE FROM profile_creations WHERE account_key=?", (key,))

    def add_gpm_accounts(self, profiles):
        """List GPM profiles that have no login data yet; importing the same id later fills it in."""
        added = 0
        secret = self.vault.seal(json.dumps({"password": "", "mail_password": "", "provider": "webmail"}))
        with self.guard, self.db:
            for profile in profiles:
                key = uuid.uuid4().hex
                added += self.db.execute("""INSERT OR IGNORE INTO accounts(key,account_id,email,secret,profile_id,profile_name,status)
                    VALUES(?,?,?,?,?,?,?)""", (key, profile["name"], f"gpm-{profile['id']}@gpm.local", secret,
                    profile["id"], profile["name"], "Đã đồng bộ từ GPM (chưa có mật khẩu)")).rowcount
                if profile.get("proxy") and self.db.execute("SELECT 1 FROM accounts WHERE key=?", (key,)).fetchone():
                    self.update_proxy_in_transaction(key, profile["proxy"])
        return added

    def update_proxy_in_transaction(self, key, proxy):
        self._remember_proxy(parse_proxy(proxy, allow_empty=True))
        self.db.execute("UPDATE accounts SET proxy_secret=? WHERE key=?", (self.vault.seal(proxy), key))

    def remove_session(self, profile_id):
        with self.guard, self.db:
            self.db.execute("DELETE FROM sessions WHERE profile_id=?", (profile_id,))

    def new_job(self, account_key, mode, run_id=""):
        job = uuid.uuid4().hex
        with self.guard, self.db:
            self.db.execute("INSERT INTO jobs(id,account_key,mode,state,run_id) VALUES(?,?,?,'queued',?)", (job, account_key, mode, run_id))
        return job

    def job(self, job_id, state, detail=""):
        with self.guard, self.db:
            if state in ("failed", "needs_manual", "uncertain"):
                self.db.execute("""INSERT INTO errors(account_id,mode,message)
                    SELECT a.account_id,j.mode,? FROM jobs j LEFT JOIN accounts a ON a.key=j.account_key
                    WHERE j.id=? AND (j.state!=? OR j.detail!=?)""",
                    (detail or "Tác vụ gặp lỗi", job_id, state, detail))
            self.db.execute("UPDATE jobs SET state=?,detail=?,updated=CURRENT_TIMESTAMP WHERE id=?", (state, detail, job_id))

    def record_error(self, key, mode, message):
        with self.guard, self.db:
            self.db.execute("""INSERT INTO errors(account_id,mode,message)
                VALUES((SELECT account_id FROM accounts WHERE key=?),?,?)""", (key, mode, message))

    def errors(self):
        with self.guard:
            return [dict(r) for r in self.db.execute("""SELECT id,datetime(created,'localtime') AS created,
                account_id,mode,message FROM errors ORDER BY id DESC LIMIT 500""")]

    def delete_errors(self, ids, *, all_through=None):
        with self.guard, self.db:
            if all_through is not None:
                self.db.execute("DELETE FROM errors WHERE id<=?", (all_through,))
            else:
                self.db.executemany("DELETE FROM errors WHERE id=?", [(i,) for i in ids])

    def claim_media(self, digest, account_key, job_id, path, caption, shared):
        import os
        path = os.path.normcase(str(Path(path).resolve()))
        with self.guard, self.db:
            if self.db.execute("SELECT 1 FROM media_cleanup WHERE digest=? AND path=? AND state IN ('pending','working')", (digest, path)).fetchone():
                return False
            if self.db.execute("SELECT 1 FROM media_claims WHERE digest=? AND account_key=?", (digest, account_key)).fetchone():
                return False
            if not shared and self.db.execute("SELECT 1 FROM media_claims WHERE digest=?", (digest,)).fetchone():
                return False
            self.db.execute("INSERT INTO media_claims(digest,account_key,state,job_id,path,caption) VALUES(?,?,'reserved',?,?,?)",
                            (digest, account_key, job_id, path, caption))
            return True

    def queue_cleanup(self, digest, path, not_before, job_id=""):
        import os
        path = os.path.normcase(str(Path(path).resolve()))
        with self.guard, self.db:
            if job_id and self.db.execute("INSERT OR IGNORE INTO media_cleanup_requests VALUES(?,?,?)", (job_id, digest, path)).rowcount == 0:
                return
            self.db.execute("""INSERT INTO media_cleanup(digest,path,not_before) VALUES(?,?,?)
                ON CONFLICT(digest,path) DO UPDATE SET
                not_before=CASE WHEN state IN ('deleted','retained') THEN excluded.not_before ELSE MIN(not_before,excluded.not_before) END,
                state=CASE WHEN state IN ('deleted','retained') THEN 'pending' ELSE state END""", (digest, path, not_before))

    def pending_cleanup(self):
        with self.guard:
            return [dict(r) for r in self.db.execute("SELECT * FROM media_cleanup WHERE state='pending' AND not_before<=? LIMIT 32", (time.time(),))]

    def acquire_cleanup(self, record):
        import os
        with self.guard, self.db:
            for row in self.db.execute("SELECT path FROM media_claims WHERE digest=? AND state IN ('reserved','submitted')", (record["digest"],)):
                if os.path.normcase(str(Path(row[0]).resolve())) == record["path"]:
                    return False
            cursor = self.db.execute("UPDATE media_cleanup SET state='working' WHERE digest=? AND path=? AND state='pending' AND not_before<=?",
                                     (record["digest"], record["path"], time.time()))
            return cursor.rowcount == 1

    def cleanup_result(self, record, state, error=""):
        with self.guard, self.db:
            if error:
                self.db.execute("""INSERT INTO errors(mode,message)
                    SELECT 'cleanup',? FROM media_cleanup WHERE digest=? AND path=? AND last_error!=?""",
                    (error, record["digest"], record["path"], error))
            self.db.execute("UPDATE media_cleanup SET state=?,last_error=?,not_before=CASE WHEN ?='pending' THEN ? ELSE not_before END WHERE digest=? AND path=?",
                            (state, error, state, time.time()+30, record["digest"], record["path"]))

    def media_state(self, job_id, state):
        with self.guard, self.db:
            self.db.execute("""UPDATE media_claims SET state=?, confirmed_at=CASE
                WHEN ? IN ('confirmed','confirmed_manual') THEN COALESCE(confirmed_at,CURRENT_TIMESTAMP)
                ELSE confirmed_at END WHERE job_id=?""", (state, state, job_id))

    def publication_counts(self):
        from .media import VIDEO_EXTS
        suffixes = " OR ".join("lower(path) LIKE ?" for _ in VIDEO_EXTS)
        with self.guard:
            rows = self.db.execute(f"""WITH posts AS (
                SELECT account_key,job_id,MAX({suffixes}) AS video,
                       date(MIN(confirmed_at),'localtime')=date('now','localtime') AS today
                FROM media_claims WHERE confirmed_at IS NOT NULL AND state IN ('confirmed','confirmed_manual')
                GROUP BY account_key,job_id)
                SELECT account_key,SUM(video) videos,SUM(today*video) videos_today,SUM(today) posts_today
                FROM posts GROUP BY account_key""", tuple("%" + ext for ext in VIDEO_EXTS))
            return {r["account_key"]: dict(r) for r in rows}

    def release_unsubmitted(self, job_id):
        with self.guard, self.db:
            self.db.execute("DELETE FROM media_claims WHERE (job_id=? OR job_id LIKE ?) AND state='reserved'", (job_id, job_id + ":%"))

    def media_history(self):
        with self.guard:
            return [dict(r) for r in self.db.execute("SELECT * FROM media_claims ORDER BY created DESC LIMIT 500")]

    def resolve_media(self, job_id, published):
        with self.guard, self.db:
            if published:
                self.db.execute("""UPDATE media_claims SET state='confirmed_manual',
                    confirmed_at=COALESCE(confirmed_at,CURRENT_TIMESTAMP) WHERE job_id=? AND state='submitted'""", (job_id,))
            else:
                self.db.execute("DELETE FROM media_claims WHERE job_id=? AND state='submitted'", (job_id,))

    def create_run(self, settings, mode):
        run_id = uuid.uuid4().hex
        with self.guard, self.db:
            self.db.execute("INSERT INTO runs(id,mode,secret,state) VALUES(?,?,?,'active')",
                            (run_id, mode, self.vault.seal(json.dumps(settings, ensure_ascii=False))))
        return run_id

    def run(self, run_id):
        with self.guard:
            row = self.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise AppError("Không tìm thấy lượt chạy cần khôi phục.")
        result = dict(row)
        result["settings"] = json.loads(self.vault.unseal(result.pop("secret")))
        return result

    def run_state(self, run_id, state, paused=False):
        with self.guard, self.db:
            self.db.execute("UPDATE runs SET state=?,paused=? WHERE id=?", (state, int(paused), run_id))

    def resume_jobs(self, run_id):
        with self.guard:
            return [dict(r) for r in self.db.execute("SELECT * FROM jobs WHERE run_id=? AND state IN ('update_wait','update_close_wait') ORDER BY rowid", (run_id,))]

    def checkpoint(self, job_id, progress=None):
        with self.guard:
            if progress is not None:
                with self.db:
                    self.db.execute("UPDATE jobs SET checkpoint=?,updated=CURRENT_TIMESTAMP WHERE id=?",
                                    (self.vault.seal(json.dumps(progress, ensure_ascii=False)), job_id))
                return progress
            row = self.db.execute("SELECT checkpoint FROM jobs WHERE id=?", (job_id,)).fetchone()
        return json.loads(self.vault.unseal(row[0])) if row and row[0] else {}

    def job_media(self, job_id):
        with self.guard:
            return [dict(r) for r in self.db.execute("SELECT * FROM media_claims WHERE job_id=?", (job_id,))]

    def create_update(self, version, run_id=""):
        update_id = uuid.uuid4().hex
        with self.guard, self.db:
            self.db.execute("INSERT INTO update_requests VALUES(?,?,?,'prepared')", (update_id, run_id, version))
        return update_id

    def update_request(self, update_id):
        with self.guard:
            row = self.db.execute("SELECT * FROM update_requests WHERE id=?", (update_id,)).fetchone()
            return dict(row) if row else None

    def consume_update(self, update_id):
        with self.guard, self.db:
            changed = self.db.execute("UPDATE update_requests SET state='resumed' WHERE id=? AND state='prepared'", (update_id,)).rowcount
            return bool(changed)
