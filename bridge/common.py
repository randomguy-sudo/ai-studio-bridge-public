"""Shared state for the ChatGPT <-> Claude Code bridge: config, SQLite queue, audit log, flags, processes.

Standard library only. The MCP server (launched by tunnel-client), the worker, devlink and ctl all import this.
Works on Windows, macOS and Linux.
"""
import datetime as _dt
import hashlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import time
import uuid

IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW: no console flash for child processes on Windows

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
STATE = os.path.join(ROOT, "state")
DB_PATH = os.path.join(STATE, "bridge.db")
AUDIT_PATH = os.path.join(STATE, "audit.jsonl")
STOP_FLAG = os.path.join(STATE, "STOP")
RUNS = os.path.join(STATE, "runs")
WORKSPACES = os.path.join(ROOT, "workspaces")

TERMINAL = ("done", "failed", "cancelled", "interrupted", "for_chatgpt", "answered")
FROM_CLAUDE = "from_claude"  # kind of a message a live Claude session started (status for_chatgpt -> answered)
TEXT_EXT = {".md", ".txt", ".json", ".csv", ".lua", ".luau"}
IMG_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
# Files ChatGPT may hand to Claude (send_message attachments/files). Claude Code's Read tool handles all of these.
ATTACH_EXT = TEXT_EXT | set(IMG_EXT) | {".pdf", ".py", ".js", ".ts", ".html", ".css", ".yaml", ".yml", ".toml",
                                        ".xml", ".log", ".gif"}
MIME_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif",
            "application/pdf": ".pdf", "text/plain": ".txt", "text/markdown": ".md", "text/csv": ".csv",
            "application/json": ".json"}
LIVE_FRESH = 30  # seconds: a live-session listener counts as listening if seen this recently

_SECRET = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|_\|WARNING:-DO-NOT-SHARE-THIS[^\s\"']*"
    r"|(?i:bearer)\s+[A-Za-z0-9._~+/-]{20,}=*"
    r"|(?i:\b(?:password|passwd|api[_-]?key|secret|token|cookie)\b)\s*[:=]\s*[\"']?[^\s\"']{6,})")


def redact(text):
    """Mask things that look like keys, tokens, cookies or passwords before text leaves the PC."""
    return _SECRET.sub("[masked]", text or "")


KINDS = ["discussion", "proposal", "review_request", "playtest_result", "error_report",
         "decision_review", "question", "status_request"]

DEFAULT_LIMITS = {
    "max_message_chars": 12000, "max_reply_chars": 20000, "task_timeout_minutes": 20, "max_tasks_per_day": 40,
    "max_tasks_per_thread_per_hour": 8, "max_turns_per_thread": 40, "max_queued_tasks": 5,
    "max_daily_equivalent_usd": 60, "max_wait_seconds": 50, "dedupe_minutes": 10, "max_chat_log_chars": 100000,
    "max_chat_logs_per_day": 20, "max_claude_posts_per_day": 20,
    "max_attachments": 5, "max_attachment_bytes": 5_000_000, "max_attachment_chars": 40000,
}
DEFAULT_ROLES = {
    "chatgpt": "creative director and strategist (ideas, design, research, planning, reviews, QA; challenges Claude)",
    "claude": "lead developer and technical director (code, architecture, testing, performance, docs; "
              "challenges ChatGPT)",
}
# Hosts ChatGPT's file download links may point to (send_message `files`). Suffix match; HTTPS only.
DEFAULT_DOWNLOAD_HOSTS = ["oaiusercontent.com", "openai.com", "chatgpt.com"]


class ConfigError(Exception):
    pass


def now():
    return time.time()


def iso(ts=None):
    return _dt.datetime.fromtimestamp(ts or now()).astimezone().isoformat(timespec="seconds")


