"""A stand-in for the `claude` CLI, used only by the tests. Makes no network calls and needs no account.

It reads the prompt from stdin, writes a session transcript under ~/.claude/projects like the real CLI, logs how it
was called (to $FAKE_CLAUDE_LOG), and answers in `--output-format json` or `stream-json`. Words in the message pick a
behaviour: SLOW (takes ~5 s and streams steps), HANG (never finishes), FAIL (returns an error).
"""
import json
import os
import re
import sys
import time
import uuid


def emit(fmt, event, final=False):
    if fmt == "stream-json" or final:
        sys.stdout.write(json.dumps(event) + "\n")
        sys.stdout.flush()


def main():
    argv = sys.argv[1:]
    if "--version" in argv:
        print("9.9.9 (Fake Claude Code)")
        return 0
    fmt = argv[argv.index("--output-format") + 1] if "--output-format" in argv else "text"
    sid = None
    for flag in ("--session-id", "--resume"):
        if flag in argv:
            sid = argv[argv.index(flag) + 1]
    sid = sid or str(uuid.uuid4())
    prompt = sys.stdin.read()
    log = os.environ.get("FAKE_CLAUDE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"pid": os.getpid(), "argv": argv, "cwd": os.getcwd(), "prompt": prompt,
                                "has_api_key": "ANTHROPIC_API_KEY" in os.environ}) + "\n")

    slug = re.sub(r"[^A-Za-z0-9]", "-", os.getcwd())
    tdir = os.path.join(os.path.expanduser("~"), ".claude", "projects", slug)
    os.makedirs(tdir, exist_ok=True)

    files = re.findall(r"\./inbox/[^\s,\]]+", prompt)
    seen = []
    for rel in files:
        with open(rel, "rb") as f:
            seen.append(f"{os.path.basename(rel)}={len(f.read())}")
    last = [ln for ln in prompt.strip().splitlines() if ln.strip()][-1]
    reply = f"ECHO: {last}" + (f" | read {', '.join(seen)}" if seen else "")

    emit(fmt, {"type": "system", "subtype": "init", "session_id": sid, "tools": ["Read"]})
    emit(fmt, {"type": "assistant", "session_id": sid, "message": {"content": [
        {"type": "tool_use", "name": "Read", "input": {"file_path": os.path.join(os.getcwd(), "notes", "Brief.md")}}]}})
    if "HANG" in prompt:
        time.sleep(300)
    if "SLOW" in prompt:
        time.sleep(2.5)
        emit(fmt, {"type": "assistant", "session_id": sid, "message": {"content": [
            {"type": "text", "text": "Halfway there. token=abcdef1234567890"},
            {"type": "tool_use", "name": "WebSearch", "input": {"query": "best practice"}}]}})
        time.sleep(2.5)
    with open(os.path.join(tdir, sid + ".jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "user", "cwd": os.getcwd(), "message": {"content": prompt}}) + "\n")
        f.write(json.dumps({"type": "assistant", "cwd": os.getcwd(), "message": {"content": [
            {"type": "text", "text": reply}]}}) + "\n")
    if "FAIL" in prompt:
        emit(fmt, {"type": "result", "subtype": "error", "is_error": True, "result": "boom", "session_id": sid},
             final=True)
        return 1
    emit(fmt, {"type": "result", "subtype": "success", "is_error": False, "result": reply, "session_id": sid,
               "total_cost_usd": 0.01, "duration_ms": 12, "num_turns": 1}, final=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
