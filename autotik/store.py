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
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS accounts(
                key TEXT PRIMARY KEY, account_id TEXT NOT NULL, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                secret TEXT NOT NULL, profile_id TEXT NOT NULL DEFAULT '', profile_name TEXT NOT NULL DEFAULT '',
                proxy_secret TEXT NOT NULL DEFAULT '', info TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'Sẵn sàng', media_dir TEXT NOT NULL DEFAULT '');
            CREATE UNIQUE INDEX IF NOT EXISTS account_profile ON accounts(profile_id) WHERE profile_id != '';
            CREATE TABLE IF NOT EXISTS proxies(key TEXT PRIMARY KEY, secret TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS leases(resource TEXT PRIMARY KEY, owner TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(profile_id TEXT PRIMARY KEY, cdp TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, account_key TEXT, mode TEXT, state TEXT,
                detail TEXT DEFAULT '', created TEXT DEFAULT CURRENT_TIMESTAMP, updated TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, account_key TEXT, message TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS media_claims(digest TEXT, account_key TEXT, state TEXT,
                job_id TEXT, path TEXT, caption TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(digest,account_key));
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, mode TEXT, secret TEXT, state TEXT, paused INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS update_requests(id TEXT PRIMARY KEY, run_id TEXT, version TEXT, state TEXT);
            CREATE TABLE IF NOT EXISTS profile_creations(account_key TEXT PRIMARY KEY,
                token TEXT NOT NULL, endpoint TEXT NOT NULL, before_ids TEXT NOT NULL,
                state TEXT NOT NULL, profile_id TEXT DEFAULT '');
        """)
        columns = {row[1] for row in self.db.execute('PRAGMA table_info(jobs)')}
        for name, declaration in (("run_id", "TEXT DEFAULT ''"), ("checkpoint", "TEXT DEFAULT ''")):
            if name not in columns:
                self.db.execute(f'ALTER TABLE jobs ADD COLUMN {name} {declaration}')
        if "workflow" not in {r[1] for r in self.db.execute('PRAGMA table_info(accounts)')}:
            self.db.execute("ALTER TABLE accounts ADD COLUMN workflow TEXT DEFAULT 'full'")
        if "opened" not in {r[1] for r in self.db.execute('PRAGMA table_info(sessions)')}:
            self.db.execute("ALTER TABLE sessions ADD COLUMN opened REAL DEFAULT 0")
        for name in ("core_version", "error_kind"):
            if name not in {r[1] for r in self.db.execute('PRAGMA table_info(profile_creations)')}:
                self.db.execute(f"ALTER TABLE profile_creations ADD COLUMN {name} TEXT DEFAULT ''")
        # A crash must never silently release browser/proxy ownership or retry a submitted post.
        self.db.execute("UPDATE jobs SET state='interrupted',updated=CURRENT_TIMESTAMP WHERE state IN ('queued','running')")
        self.db.execute("DELETE FROM media_claims WHERE state='reserved' AND job_id IN (SELECT id FROM jobs WHERE state='interrupted')")
        self.db.commit()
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

    def settings(self):
        with self.guard:
            result = dict(DEFAULT_SETTINGS)
            for row in self.db.execute("SELECT * FROM settings"):
                value = json.loads(row["value"])
                result[row["key"]] = self.vault.unseal(value) if row["key"] in ("mail_api_key", "github_token") else value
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
            for c in credentials:
                secret = self.vault.seal(json.dumps({"password": c.password, "mail_password": c.mail_password, "provider": c.provider}))
                self.db.execute("""INSERT INTO accounts(key,account_id,email,secret) VALUES(?,?,?,?)
                    ON CONFLICT(email) DO UPDATE SET account_id=excluded.account_id,secret=excluded.secret""",
                    (uuid.uuid4().hex, c.account_id, c.email, secret))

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
            fields["proxy_secret"] = self.vault.seal(fields.pop("proxy"))
        if "info" in fields:
            fields["info"] = json.dumps(fields["info"], ensure_ascii=False)
        with self.guard, self.db:
            try:
                self.db.execute("UPDATE accounts SET " + ",".join(k + "=?" for k in fields) + " WHERE key=?",
                                (*fields.values(), key))
            except sqlite3.IntegrityError:
                raise AppError("Profile này đã gắn với tài khoản khác.") from None

    def add_proxies(self, proxies):
        with self.guard, self.db:
            for spec in proxies:
                self.db.execute("INSERT OR REPLACE INTO proxies VALUES(?,?)",
                                (spec.endpoint, self.vault.seal(spec.raw + ("|" + spec.rotate_url if spec.rotate_url else ""))))

    def proxies(self):
        with self.guard:
            return [parse_proxy(self.vault.unseal(r[0])) for r in self.db.execute("SELECT secret FROM proxies ORDER BY key")]

    def acquire(self, resources, owner):
        with self.guard, self.db:
            if any(self.db.execute("SELECT 1 FROM leases WHERE resource=?", (r,)).fetchone() for r in resources):
                return False
            self.db.executemany("INSERT INTO leases VALUES(?,?)", ((r, owner) for r in resources))
            return True

    def release(self, owner):
        with self.guard, self.db:
            self.db.execute("DELETE FROM leases WHERE owner=?", (owner,))

    def leases(self):
        with self.guard:
            return [dict(r) for r in self.db.execute("SELECT * FROM leases")]

    def save_session(self, profile_id, cdp):
        with self.guard, self.db:
            self.db.execute("INSERT OR REPLACE INTO sessions(profile_id,cdp,opened) VALUES(?,?,?)", (profile_id, cdp, time.time()))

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

    def creation_attempt(self, key):
        with self.guard:
            row = self.db.execute("SELECT * FROM profile_creations WHERE account_key=?", (key,)).fetchone()
            return dict(row) if row else None

    def begin_creation(self, key, token, endpoint, before_ids, core_version=""):
        with self.guard, self.db:
            try:
                self.db.execute("INSERT INTO profile_creations(account_key,token,endpoint,before_ids,state,core_version) VALUES(?,?,?,?,?,?)",
                                (key, token, endpoint, json.dumps(before_ids), "submitted", core_version))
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
            self.db.execute("UPDATE jobs SET state=?,detail=?,updated=CURRENT_TIMESTAMP WHERE id=?", (state, detail, job_id))

    def event(self, key, message):
        with self.guard, self.db:
            self.db.execute("INSERT INTO events(account_key,message) VALUES(?,?)", (key, message))

    def events(self):
        with self.guard:
            return [dict(r) for r in self.db.execute("""SELECT e.created,a.account_id,e.message FROM events e
                LEFT JOIN accounts a ON e.account_key=a.key ORDER BY e.id DESC LIMIT 500""")]

    def claim_media(self, digest, account_key, job_id, path, caption, shared):
        with self.guard, self.db:
            if self.db.execute("SELECT 1 FROM media_claims WHERE digest=? AND account_key=?", (digest, account_key)).fetchone():
                return False
            if not shared and self.db.execute("SELECT 1 FROM media_claims WHERE digest=?", (digest,)).fetchone():
                return False
            self.db.execute("INSERT INTO media_claims(digest,account_key,state,job_id,path,caption) VALUES(?,?,'reserved',?,?,?)",
                            (digest, account_key, job_id, path, caption))
            return True

    def media_state(self, job_id, state):
        with self.guard, self.db:
            self.db.execute("UPDATE media_claims SET state=? WHERE job_id=?", (state, job_id))

    def release_unsubmitted(self, job_id):
        with self.guard, self.db:
            self.db.execute("DELETE FROM media_claims WHERE job_id=? AND state='reserved'", (job_id,))

    def media_history(self):
        with self.guard:
            return [dict(r) for r in self.db.execute("SELECT * FROM media_claims ORDER BY created DESC LIMIT 500")]

    def resolve_media(self, job_id, published):
        with self.guard, self.db:
            if published:
                self.db.execute("UPDATE media_claims SET state='confirmed_manual' WHERE job_id=? AND state='submitted'", (job_id,))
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
            return [dict(r) for r in self.db.execute("SELECT * FROM jobs WHERE run_id=? AND state='update_wait' ORDER BY rowid", (run_id,))]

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