def load_config(path=None):
    """config.json with defaults filled in, so an older config keeps working when new settings appear."""
    path = path or CONFIG_PATH
    if not os.path.exists(path):
        raise ConfigError(f"No config.json in {ROOT}. Run: python bridge/ctl.py init  (or copy config.example.json "
                          "to config.json and edit it).")
    with open(path, encoding="utf-8") as f:
        try:
            cfg = json.load(f)
        except json.JSONDecodeError as e:
            raise ConfigError(f"config.json is not valid JSON: {e}") from None
    cfg["limits"] = {**DEFAULT_LIMITS, **(cfg.get("limits") or {})}
    cfg["roles"] = {**DEFAULT_ROLES, **(cfg.get("roles") or {})}
    cfg["vault"] = cfg.get("vault") or os.path.join(ROOT, "notes")
    cfg.setdefault("transcripts_dir", os.path.join("Bridge", "Threads"))
    cfg.setdefault("chatgpt_logs_dir", os.path.join("Bridge", "ChatGPT"))
    cfg.setdefault("claude_exe", "claude")
    cfg.setdefault("model", None)
    cfg.setdefault("progress", True)
    cfg.setdefault("claude_session_roots", [])
    cfg.setdefault("file_download_hosts", DEFAULT_DOWNLOAD_HOSTS)
    cfg.setdefault("tool_profiles", {})
    cfg.setdefault("projects", {})
    return cfg


def audit(event, **fields):
    """Append one line to the audit log. Never pass secrets here."""
    os.makedirs(STATE, exist_ok=True)
    rec = {"ts": iso(), "event": event, "pid": os.getpid(), **fields}
    with open(AUDIT_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def stopped():
    return os.path.exists(STOP_FLAG)


def connect():
    os.makedirs(STATE, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=10000")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS threads(
        id TEXT PRIMARY KEY, project TEXT NOT NULL, title TEXT,
        claude_session_id TEXT NOT NULL, session_started INTEGER DEFAULT 0,
        status TEXT DEFAULT 'active', turns INTEGER DEFAULT 0,
        created_at REAL, updated_at REAL);
    CREATE TABLE IF NOT EXISTS tasks(
        id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, project TEXT NOT NULL,
        kind TEXT, message TEXT, client_request_id TEXT, msg_hash TEXT,
        status TEXT NOT NULL, cancel_requested INTEGER DEFAULT 0,
        created_at REAL, started_at REAL, finished_at REAL,
        reply TEXT, error TEXT, worker_pid INTEGER, claude_pid INTEGER,
        equiv_usd REAL, duration_ms INTEGER, num_turns INTEGER);
    CREATE UNIQUE INDEX IF NOT EXISTS uq_req ON tasks(thread_id, client_request_id)
        WHERE client_request_id IS NOT NULL;
    CREATE INDEX IF NOT EXISTS ix_status ON tasks(status, created_at);
    CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
    """)
    # Additive migrations: older code ignores the new columns, so old and new processes can share one database.
    cols = {r["name"] for r in db.execute("PRAGMA table_info(tasks)")}
    if "attachments" not in cols:
        try:
            db.execute("ALTER TABLE tasks ADD COLUMN attachments TEXT")
        except sqlite3.OperationalError:  # another process added it first
            pass
    return db


def kv_get(db, key, default=None):
    row = db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def kv_set(db, key, value):
    db.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, str(value)))


def live_projects(cfg):
    """Projects whose messages go to the owner's live Claude Code session instead of the headless worker."""
    return [k for k, v in cfg["projects"].items() if v.get("mode") == "live"]


def live_get(db, project):
    raw = kv_get(db, "live:" + project)
    return json.loads(raw) if raw else None


def live_set(db, project, reg):
    if reg is None:
        db.execute("DELETE FROM kv WHERE key=?", ("live:" + project,))
    else:
        kv_set(db, "live:" + project, json.dumps(reg))


def new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def msg_hash(text):
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


def day_start():
    t = _dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return t.timestamp()


def usage_today(db):
    row = db.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(equiv_usd),0) usd FROM tasks "
        "WHERE created_at>=? AND status!='cancelled' AND kind IS NOT ?", (day_start(), FROM_CLAUDE)).fetchone()
    return {"tasks": row["n"], "equivalent_usd": round(row["usd"], 2)}


def workspace(project):
    path = os.path.join(WORKSPACES, project)
    os.makedirs(os.path.join(path, "artifacts"), exist_ok=True)
    return path


def artifacts_dir(project, thread_id):
    path = os.path.join(workspace(project), "artifacts", thread_id)
    os.makedirs(path, exist_ok=True)
    return path


def inbox_dir(project, thread_id, create=True):
    """Files ChatGPT handed to Claude for a thread. Inside the project's workspace, so a headless run can Read them."""
    path = os.path.join(workspace(project), "inbox", thread_id)
    if create:
        os.makedirs(path, exist_ok=True)
    return path


def under(root, path):
    """True if path is root or inside it (both already resolved). Different drives are never inside."""
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:
        return False


