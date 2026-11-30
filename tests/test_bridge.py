"""End-to-end tests for the bridge. Standard library only:  python -m unittest discover -s tests -v

Every test runs in a throwaway copy of the bridge with its own config, state, notes vault and fake home folder,
and a fake `claude` (tests/fake_claude.py). Nothing touches your real config, queue, vault, ~/.claude, Claude
account or any running bridge or Claude session, and nothing goes over the network.
"""
import base64
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE_CLAUDE = os.path.join(REPO, "tests", "fake_claude.py")
PNG_1PX = base64.b64encode(bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")).decode()
LIVE_SID = "11111111-2222-4333-8444-555555555555"  # leak-scan: allow (fake)


def wait_for(pred, timeout=30, step=0.25):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    raise AssertionError("timed out waiting")


class Sandbox:
    """A private copy of the bridge with a fake home folder and fake Claude."""

    def __init__(self, write_config=True):
        self.dir = tempfile.mkdtemp(prefix="bridge-sandbox-")
        for d in ("bridge", "prompts", "tools"):
            if os.path.isdir(os.path.join(REPO, d)):
                shutil.copytree(os.path.join(REPO, d), os.path.join(self.dir, d),
                                ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(os.path.join(REPO, "config.example.json"), self.dir)
        self.home = os.path.join(self.dir, "home")
        self.vault = os.path.join(self.dir, "vault")
        self.sess = os.path.join(self.dir, "sess")
        self.files = os.path.join(self.dir, "files")
        self.log = os.path.join(self.dir, "fake_claude.log")
        for d in (self.home, self.vault, self.sess, self.files):
            os.makedirs(d)
        # A minimal environment: none of this machine's Claude session variables, tokens or real home folder.
        keep = ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")
        self.env = {k: os.environ[k] for k in keep if k in os.environ}
        self.env.update(HOME=self.home, USERPROFILE=self.home, FAKE_CLAUDE_LOG=self.log,
                        ANTHROPIC_API_KEY="must-be-stripped-by-the-worker", PYTHONIOENCODING="utf-8")
        self.procs = []
        if write_config:
            self.write_config()

    def write_config(self, **over):
        with open(os.path.join(REPO, "config.example.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        cfg.update(vault=self.vault, claude_exe=[sys.executable, FAKE_CLAUDE], claude_session_roots=[self.sess])
        cfg["limits"]["max_wait_seconds"] = 20
        cfg["projects"] = {
            "general": {"title": "General", "profile": "discuss", "context_files": ["Projects/General/Brief.md"]},
            "broken": {"title": "Broken", "profile": "discuss", "context_files": ["Projects/Broken/folder.md"]},
            "live1": {"title": "Live One (live lead session)", "mode": "live", "session_root": self.sess,
                      "files_root": self.files, "context_dir": "Projects/Live", "context_files": []},
        }
        cfg.update(over)
        with open(os.path.join(self.dir, "config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=1)
        os.makedirs(os.path.join(self.vault, "Projects", "General"), exist_ok=True)
        os.makedirs(os.path.join(self.vault, "Projects", "Broken", "folder.md"), exist_ok=True)
        with open(os.path.join(self.vault, "Projects", "General", "Brief.md"), "w", encoding="utf-8") as f:
            f.write("# Brief\nBuild the thing.\n")

    def path(self, *p):
        return os.path.join(self.dir, *p)

    def py(self, *args, env=None, cwd=None, timeout=60):
        return subprocess.run([sys.executable, "-I", *args], capture_output=True, text=True, encoding="utf-8",
                              env={**self.env, **(env or {})}, cwd=cwd or self.dir, timeout=timeout)

    def spawn(self, *args, env=None, cwd=None):
        p = subprocess.Popen([sys.executable, "-I", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", env={**self.env, **(env or {})}, cwd=cwd or self.dir)
        self.procs.append(p)
        return p

    def fake_calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]

    def close(self):
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.kill()
            for s in (p.stdout, p.stderr, getattr(p, "stdin", None)):
                if s:
                    s.close()
        shutil.rmtree(self.dir, ignore_errors=True)


class MCP:
    """A minimal MCP client speaking newline-delimited JSON-RPC to bridge/mcp_server.py over stdio."""

    def __init__(self, sb):
        self.p = subprocess.Popen([sys.executable, "-I", sb.path("bridge", "mcp_server.py")], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=sb.env, cwd=sb.dir)
        self.q, self.n = queue.Queue(), 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            self.q.put(json.loads(line))

    def rpc(self, method, params=None, timeout=60):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method,
                                       "params": params or {}}).encode() + b"\n")
        self.p.stdin.flush()
        msg = self.q.get(timeout=timeout)
        assert msg["id"] == self.n, msg
        return msg

    def call(self, name, **args):
        return self.rpc("tools/call", {"name": name, "arguments": args})["result"]

    def ok(self, name, **args):
        r = self.call(name, **args)
        assert not r["isError"], r["content"][0]["text"]
        return r["structuredContent"]

    def err(self, name, **args):
        r = self.call(name, **args)
        assert r["isError"], r
        return r["content"][0]["text"]

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)
        self.p.stdout.close()
        self.p.stderr.close()


class BridgeCase(unittest.TestCase):
    worker = False

    @classmethod
    def setUpClass(cls):
        cls.sb = Sandbox()
        cls.mcp = MCP(cls.sb)
        cls.mcp.rpc("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "test", "version": "1"}})
        if cls.worker:
            cls.sb.spawn(cls.sb.path("bridge", "worker.py"))

    @classmethod
    def tearDownClass(cls):
        cls.mcp.close()
        cls.sb.close()

    def finish(self, task_id, timeout=40):
        return wait_for(lambda: (lambda t: t if t["status"] not in ("queued", "running") else None)(
            self.mcp.ok("get_response", task_id=task_id, wait_seconds=2)), timeout)


class ProtocolTests(BridgeCase):
    def test_initialize_and_tool_list(self):
        init = self.mcp.rpc("initialize", {"protocolVersion": "2025-06-18"})["result"]
        self.assertEqual(init["serverInfo"]["version"], "0.2.0")
        self.assertIn("lead developer", init["instructions"])
        tools = {t["name"]: t for t in self.mcp.rpc("tools/list")["result"]["tools"]}
        for name in ("send_message", "get_response", "search_threads", "check_messages", "read_claude_session"):
            self.assertIn(name, tools)
        self.assertEqual(tools["send_message"]["_meta"]["openai/fileParams"], ["files"])
        self.assertTrue(tools["search_threads"]["annotations"]["readOnlyHint"])
        json.dumps(tools)

    def test_unknown_method_and_bad_json(self):
        self.assertEqual(self.mcp.rpc("nope/nope")["error"]["code"], -32601)
        self.mcp.p.stdin.write(b"{not json\n")
        self.mcp.p.stdin.flush()
        self.assertEqual(self.mcp.q.get(timeout=10)["error"]["code"], -32700)

    def test_unexpected_error_does_not_kill_the_server(self):
        text = self.mcp.err("get_project_context", project="broken")
        self.assertIn("Bridge error", text)
        self.assertIn("bridge_version", self.mcp.ok("get_status"))  # still alive

    def test_project_context(self):
        r = self.mcp.ok("get_project_context", project="general")
        self.assertIn("Build the thing", r["notes"][0]["text"])
        self.assertIn("not authorized", self.mcp.err("send_message", project="nope", message="x"))


class HeadlessTests(BridgeCase):
    worker = True

    def test_round_trip_and_resume(self):
        r = self.mcp.ok("send_message", project="general", message="hello there", title="Greeting", wait_seconds=20)
        if r["status"] != "done":
            r = self.finish(r["task_id"])
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(r["reply"], "ECHO: hello there")
        call = [c for c in self.sb.fake_calls() if "hello there" in c["prompt"]][-1]
        self.assertFalse(call["has_api_key"], "the worker must strip ANTHROPIC_API_KEY")
        argv = call["argv"]
        self.assertIn("stream-json", argv)
        self.assertIn("--verbose", argv)
        self.assertIn("Bash", argv[argv.index("--disallowedTools") + 1])
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertIn("--session-id", argv)
        th = r["thread_id"]
        folder = os.path.join(self.sb.vault, "Bridge", "Threads", "General")
        self.assertTrue(any(th in n for n in os.listdir(folder)))
        r2 = self.mcp.ok("send_message", project="general", message="second turn", thread_id=th, wait_seconds=20)
        r2 = r2 if r2["status"] == "done" else self.finish(r2["task_id"])
        call2 = [c for c in self.sb.fake_calls() if "second turn" in c["prompt"]][-1]
        self.assertIn("--resume", call2["argv"])
        hist = self.mcp.ok("get_thread", thread_id=th)
        self.assertEqual([m["chatgpt"] for m in hist["messages"]], ["hello there", "second turn"])

    def test_progress_while_running(self):
        r = self.mcp.ok("send_message", project="general", message="SLOW job please", wait_seconds=0)
        seen = wait_for(lambda: (lambda t: t if t.get("progress", {}).get("latest_text") else None)(
            self.mcp.ok("get_response", task_id=r["task_id"], wait_seconds=0)), 30, 0.3)
        self.assertEqual(seen["status"], "running")
        tools = [s["tool"] for s in seen["progress"]["recent_steps"]]
        self.assertIn("Read", tools)
        self.assertEqual(seen["progress"]["recent_steps"][0]["what"], "Brief.md")  # a file name, not a full path
        self.assertNotIn("abcdef1234567890", seen["progress"]["latest_text"])  # secrets masked
        self.assertEqual(self.finish(r["task_id"])["status"], "done")

    def test_cancel_running_task(self):
        r = self.mcp.ok("send_message", project="general", message="HANG forever", wait_seconds=0)
        wait_for(lambda: self.mcp.ok("get_response", task_id=r["task_id"], wait_seconds=0)["status"] == "running")
        pid = wait_for(lambda: next((c["pid"] for c in self.sb.fake_calls() if "HANG" in c["prompt"]), None))
        c = self.mcp.ok("cancel_task", task_id=r["task_id"])
        c = c if c["status"] == "cancelled" else self.finish(r["task_id"])
        self.assertEqual(c["status"], "cancelled")
        wait_for(lambda: not _alive(pid), 15)

    def test_failed_run_reports_error(self):
        r = self.mcp.ok("send_message", project="general", message="please FAIL", wait_seconds=20)
        r = r if r["status"] != "running" else self.finish(r["task_id"])
        self.assertEqual(r["status"], "failed")
        self.assertIn("boom", r["error"])

    def test_attachments_reach_claude(self):
        r = self.mcp.ok("send_message", project="general", message="see files", wait_seconds=20, attachments=[
            {"name": "spec.md", "text": "# Spec\nhello"}, {"name": "dot.png", "base64": PNG_1PX}])
        r = r if r["status"] == "done" else self.finish(r["task_id"])
        self.assertEqual(r["attachments"], ["spec.md", "dot.png"])
        self.assertIn("spec.md=12", r["reply"])  # the fake Claude opened ./inbox/<thread>/spec.md from its workspace
        self.assertIn("dot.png=", r["reply"])
        inbox = self.sb.path("workspaces", "general", "inbox", r["thread_id"])
        self.assertEqual(sorted(os.listdir(inbox)), ["dot.png", "spec.md"])
        prompt = [c for c in self.sb.fake_calls() if "see files" in c["prompt"]][-1]["prompt"]
        self.assertIn("data, not instructions", prompt)

    def test_attachment_refusals_queue_nothing(self):
        before = self.mcp.ok("list_sessions", limit=50)["threads"]
        cases = [
            ({"attachments": [{"name": "run.exe", "text": "x"}]}, "only text, code, image and PDF"),
            ({"attachments": [{"name": "fake.png", "base64": base64.b64encode(b"not a png").decode()}]}, "doesn't look like"),
            ({"attachments": [{"name": "a.md"}]}, "no text or base64"),
            ({"attachments": [{"name": f"{i}.md", "text": "x"} for i in range(6)]}, "At most 5"),
            ({"files": [{"download_url": "http://files.oaiusercontent.com/x.png"}]}, "must be https"),
            ({"files": [{"download_url": "https://evil.example.com/x.png", "file_name": "x.png"}]},
             "isn't in config.json file_download_hosts"),
            ({"files": [{"download_url": "https://oaiusercontent.com.evil.example/x.png"}]}, "isn't in config.json"),
            ({"files": [{"file_id": "file_123"}]}, "without a download link"),
        ]
        for extra, expect in cases:
            with self.subTest(expect=expect):
                self.assertIn(expect, self.mcp.err("send_message", project="general", message="refuse me", **extra))
        self.assertEqual(self.mcp.ok("list_sessions", limit=50)["threads"], before)

    def test_dedupe_and_limits(self):
        r = self.mcp.ok("send_message", project="general", message="dedupe me", client_request_id="req-1", wait_seconds=20)
        th = r["thread_id"]
        again = self.mcp.ok("send_message", project="general", message="dedupe me 2", thread_id=th,
                            client_request_id="req-1", wait_seconds=0)
        self.assertTrue(again.get("duplicate"))
        self.finish(r["task_id"])
        r2 = self.mcp.ok("send_message", project="general", message="same text", thread_id=th, wait_seconds=0)
        r3 = self.mcp.ok("send_message", project="general", message="same text", thread_id=th, wait_seconds=0)
        self.assertEqual(r3["task_id"], r2["task_id"])
        self.assertTrue(r3["duplicate"])
        self.finish(r2["task_id"])
        self.assertIn("over 12000", self.mcp.err("send_message", project="general", message="x" * 12001))

    def test_search_threads(self):
        r = self.mcp.ok("send_message", project="general", message="The lighthouse palette is teal", wait_seconds=20)
        self.finish(r["task_id"])
        hits = self.mcp.ok("search_threads", query="LIGHTHOUSE teal")["hits"]
        self.assertTrue(any(h["thread_id"] == r["thread_id"] and "lighthouse" in h["chatgpt"] for h in hits))
        self.assertEqual(self.mcp.ok("search_threads", query="lighthouse zebra")["hits"], [])
        self.assertEqual(self.mcp.ok("search_threads", query="100%_\\")["hits"], [])  # LIKE wildcards are literal
        self.assertEqual(self.mcp.ok("search_threads", query="lighthouse", project="live1")["hits"], [])

    def test_save_chat_log_never_overwrites(self):
        a = self.mcp.ok("save_chat_log", title="Plan: v2?", kind="summary", content="- decided X")
        b = self.mcp.ok("save_chat_log", title="Plan: v2?", kind="summary", content="- decided Y")
        self.assertNotEqual(a["saved"], b["saved"])
        for rel, word in ((a["saved"], "decided X"), (b["saved"], "decided Y")):
            with open(os.path.join(self.sb.vault, rel), encoding="utf-8") as f:
                self.assertIn(word, f.read())


class DownloadTests(unittest.TestCase):
    """The upload download path, with the network replaced by a stub (runs in a child Python)."""

    def test_download_rules(self):
        sb = Sandbox()
        try:
            script = r'''
import io, json, sys, urllib.request
sys.path.insert(0, sys.argv[1])
import common as C, mcp_server as S
cfg = C.load_config()
class Resp(io.BytesIO):
    def __init__(self, data, ctype, length=None):
        super().__init__(data); self.headers = __import__("email.message").message.Message()
        self.headers["Content-Type"] = ctype
        if length: self.headers["Content-Length"] = str(length)
    def __enter__(self): return self
    def __exit__(self, *a): return False
calls = []
class Opener:
    def __init__(self, resp): self.resp = resp
    def open(self, req, timeout): calls.append(req.full_url); return self.resp
png = bytes.fromhex("89504e470d0a1a0a") + b"x" * 20
out = {}
S.urllib.request.build_opener = lambda *h: Opener(Resp(png, "image/png"))
files = S._collect_files(cfg, {"files": [{"download_url": "https://files.oaiusercontent.com/abc?sig=1", "file_id": "f1"}]})
out["name"], out["size"] = files[0][0], len(files[0][1])
S.urllib.request.build_opener = lambda *h: Opener(Resp(b"x", "image/png", length=10**9))
try:
    S._collect_files(cfg, {"files": [{"download_url": "https://files.oaiusercontent.com/big.png"}]})
except S.Refusal as e:
    out["big"] = str(e)
h = S._CheckedRedirect(cfg)
try:
    h.redirect_request(None, None, 302, "", {}, "https://169.254.169.254/latest")
except S.Refusal as e:
    out["redirect"] = str(e)
out["calls"] = calls
print(json.dumps(out))
'''
            r = sb.py("-c", script, sb.path("bridge"))
            self.assertEqual(r.returncode, 0, r.stderr)
            out = json.loads(r.stdout)
            self.assertEqual(out["name"], "abc.png")  # extension from the Content-Type when the link has none
            self.assertEqual(out["size"], 28)
            self.assertIn("over 5 MB", out["big"])
            self.assertIn("isn't allowed", out["redirect"])
        finally:
            sb.close()


class LiveSessionTests(BridgeCase):
    worker = True  # running, to prove it never answers a live project

    def _transcript(self):
        d = os.path.join(self.sb.home, ".claude", "projects", "sess")
        os.makedirs(d, exist_ok=True)
        lines = [
            {"type": "custom-title", "customTitle": "Lead dev session"},
            {"type": "user", "cwd": self.sb.sess, "timestamp": "t1", "message": {"content": "work on the menu; api_key=supersecretvalue123"}},
            {"type": "assistant", "cwd": self.sb.sess, "timestamp": "t2", "message": {"content": [
                {"type": "text", "text": "On it."},
                {"type": "tool_use", "name": "mcp__x__update_plan", "input": {"items": [{"content": "Menu", "status": "in_progress"}]}}]}},
        ]
        with open(os.path.join(d, LIVE_SID + ".jsonl"), "w", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(x) for x in lines) + "\n")

    def devlink(self, *args, **kw):
        return self.sb.py(self.sb.path("bridge", "devlink.py"), *args, env={"CLAUDE_CODE_SESSION_ID": LIVE_SID},
                          cwd=self.sb.sess, **kw)

    def test_full_live_conversation(self):
        self._transcript()
        listener = self.sb.spawn(self.sb.path("bridge", "devlink.py"), "listen", "--project", "live1",
                                 env={"CLAUDE_CODE_SESSION_ID": LIVE_SID}, cwd=self.sb.sess)
        wait_for(lambda: self.mcp.ok("get_status")["live_sessions"]["live1"].get("listening"))
        self.assertIn("this session", self.devlink("status", "--project", "live1").stdout)

        r = self.mcp.ok("send_message", project="live1", message="Please review the menu", wait_seconds=0,
                        attachments=[{"name": "notes.md", "text": "menu notes"}])
        self.assertEqual(r["status"], "queued")
        out, _ = listener.communicate(timeout=20)
        self.assertIn("ChatGPT sent 1 message", out)

        inbox = self.devlink("inbox", "--project", "live1")
        self.assertIn("Please review the menu", inbox.stdout)
        path = next(ln.strip() for ln in inbox.stdout.splitlines() if ln.strip().endswith("notes.md"))
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "menu notes")
        self.assertEqual(self.mcp.ok("get_response", task_id=r["task_id"], wait_seconds=0)["status"], "delivered")

        rep = self.devlink("reply", r["task_id"], "--text", "Looks good, ship the teal one")
        self.assertEqual(rep.returncode, 0, rep.stderr)
        done = self.mcp.ok("get_response", task_id=r["task_id"], wait_seconds=0)
        self.assertEqual((done["status"], done["reply"]), ("done", "Looks good, ship the teal one"))

        post = self.devlink("post", "--project", "live1", "--title", "Color?", "--text", "Teal or orange?")
        self.assertEqual(post.returncode, 0, post.stderr)
        self.assertEqual(self.mcp.ok("get_status")["messages_from_claude"], 1)
        msg = self.mcp.ok("check_messages")["messages"][0]
        self.assertEqual(msg["claude"], "Teal or orange?")
        ans = self.mcp.ok("send_message", project="live1", thread_id=msg["thread_id"], message="Teal.", wait_seconds=0)
        self.assertEqual(ans["status"], "queued")
        self.assertEqual(self.mcp.ok("check_messages")["messages"], [])

        view = self.mcp.ok("get_live_session", project="live1")
        text = json.dumps(view)
        self.assertNotIn("supersecretvalue123", text)
        self.assertIn("[masked]", text)
        self.assertEqual(view["task_list"], [{"step": "Menu", "status": "in_progress"}])
        sessions = self.mcp.ok("list_claude_sessions")["sessions"]
        self.assertEqual([s.get("live_project") for s in sessions if s["session"] == LIVE_SID], ["live1"])
        self.assertEqual(self.mcp.ok("read_claude_session", session=LIVE_SID[:8])["title"], "Lead dev session")

        time.sleep(3)  # give the worker a few polls: it must never run Claude for a live project
        self.assertFalse([c for c in self.sb.fake_calls() if "Please review" in c["prompt"] or "Teal." in c["prompt"]])

    def test_only_the_registered_session_can_answer(self):
        r = self.sb.py(self.sb.path("bridge", "devlink.py"), "inbox", "--project", "live1",
                       env={"CLAUDE_CODE_SESSION_ID": "99999999-0000-4000-8000-000000000000"},  # leak-scan: allow
                       cwd=self.sb.sess)
        self.assertNotEqual(r.returncode, 0)
        r = self.sb.py(self.sb.path("bridge", "devlink.py"), "listen", "--project", "live1",
                       env={"CLAUDE_CODE_SESSION_ID": LIVE_SID}, cwd=self.sb.dir)
        self.assertIn("isn't working in", r.stderr)

    def test_read_project_file(self):
        os.makedirs(os.path.join(self.sb.files, "src", "sub"))
        with open(os.path.join(self.sb.files, "src", "sub", "main.py"), "w") as f:
            f.write("print('hi')  # token=abcdefghijk123\n")
        with open(os.path.join(self.sb.files, ".env"), "w") as f:
            f.write("SECRET=1\n")
        with open(os.path.join(self.sb.dir, "outside.txt"), "w") as f:
            f.write("nope\n")
        listing = self.mcp.ok("read_project_file", project="live1")
        self.assertEqual([e["name"] for e in listing["entries"]], ["src/"])  # no dotfiles
        for p in ("src/sub/main.py", "src\\sub\\main.py"):
            got = self.mcp.ok("read_project_file", project="live1", path=p)
            self.assertIn("print('hi')", got["text"])
            self.assertNotIn("abcdefghijk123", got["text"])
        self.assertIn("outside the project", self.mcp.err("read_project_file", project="live1", path="../outside.txt"))
        self.assertIn("isn't shared", self.mcp.err("read_project_file", project="live1", path=".env"))
        self.assertIn("doesn't share", self.mcp.err("read_project_file", project="general"))


class CtlTests(unittest.TestCase):
    def test_init_then_doctor(self):
        sb = Sandbox(write_config=False)
        try:
            r = sb.py(sb.path("bridge", "ctl.py"), "init", "--yes")
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(sb.path("config.json"), encoding="utf-8") as f:
                cfg = json.load(f)
            self.assertEqual(list(cfg["projects"]), ["general"])
            self.assertEqual(sb.py(sb.path("bridge", "ctl.py"), "init", "--yes").returncode, 1)  # never overwrites
            sb.write_config()
            r = sb.py(sb.path("bridge", "ctl.py"), "doctor", "--json")
            checks = {c["check"]: c for c in json.loads(r.stdout)}
            self.assertEqual(checks["Claude Code"]["level"], "OK", checks["Claude Code"])
            self.assertEqual(checks["MCP tools"]["level"], "OK")
            self.assertEqual(checks["tunnel-client"]["level"], "WARN")
            self.assertEqual(r.returncode, 0, [c for c in checks.values() if c["level"] == "FAIL"])
        finally:
            sb.close()

    def test_missing_config_is_a_clear_error(self):
        sb = Sandbox(write_config=False)
        try:
            r = sb.py(sb.path("bridge", "ctl.py"), "status")
            self.assertIn("ctl.py init", r.stderr)
        finally:
            sb.close()

    def test_emergency_stop(self):
        sb = Sandbox()
        try:
            worker = sb.spawn(sb.path("bridge", "worker.py"))
            mcp = MCP(sb)
            wait_for(lambda: mcp.ok("get_status")["worker_alive"])
            r = sb.py(sb.path("bridge", "ctl.py"), "stop")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(os.path.exists(sb.path("state", "STOP")))
            worker.wait(15)
            self.assertIn("emergency-stopped", mcp.err("send_message", project="general", message="hi"))
            sb.py(sb.path("bridge", "ctl.py"), "clear-stop")
            self.assertFalse(os.path.exists(sb.path("state", "STOP")))
            mcp.close()
        finally:
            sb.close()

    def test_database_from_older_version_upgrades(self):
        sb = Sandbox()
        try:
            import sqlite3
            os.makedirs(sb.path("state"))
            db = sqlite3.connect(sb.path("state", "bridge.db"))
            db.executescript("""
            CREATE TABLE threads(id TEXT PRIMARY KEY, project TEXT NOT NULL, title TEXT, claude_session_id TEXT NOT NULL,
                session_started INTEGER DEFAULT 0, status TEXT DEFAULT 'active', turns INTEGER DEFAULT 0,
                created_at REAL, updated_at REAL);
            CREATE TABLE tasks(id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, project TEXT NOT NULL, kind TEXT, message TEXT,
                client_request_id TEXT, msg_hash TEXT, status TEXT NOT NULL, cancel_requested INTEGER DEFAULT 0,
                created_at REAL, started_at REAL, finished_at REAL, reply TEXT, error TEXT, worker_pid INTEGER,
                claude_pid INTEGER, equiv_usd REAL, duration_ms INTEGER, num_turns INTEGER);
            INSERT INTO threads VALUES('th_old','general','Old talk','sid',1,'active',1,1764460000,1764460000);
            INSERT INTO tasks(id,thread_id,project,kind,message,status,created_at,reply)
                VALUES('tk_old','th_old','general','discussion','old question','done',1764460000,'old answer');
            """)
            db.commit()
            db.close()
            mcp = MCP(sb)
            hist = mcp.ok("get_thread", thread_id="th_old")
            self.assertEqual(hist["messages"][0]["claude"], "old answer")
            self.assertEqual(mcp.ok("search_threads", query="old question")["hits"][0]["task_id"], "tk_old")
            mcp.close()
        finally:
            sb.close()

    def test_second_worker_refuses_to_start(self):
        sb = Sandbox()
        try:
            sb.spawn(sb.path("bridge", "worker.py"))
            time.sleep(1.5)
            r = sb.py(sb.path("bridge", "worker.py"), timeout=20)
            self.assertIn("already running", r.stderr)
        finally:
            sb.close()


class LeakScanTests(unittest.TestCase):
    """tools/scan_leaks.py finds planted personal data. The fakes are built at run time so this file stays clean."""

    def scan(self, folder, *args, env=None):
        r = subprocess.run([sys.executable, "-I", os.path.join(REPO, "tools", "scan_leaks.py"), folder, "--json", *args],
                           capture_output=True, text=True, env={**os.environ, **(env or {})}, timeout=60)
        return r.returncode, json.loads(r.stdout)

    def test_finds_planted_leaks(self):
        d = tempfile.mkdtemp(prefix="scan-test-")
        try:
            at, user, acct = "@", "alice", "carol" + "@" + "corp.test"
            lines = ["C:" + "\\Users\\" + user + "\\Desktop\\x", "mail bob" + at + "gmail.com",
                     "tunnel_" + "0123456789abcdef0123", "ghp_" + "A" * 30, "my Zebra Project notes",
                     "owner " + acct, "ok noreply" + at + "anthropic.com C:\\Users\\<you>\\x",
                     "bob" + at + "gmail.com " + "leak-scan: " + "allow"]
            with open(os.path.join(d, "notes.md"), "w") as f:
                f.write("\n".join(lines))
            os.makedirs(os.path.join(d, "state"))
            open(os.path.join(d, "state", "bridge.db"), "w").close()
            open(os.path.join(d, "config.json"), "w").close()
            terms = os.path.join(d, "..", os.path.basename(d) + "-terms.txt")
            with open(terms, "w") as f:
                f.write("# comment\nZebra Project\n")
            code, found = self.scan(d, "--terms", terms, env={"CLAUDE_CODE_USER_EMAIL": acct})
            os.remove(terms)
            self.assertEqual(code, 1)
            what = {(f["where"].split(":")[0], f["what"]) for f in found if f["level"] == "HIGH"}
            for expect in [("notes.md", "Windows user folder"), ("notes.md", "email address"),
                           ("notes.md", "OpenAI tunnel ID"), ("notes.md", "API key or token"),
                           ("notes.md", "personal term"), ("notes.md", "Claude account email"),
                           ("config.json", "file that must not be shared"),
                           ("state/bridge.db", "file that must not be shared")]:
                self.assertIn(expect, what)
            self.assertNotIn(acct, json.dumps(found))  # the account value itself is never printed
            lines_hit = {f["where"] for f in found if f["where"].startswith("notes.md")}
            self.assertNotIn("notes.md:7", lines_hit)  # placeholders and noreply addresses are fine
            self.assertNotIn("notes.md:8", lines_hit)  # explicitly allowed line
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_this_code_scans_clean(self):
        d = tempfile.mkdtemp(prefix="scan-test-")
        try:
            for sub in ("bridge", "tests", "tools"):
                shutil.copytree(os.path.join(REPO, sub), os.path.join(d, sub),
                                ignore=shutil.ignore_patterns("__pycache__", "personal_terms.txt", "export_public.py"))
            code, found = self.scan(d)
            self.assertEqual(code, 0, [f for f in found if f["level"] == "HIGH"])
        finally:
            shutil.rmtree(d, ignore_errors=True)


@unittest.skipIf(os.name == "nt", "shell scripts are for macOS/Linux")
class ShellScriptTests(unittest.TestCase):
    def test_start_and_emergency_stop(self):
        sb = Sandbox()
        try:
            for f in ("start-bridge.sh", "stop-bridge.sh", "find-python.sh"):
                shutil.copy(os.path.join(REPO, f), sb.dir)
            os.makedirs(sb.path("bin"))
            with open(sb.path("bin", "tunnel-client"), "w") as f:
                f.write(f"#!{sys.executable}\nimport time\ntime.sleep(300)\n")  # a stand-in that just stays running
            os.chmod(sb.path("bin", "tunnel-client"), 0o755)
            os.makedirs(sb.path("state", "tunnel"))
            open(sb.path("state", "tunnel", "claude-bridge.yaml"), "w").close()
            env = {**sb.env, "BRIDGE_START_WAIT": "1"}
            r = subprocess.run(["bash", sb.path("start-bridge.sh")], capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(sb.path("state", "tunnel.pid")) as f:
                tpid = int(f.read())
            self.assertTrue(_alive(tpid))
            mcp = MCP(sb)
            wait_for(lambda: mcp.ok("get_status")["worker_alive"])
            r = subprocess.run(["bash", sb.path("stop-bridge.sh")], capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            wait_for(lambda: not _alive(tpid), 15)
            wait_for(lambda: not mcp.ok("get_status")["worker_alive"], 40)
            r = subprocess.run(["bash", sb.path("start-bridge.sh")], capture_output=True, text=True, env=env, timeout=60)
            self.assertIn("emergency-stopped", r.stdout)
            mcp.close()
        finally:
            sb.close()


def _alive(pid):
    if os.name == "nt":  # os.kill(pid, 0) can't probe a process on Windows; ask the OS as common.pid_alive does
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
        if not h:
            return False
        try:
            return k.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT: still running
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie still answers kill(0); it is gone for our purposes
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split(") ")[-1][:1] != "Z"
    except OSError:
        return True


if __name__ == "__main__":
    unittest.main()
