"""Deploys new commits on origin/main to this machine. Run every minute by gradmate-update.timer.

fetch -> test the new commit in a separate folder -> wait until the bot is idle -> switch -> restart -> check -> roll back if it is not healthy.
A commit that failed is not tried again; push a fix and the new commit is picked up.
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = "gradmate-studio"


def sh(*cmd, cwd=None, check=True, timeout=900):
    r = subprocess.run([str(c) for c in cmd], cwd=cwd or ROOT, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(map(str, cmd[:3]))}: {(r.stderr or r.stdout).strip()[-600:]}")
    return r


def git(*a, **kw):
    return sh("git", *a, **kw).stdout.strip()


class State:
    """What is running now, and what was already reported."""

    def __init__(self, path):
        self.path = path
        self.d = json.loads(path.read_text()) if path.exists() else {}

    def set(self, **kw):
        self.d |= kw
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d))
        tmp.replace(self.path)


def notify(text):
    print(text, flush=True)
    env = (ROOT / ".env").read_text() if (ROOT / ".env").exists() else ""
    get = lambda k: (re.search(rf"^{k}=(.*)$", env, re.M) or ["", ""])[1].strip()
    if not (get("DISCORD_TOKEN") and get("DISCORD_CHANNEL_ID")):
        return
    import httpx
    try:
        httpx.post(f"https://discord.com/api/v10/channels/{get('DISCORD_CHANNEL_ID')}/messages", timeout=20,
                   headers={"Authorization": f"Bot {get('DISCORD_TOKEN')}"}, json={"content": text[:1900], "allowed_mentions": {"parse": []}}).raise_for_status()
    except httpx.HTTPError as e:
        print(f"could not tell Discord: {type(e).__name__}", flush=True)


def busy() -> bool:
    """True while a draft is being made or a post is being sent. Old entries do not block forever."""
    db = ROOT / "data/studio.db"
    if not db.exists():
        return False
    ago = lambda m: (datetime.now(timezone.utc) - timedelta(minutes=m)).isoformat(timespec="seconds")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    try:
        return bool(con.execute("SELECT 1 FROM items WHERE status='making' AND updated_at>? UNION SELECT 1 FROM publications WHERE status='sending' AND updated_at>?",
                                (ago(30), ago(10))).fetchone())
    finally:
        con.close()


def install(folder):
    sh(sys.executable, "-m", "pip", "install", "-q", "-r", folder / "requirements.txt")


def test(commit, needs_install):
    """Run the tests of `commit` in its own folder, so the running bot is not touched."""
    tmp = Path(tempfile.mkdtemp(prefix="gradmate-update-"))
    try:
        git("worktree", "add", "--detach", "--force", tmp / "src", commit)
        if needs_install:
            install(tmp / "src")
        # The fact-check test asks a live model, so it can vary; it must not decide a deployment.
        r = sh(sys.executable, "-W", "ignore", "-m", "pytest", "-q", "-x", "--deselect",
               "tests/test_studio.py::test_fact_checker_tells_paraphrase_from_error", cwd=tmp / "src", check=False)
        if r.returncode:
            raise RuntimeError("tests failed\n" + r.stdout.strip()[-700:])
    finally:
        sh("git", "worktree", "remove", "--force", tmp / "src", check=False)
        shutil.rmtree(tmp, ignore_errors=True)


def restart() -> bool:
    """Restart the bot and wait until it has signed in to Discord and stays up."""
    since = f"@{int(time.time())}"
    sh("systemctl", "--user", "restart", SERVICE)
    for _ in range(90):
        time.sleep(1)
        if "Signed in as" in sh("journalctl", "--user", "-u", SERVICE, "--since", since, "--no-pager", check=False).stdout:
            time.sleep(5)
            return sh("systemctl", "--user", "is-active", SERVICE, check=False).stdout.strip() == "active"
    return False


def main() -> str:
    state = State(ROOT / "data/deployed.json")
    git("fetch", "-q", "origin", "main")
    target, head = git("rev-parse", "origin/main"), git("rev-parse", "HEAD")
    live = state.d.get("live")
    if target == live or target == state.d.get("failed"):
        return "nothing new"

    def once(reason):                     # a lasting obstacle is reported once, then retried quietly
        if state.d.get("blocked") != [target, reason]:
            notify(f"⚠️ An update is waiting on GitHub but was not installed: {reason}")
            state.set(blocked=[target, reason])
        return "blocked"
    if git("rev-parse", "--abbrev-ref", "HEAD") != "main":
        return once("this machine is not on the main branch.")
    if git("status", "--porcelain", "--untracked-files=no"):
        return once("files were edited on this machine and not committed. Commit or undo them.")
    if sh("git", "merge-base", "--is-ancestor", head, target, check=False).returncode:
        return once("this machine has commits that are not on GitHub, or main was rewritten.")
    if busy():
        return "busy, trying again in a minute"

    back = live if live and sh("git", "cat-file", "-e", live, check=False).returncode == 0 else head
    log = git("log", "--format=• %s (%an)", "-8", f"{back}..{target}") or git("log", "-1", "--format=• %s (%an)", target)
    short = target[:7]
    needs = bool(git("diff", "--name-only", back, target, "--", "requirements.txt"))
    switched = False
    try:
        test(target, needs)
        if busy():                        # a job may have started during the tests
            return "busy, trying again in a minute"
        git("merge", "-q", "--ff-only", target)
        switched = True
        if not restart():
            raise RuntimeError("the bot did not sign in again after the restart")
    except Exception as e:
        state.set(failed=target)
        note = "The running version was not changed."
        if switched:
            git("reset", "-q", "--hard", back)      # safe: the folder was clean and the commit is on GitHub
        if needs:
            install(ROOT)
        if switched:
            note = f"I went back to {back[:7]}." if restart() else f"I went back to {back[:7]}, but the bot is still not running. Please check it."
        notify(f"❌ Update {short} was not installed: {str(e)[:900]}\n{note}")
        return "failed"
    state.set(live=target, failed=None, blocked=None)
    notify(f"🔄 Updated to {short}:\n{log}")
    return "updated"


if __name__ == "__main__":
    print(main())