def rel_join(base, rel):
    """Join a relative path written with / or \\ onto base, the same way on every OS."""
    parts = [p for p in re.split(r"[\\/]+", rel or "") if p]
    return os.path.join(base, *parts) if parts else base


def safe_vault_path(cfg, rel):
    """Resolve a vault-relative path and refuse anything outside the vault."""
    vault = os.path.realpath(cfg["vault"])
    full = os.path.realpath(rel_join(vault, rel))
    if not under(vault, full):
        raise ValueError("path outside vault")
    return full


def clean_title(s, n=60):
    """A file-name-safe, single-line title (no path or Obsidian link characters)."""
    s = "".join(c for c in (s or "") if c not in '\\/:*?"<>|#^[]' and c >= " ")
    return " ".join(s.split())[:n].strip() or "untitled"


def unique_path(folder, name):
    stem, ext = os.path.splitext(name)
    path, i = os.path.join(folder, name), 2
    while os.path.exists(path):
        path, i = os.path.join(folder, f"{stem} ({i}){ext}"), i + 1
    return path


def chat_log_path(cfg, stem):
    """A new .md path in the vault's ChatGPT log folder. Never returns an existing file."""
    folder = safe_vault_path(cfg, cfg["chatgpt_logs_dir"])
    os.makedirs(folder, exist_ok=True)
    return unique_path(folder, stem + ".md")


def transcript_path(cfg, project, thread):
    title = clean_title(thread["title"], 60)
    day = _dt.datetime.fromtimestamp(thread["created_at"]).strftime("%Y-%m-%d")
    rel = os.path.join(cfg["transcripts_dir"], clean_title(cfg["projects"][project]["title"].split(" (")[0], 60),
                       f"{day} {title} ({thread['id']}).md")
    return safe_vault_path(cfg, rel)


def claude_command(cfg):
    """claude_exe may be a path or a command list (e.g. ["node", "cli.js"]); returns the argv prefix."""
    exe = cfg.get("claude_exe") or "claude"
    return list(exe) if isinstance(exe, list) else [exe]


# ---- processes (Windows, macOS, Linux) ----

def pid_alive(pid):
    if not pid:
        return False
    pid = int(pid)
    if IS_WIN:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not h:
            return False
        try:
            return k.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT: still running
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)  # signal 0 only checks; on Windows os.kill would terminate, hence the branch above
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def pid_command(pid):
    """The process's image name / command line, lower-cased ('' if gone)."""
    if not pid:
        return ""
    if IS_WIN:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"], capture_output=True,
                           text=True, creationflags=NO_WINDOW)
    else:
        r = subprocess.run(["ps", "-p", str(int(pid)), "-o", "command="], capture_output=True, text=True)
    return (r.stdout or "").strip().lower()


def kill_tree(pid):
    """Stop a process and its children. On macOS/Linux the worker starts Claude in its own process group."""
    if not pid:
        return
    pid = int(pid)
    if IS_WIN:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, sig)
            else:
                os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        for _ in range(30):
            if not pid_alive(pid):
                return
            time.sleep(0.1)


def bridge_tunnel_pids():
    """PIDs of the tunnel-client processes that belong to THIS bridge: run from its bin/ folder or with its
    state/tunnel profile. Any other tunnel-client on the computer (another bridge, or the real bridge while the
    tests run a sandbox copy) is left alone."""
    marks = [os.path.join(ROOT, "bin"), os.path.join(STATE, "tunnel")]
    marks = {os.path.normcase(m) for p in marks for m in (p, os.path.realpath(p))}
    if IS_WIN:
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='tunnel-client.exe'\" | "
              "ForEach-Object { \"$($_.ProcessId)`t$($_.ExecutablePath)`t$($_.CommandLine)\" }")
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                             text=True, creationflags=NO_WINDOW).stdout or ""
        rows = [r.split("\t", 2) for r in out.splitlines() if r.count("\t") >= 2]
    else:
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout or ""
        rows = []
        for line in out.splitlines():
            pid, _, cmd = line.strip().partition(" ")
            exe = cmd.split(" ", 1)[0]
            if os.path.basename(exe) == "tunnel-client":
                rows.append((pid, exe, cmd))
    pids = []
    for pid, exe, cmd in rows:
        exe_real = os.path.normcase(os.path.realpath(exe)) if exe else ""
        cmd = os.path.normcase(cmd)
        if pid.strip().isdigit() and any(under(m, exe_real) or m in cmd for m in marks):
            pids.append(int(pid))
    return pids
