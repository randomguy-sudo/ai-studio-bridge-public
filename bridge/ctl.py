"""Owner-only bridge control, run on your own computer. Nothing here is reachable from ChatGPT.

  python bridge/ctl.py init          first-time setup: write config.json (asks a few questions; --yes for defaults)
  python bridge/ctl.py doctor        check the setup and say what to fix (never reads keys or makes API calls)
  python bridge/ctl.py status        what's running, queued, today's usage
  python bridge/ctl.py stop          EMERGENCY STOP: kill Claude runs, the worker and the tunnel; block restarts
  python bridge/ctl.py clear-stop    allow the bridge to start again
  python bridge/ctl.py log [N]       last N audit-log lines (default 20)
"""
import json
import os
import shutil
import stat
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as C  # noqa: E402

TUNNEL_PID = os.path.join(C.STATE, "tunnel.pid")
TUNNEL_PROFILE = os.path.join(C.STATE, "tunnel", "claude-bridge.yaml")
KEY_FILE = os.path.join(os.path.expanduser("~"), ".config", "tunnel-client", "runtime.key")
EXAMPLE = os.path.join(C.ROOT, "config.example.json")


def stop():
    os.makedirs(C.STATE, exist_ok=True)
    with open(C.STOP_FLAG, "w", encoding="utf-8") as f:
        f.write(f"Emergency stop at {C.iso()}. Delete with: python bridge/ctl.py clear-stop\n")
    db = C.connect()
    pids = [r["claude_pid"] for r in db.execute("SELECT claude_pid FROM tasks WHERE status='running'")]
    worker = C.kv_get(db, "worker_pid")
    for pid in pids + [worker]:
        if pid and C.pid_alive(pid):
            C.kill_tree(pid)
    if os.path.exists(TUNNEL_PID):
        with open(TUNNEL_PID, encoding="utf-8") as f:
            tpid = f.read().strip()
        if tpid.isdigit() and "tunnel-client" in C.pid_command(tpid):
            C.kill_tree(tpid)
        os.remove(TUNNEL_PID)
    for tpid in C.bridge_tunnel_pids():  # only this bridge's tunnel, never every tunnel-client on the computer
        C.kill_tree(tpid)
    C.audit("emergency_stop", killed_claude=pids, worker=worker)
    print(f"Stopped. Killed Claude runs {pids or 'none'}, worker {worker or 'none'}, tunnel-client.")
    print("The STOP flag blocks restarts until: python bridge/ctl.py clear-stop")


# ---- doctor ----

def _which(exe):
    if isinstance(exe, list):
        exe = exe[0] if exe else ""
    if exe and os.path.isfile(exe):
        return exe
    return shutil.which(exe or "")


def find_claude():
    """Where Claude Code is installed, or None."""
    names = ["claude.exe", "claude.cmd", "claude"] if C.IS_WIN else ["claude"]
    for n in names:
        hit = shutil.which(n)
        if hit:
            return hit
    for n in names:
        p = os.path.join(os.path.expanduser("~"), ".local", "bin", n)
        if os.path.isfile(p):
            return p
    return None


