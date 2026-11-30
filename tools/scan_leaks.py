"""Scan a folder (and optionally its git history) for anything personal before you share it.

  python tools/scan_leaks.py [FOLDER] [--private-config config.json] [--terms tools/personal_terms.txt] [--git]

Looks for: user-profile paths (C:\\Users\\<name>, /home/<name>, /Users/<name>), email addresses, API keys and tokens,
OpenAI tunnel IDs, your Claude account's email and IDs (read locally from ~/.claude.json and the environment; never
printed), words from your personal terms file, names derived from your private config (user name, folders, project
names), and files that must never be shared (config.json, state/, the queue database, transcripts, keys, exports).
With --git it also scans every commit and the commit authors' emails.

Exit code 1 if anything HIGH was found. A line containing `leak-scan: allow` is skipped (for test fixtures).
Standard library only. Nothing is sent anywhere.
"""
import argparse
import json
import os
import re
import subprocess
import sys

SKIP_DIRS = {".git", "__pycache__", "node_modules"}
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".exe", ".zip", ".pdf", ".ico", ".db"}
ALLOW_MARK = "leak-scan: allow"

FORBIDDEN_FILES = [
    (re.compile(r"(^|/)config\.json$"), "your private config"),
    (re.compile(r"(^|/)(state|workspaces)/"), "runtime state (queue, audit log, transcripts, Claude runs)"),
    (re.compile(r"\.(db|sqlite3?|jsonl)$"), "a database or transcript"),
    (re.compile(r"(^|/)\.env$|\.(key|pem|p12|pfx)$|(^|/)id_(rsa|ed25519)"), "a key or secrets file"),
    (re.compile(r"(^|/)\.credentials\.json$|(^|/)\.claude\.json$|(^|/)runtime\.key$"), "a credentials file"),
    (re.compile(r"\.zip$"), "an archive (a ChatGPT export holds every chat)"),
    (re.compile(r"(^|/)personal_terms\.txt$"), "your personal terms list"),
]
PATTERNS = [
    ("Windows user folder", re.compile(r"[A-Za-z]:(?:\\\\|\\|/)+Users(?:\\\\|\\|/)+([^\\/\s\"'<>|:*?]+)", re.I),
     {"<you>", "you", "username", "%username%", "public", "default", "<name>", "name", "$env:username"}),
    ("home folder", re.compile(r"/(?:home|Users)/([A-Za-z0-9._-]+)/"), {"user", "you", "runner", "username", "name"}),
    ("email address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), None),
    ("OpenAI tunnel ID", re.compile(r"tunnel_[0-9a-f]{16,}"), None),
    ("API key or token", re.compile(
        r"sk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}|(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}"
        r"|xox[abprs]-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), None),
]
EMAIL_OK = re.compile(r"(^noreply@|@users\.noreply\.github\.com$|@example\.(com|org|net)$|^git@github\.com$)", re.I)
UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
GENERIC = {"bridge", "general", "ai studio bridge", "bridge test", "notes", "obsidian", "desktop", "documents",
           "projects", "bridge maintenance session", "my app", "chatgpt", "claude"}


def mask(s):
    return s if len(s) <= 6 else s[:4] + "…" + f"({len(s)} chars)"


def account_terms():
    """Your Claude account's email and IDs, from this computer only. Returned as (label, value)."""
    out = []
    for var, label in (("CLAUDE_CODE_USER_EMAIL", "Claude account email"),
                       ("CLAUDE_CODE_ACCOUNT_UUID", "Claude account ID"),
                       ("CLAUDE_CODE_ORGANIZATION_UUID", "Claude organization ID")):
        if os.environ.get(var):
            out.append((label, os.environ[var]))
    try:
        with open(os.path.join(os.path.expanduser("~"), ".claude.json"), encoding="utf-8") as f:
            acct = json.load(f).get("oauthAccount") or {}
        for key, label in (("emailAddress", "Claude account email"), ("accountUuid", "Claude account ID"),
                           ("organizationUuid", "Claude organization ID"), ("displayName", "Claude display name")):
            v = acct.get(key)
            if isinstance(v, str) and len(v) >= 4:
                out.append((label, v))
    except (OSError, ValueError, AttributeError):
        pass
    return [(lbl, v) for lbl, v in out if v]


def config_terms(path):
    """Names that identify you, derived from your private config.json: user name, folders, projects."""
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    terms, paths = set(), []

    def walk(v):
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, str):
            paths.append(v)
    walk(cfg)
    for s in paths:
        for m in PATTERNS[0][1].finditer(s):
            terms.add(m.group(1))
        if re.match(r"^[A-Za-z]:[\\/]|^/", s):  # an absolute path: its own name and the folder names under the user
            parts = [p for p in re.split(r"[\\/]+", s) if p]
            terms.update(p for p in parts[3:] if not p.lower().endswith((".exe", ".md")) and not p.startswith("."))
            terms.add(s.replace("\\\\", "\\"))
    for rel in [cfg.get("transcripts_dir"), cfg.get("chatgpt_logs_dir")] + [
            f for p in (cfg.get("projects") or {}).values() for f in p.get("context_files", []) + [p.get("context_dir")]]:
        if rel:
            terms.add(re.split(r"[\\/]+", rel)[0])
    for key, p in (cfg.get("projects") or {}).items():
        terms.add(key)
        terms.add(str(p.get("title", "")).split(" (")[0])
    return sorted(t for t in terms if len(t) >= 4 and t.lower() not in GENERIC
                  and not t.lower().startswith(("python", "appdata", "programs", "local")))


def file_terms(path):
    with open(path, encoding="utf-8") as f:
        return [ln.strip() for ln in f if ln.strip() and not ln.lstrip().startswith("#")]


class Scanner:
    def __init__(self, terms=(), secret_terms=()):
        self.terms = [(t, re.compile(re.escape(t), re.I)) for t in terms]
        self.secret_terms = [(lbl, re.compile(re.escape(v), re.I)) for lbl, v in secret_terms]
        self.findings = []

    def add(self, level, where, what, detail):
        self.findings.append((level, where, what, detail))

    def scan_text(self, where, text):
        for n, line in enumerate(text.splitlines(), 1):
            if ALLOW_MARK in line:
                continue
            loc = f"{where}:{n}"
            for label, rx in self.secret_terms:
                if rx.search(line):
                    self.add("HIGH", loc, label, "(value not shown)")
            for term, rx in self.terms:
                if rx.search(line):
                    self.add("HIGH", loc, "personal term", term)
            for label, rx, ok in PATTERNS:
                for m in rx.finditer(line):
                    val = m.group(1) if rx.groups else m.group(0)
                    if ok is not None and val.lower() in ok:
                        continue
                    if label == "email address" and EMAIL_OK.search(val):
                        continue
                    self.add("HIGH", loc, label, mask(m.group(0)))
            for m in UUID.finditer(line):
                self.add("WARN", loc, "UUID (could be a session or account ID)", m.group(0)[:8] + "…")

    def scan_tree(self, root):
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for name in sorted(files):
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                for rx, why in FORBIDDEN_FILES:
                    if rx.search(rel):
                        self.add("HIGH", rel, "file that must not be shared", why)
                for term, rx in self.terms:
                    if rx.search(rel):
                        self.add("HIGH", rel, "personal term in a file name", term)
                if os.path.splitext(name)[1].lower() in BINARY_EXT:
                    continue
                try:
                    with open(full, encoding="utf-8") as f:
                        self.scan_text(rel, f.read())
                except UnicodeDecodeError:
                    self.add("WARN", rel, "binary file", "not scanned")

    def scan_git(self, root):
        def git(*a):
            return subprocess.run(["git", "-C", root, *a], capture_output=True, text=True, encoding="utf-8",
                                  errors="replace").stdout
        for line in git("log", "--all", "--format=%h %ae %ce").splitlines():
            sha, *emails = line.split()
            for e in emails:
                if not EMAIL_OK.search(e):
                    self.add("HIGH", f"commit {sha}", "author/committer email", mask(e))
                for label, rx in self.secret_terms:
                    if rx.search(e):
                        self.add("HIGH", f"commit {sha}", label, "(value not shown)")
        sha = "?"
        for line in git("log", "--all", "-p", "--format=@@commit %h", "--no-color").splitlines():
            if line.startswith("@@commit "):
                sha = line.split()[1]
            elif line.startswith("+") and not line.startswith("+++"):
                before = len(self.findings)
                self.scan_text(f"history {sha}", line[1:])
                self.findings[before:] = [f for f in self.findings[before:] if f[0] == "HIGH"]  # skip UUID noise


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", nargs="?", default=".")
    ap.add_argument("--private-config", help="your private config.json, to derive names that identify you")
    ap.add_argument("--terms", help="a file of extra personal words, one per line")
    ap.add_argument("--git", action="store_true", help="also scan every commit in the folder's git history")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    terms = []
    if a.private_config:
        terms += config_terms(a.private_config)
    if a.terms:
        terms += file_terms(a.terms)
    s = Scanner(sorted(set(terms), key=str.lower), account_terms())
    s.scan_tree(a.folder)
    if a.git:
        s.scan_git(a.folder)
    high = [f for f in s.findings if f[0] == "HIGH"]
    if a.json:
        print(json.dumps([dict(zip(("level", "where", "what", "detail"), f)) for f in s.findings], indent=1))
    else:
        for level, where, what, detail in s.findings:
            print(f"{level:4}  {where}  {what}: {detail}")
        print(f"\n{len(high)} HIGH, {len(s.findings) - len(high)} WARN in {os.path.abspath(a.folder)}"
              f" ({len(terms)} personal terms checked{', plus your Claude account' if s.secret_terms else ''}"
              f"{', plus git history' if a.git else ''}).")
        print("Not safe to share yet." if high else "No personal data found.")
    return 1 if high else 0


if __name__ == "__main__":
    sys.exit(main())
