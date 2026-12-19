"""Runs the updater against throwaway git repositories."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "deploy/auto_update.py"


def run(cwd, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def box(tmp_path, monkeypatch):
    run(tmp_path, "init", "-q", "--bare", "-b", "main", "hub.git")
    dev, live = tmp_path / "dev", tmp_path / "live"
    run(tmp_path, "clone", "-q", "hub.git", "dev")
    run(dev, "checkout", "-q", "-B", "main")

    def push(ok=True, msg="change"):
        (dev / "tests").mkdir(exist_ok=True)
        (dev / "tests/test_x.py").write_text(f"def test_x():\n    assert {ok}  # {msg}\n")
        (dev / "requirements.txt").write_text("")
        (dev / ".gitignore").write_text("data/\n__pycache__/\n.pytest_cache/\n")
        run(dev, "add", "-A")
        run(dev, "commit", "-qm", msg)
        run(dev, "push", "-q", "origin", "main")
        return run(dev, "rev-parse", "HEAD")
    first = push(msg="first")
    run(tmp_path, "clone", "-q", "hub.git", "live")
    (live / "data").mkdir()
    spec = importlib.util.spec_from_file_location("auto_update", SRC)
    u = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(u)
    u.said, u.restarts, u.healthy = [], [], [True] * 9
    monkeypatch.setattr(u, "ROOT", live)
    monkeypatch.setattr(u, "notify", u.said.append)
    monkeypatch.setattr(u, "restart", lambda: (u.restarts.append(run(live, "rev-parse", "HEAD")), u.healthy.pop(0))[1])
    u.push, u.live, u.first = push, live, first
    assert u.main() == "updated" and u.main() == "nothing new"      # also covers a push made from this machine
    u.said.clear(), u.restarts.clear()
    return u


def test_good_commit_goes_live_once(box):
    new = box.push(msg="nicer cards")
    assert box.main() == "updated" and box.restarts == [new] and "nicer cards" in box.said[0]
    assert box.main() == "nothing new" and len(box.said) == 1


def test_failing_tests_never_touch_the_bot(box):
    box.push(ok=False)
    assert box.main() == "failed" and box.restarts == [] and run(box.live, "rev-parse", "HEAD") == box.first
    assert box.main() == "nothing new" and len(box.said) == 1        # not retried, not repeated
    fixed = box.push()
    assert box.main() == "updated" and box.restarts == [fixed]


def test_unhealthy_bot_is_rolled_back(box):
    bad = box.push()
    box.healthy[:] = [False, True]
    assert box.main() == "failed" and box.restarts == [bad, box.first] and "went back" in box.said[0]


def test_local_edits_are_never_overwritten(box):
    box.push()
    (box.live / "tests/test_x.py").write_text("mine")
    assert box.main() == "blocked" and box.main() == "blocked" and len(box.said) == 1 and box.restarts == []
    assert (box.live / "tests/test_x.py").read_text() == "mine"
    run(box.live, "checkout", "--", ".")
    assert box.main() == "updated"


def test_waits_while_the_bot_is_working(box, monkeypatch):
    box.push()
    monkeypatch.setattr(box, "busy", lambda: True)
    assert box.main().startswith("busy") and box.restarts == [] and box.said == []