def doctor_checks(cfg=None):
    """[(level, check, detail)] with level OK / WARN / FAIL."""
    out = []
    add = lambda lvl, what, detail="": out.append((lvl, what, detail))  # noqa: E731
    add("OK" if sys.version_info >= (3, 9) else "FAIL", "Python", sys.version.split()[0] + " at " + sys.executable)
    if cfg is None:
        try:
            cfg = C.load_config()
        except C.ConfigError as e:
            add("FAIL", "config.json", str(e))
            return out
    add("OK", "config.json", C.CONFIG_PATH)

    vault = cfg["vault"]
    add("OK" if os.path.isdir(vault) else "WARN", "Notes vault",
        vault if os.path.isdir(vault) else f"{vault} doesn't exist yet; it is created on first use.")

    if not cfg["projects"]:
        add("FAIL", "Projects", "config.json has no projects. Add one (see config.example.json).")
    for key, p in cfg["projects"].items():
        name = f"Project {key}"
        if p.get("mode") == "live":
            root = p.get("session_root")
            if not root:
                add("FAIL", name, "live project without session_root (the folder its Claude Code session works in).")
            elif not os.path.isdir(root):
                add("WARN", name, f"session_root {root} doesn't exist.")
            else:
                add("OK", name, f"live; session_root {root}")
            if p.get("files_root") and not os.path.isdir(p["files_root"]):
                add("WARN", name, f"files_root {p['files_root']} doesn't exist.")
        else:
            prof = p.get("profile")
            if prof not in cfg["tool_profiles"]:
                add("FAIL", name, f"profile '{prof}' isn't in tool_profiles.")
            else:
                miss = [k for k in ("allow", "deny") if k not in cfg["tool_profiles"][prof]]
                add("FAIL" if miss else "OK", name,
                    f"profile '{prof}' is missing {miss}" if miss else f"headless; profile '{prof}'")
        if not p.get("title"):
            add("FAIL", name, "needs a title.")
        for rel in p.get("context_files", []):
            try:
                ok = os.path.isfile(C.safe_vault_path(cfg, rel))
            except ValueError:
                add("FAIL", name, f"context file {rel} is outside the vault.")
                continue
            if not ok:
                add("WARN", name, f"context file {rel} not found in the vault.")

    exe = _which(cfg["claude_exe"])
    if not exe:
        add("FAIL", "Claude Code", f"{cfg['claude_exe']!r} not found. Install Claude Code, or set claude_exe in config.json"
            + (f" (found one at {find_claude()})." if find_claude() else "."))
    else:
        try:
            r = subprocess.run(C.claude_command(cfg) + ["--version"], capture_output=True, text=True, timeout=30,
                               creationflags=C.NO_WINDOW)
            add("OK" if r.returncode == 0 else "FAIL", "Claude Code",
                (r.stdout or r.stderr).strip()[:80] + f" ({exe})")
        except (OSError, subprocess.TimeoutExpired) as e:
            add("FAIL", "Claude Code", f"{exe} didn't run: {e}")

    prompt = os.path.join(C.ROOT, cfg.get("system_prompt_file") or os.path.join("prompts", "bridge_system.md"))
    add("OK" if os.path.isfile(prompt) else "FAIL", "Bridge system prompt", prompt)

    tc = os.path.join(C.ROOT, "bin", "tunnel-client.exe" if C.IS_WIN else "tunnel-client")
    tc = tc if os.path.isfile(tc) else shutil.which("tunnel-client")
    add("OK" if tc else "WARN", "tunnel-client", tc or "not in bin/ or on PATH. Download it from "
        "github.com/openai/tunnel-client/releases (see README).")
    add("OK" if os.path.isfile(KEY_FILE) else "WARN", "Tunnel runtime key",
        "present (not read)" if os.path.isfile(KEY_FILE) else f"{KEY_FILE} missing (README: save the runtime key).")
    if os.path.isfile(KEY_FILE) and not C.IS_WIN and os.stat(KEY_FILE).st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        add("WARN", "Tunnel runtime key", f"other users can read it. Fix: chmod 600 {KEY_FILE}")
    add("OK" if os.path.isfile(TUNNEL_PROFILE) else "WARN", "Tunnel profile",
        TUNNEL_PROFILE if os.path.isfile(TUNNEL_PROFILE) else "not set up yet: run setup-tunnel (README).")

    for r in cfg["claude_session_roots"]:
        if not os.path.isdir(r):
            add("WARN", "Claude chat folder", f"{r} (claude_session_roots) doesn't exist.")
    bad_hosts = [h for h in cfg["file_download_hosts"] if "/" in h or ":" in h]
    if bad_hosts:
        add("FAIL", "file_download_hosts", f"use bare host names, not URLs: {bad_hosts}")

    try:
        import mcp_server as S
        names = [t["name"] for t in S.tool_defs(cfg)]
        json.dumps(S.tool_defs(cfg))
        add("OK" if len(names) == len(set(names)) else "FAIL", "MCP tools", f"{len(names)} tools")
    except Exception as e:  # noqa: BLE001 - report anything
        add("FAIL", "MCP tools", f"{type(e).__name__}: {e}")

    if C.stopped():
        add("WARN", "Emergency stop", "STOP flag is set; clear it with: python bridge/ctl.py clear-stop")
    if os.path.exists(C.DB_PATH):
        db = C.connect()
        hb = float(C.kv_get(db, "worker_heartbeat", 0) or 0)
        add("OK" if C.now() - hb < 30 else "WARN", "Worker",
            "running" if C.now() - hb < 30 else "not running (start the bridge to answer headless projects).")
    return out


def doctor(as_json=False):
    checks = doctor_checks()
    if as_json:
        print(json.dumps([{"level": lvl, "check": c, "detail": d} for lvl, c, d in checks], indent=1))
    else:
        for lvl, c, d in checks:
            print(f"{lvl:4}  {c}: {d}")
        fails = sum(lvl == "FAIL" for lvl, _, _ in checks)
        warns = sum(lvl == "WARN" for lvl, _, _ in checks)
        print(f"\n{fails} problem(s), {warns} warning(s)." + (" Fix the FAIL lines first." if fails else ""))
    return 1 if any(lvl == "FAIL" for lvl, _, _ in checks) else 0


# ---- init ----

def _ask(question, default, yes):
    if yes:
        return default
    ans = input(f"{question} [{default}]: ").strip()
    return ans or default


def init(yes=False):
    if os.path.exists(C.CONFIG_PATH):
        print(f"{C.CONFIG_PATH} already exists; edit it directly (init never overwrites it).")
        return 1
    with open(EXAMPLE, encoding="utf-8") as f:
        cfg = json.load(f)
    print("Setting up the ChatGPT <-> Claude Code bridge. Press Enter to accept a default.\n")
    vault = _ask("Folder for transcripts, saved chats and project notes (an Obsidian vault works)",
                 os.path.join(C.ROOT, "notes"), yes)
    cfg["vault"] = os.path.abspath(os.path.expanduser(vault))
    cfg["claude_exe"] = _ask("Claude Code executable", find_claude() or "claude", yes)
    cfg["python_exe"] = _ask("Python that runs the bridge", sys.executable, yes)
    key = _ask("Short key for your first project (letters, digits, dashes)", "general", yes)
    key = "".join(c for c in key.lower() if c.isalnum() or c == "-") or "general"
    title = _ask("Its title", key.replace("-", " ").title(), yes)
    first = next(iter(cfg["projects"].values()))
    cfg["projects"] = {key: {**first, "title": title}}
    os.makedirs(cfg["vault"], exist_ok=True)
    with open(C.CONFIG_PATH, "x", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"\nWrote {C.CONFIG_PATH}. Next: python bridge/ctl.py doctor, then follow the README from 'Tunnel'.")
    return 0


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    try:
        if cmd == "status":
            import mcp_server as S
            print(json.dumps(S.get_status(C.connect(), C.load_config(), {}), indent=1))
        elif cmd == "stop":
            stop()
        elif cmd == "clear-stop":
            if os.path.exists(C.STOP_FLAG):
                os.remove(C.STOP_FLAG)
            C.audit("clear_stop")
            print("STOP flag cleared. Start the bridge again (start-bridge).")
        elif cmd == "log":
            n = int(sys.argv[2]) if len(sys.argv) > 2 else 20
            if os.path.exists(C.AUDIT_PATH):
                with open(C.AUDIT_PATH, encoding="utf-8") as f:
                    print("".join(f.readlines()[-n:]), end="")
        elif cmd == "doctor":
            sys.exit(doctor("--json" in sys.argv))
        elif cmd == "init":
            sys.exit(init("--yes" in sys.argv))
        else:
            print(__doc__)
    except C.ConfigError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
