#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The robot's commits, on a branch of git's own in a directory of the test's: a
run that was called before the one ahead of it wrote, the owner's commit in
between, an answer that is lost, and a line in the record that is somebody
else's.

  python3 tests/commits.py
"""
import base64
import os
import pathlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import github  # noqa: E402

DAY = "record/2027-01-04.jsonl"


def git(at, *a):
    return subprocess.run(["git", "-C", str(at), *a], check=True, capture_output=True, text=True).stdout.strip()


def commit(at, files, message):
    for name, content in files.items():
        (at / name).parent.mkdir(exist_ok=True)
        (at / name).write_bytes(content)
    git(at, "add", "-A")
    git(at, "commit", "--quiet", "-m", message)


class Checkout(github.Repository):
    """A run's checkout of the branch. GitHub's side of a commit is made in the
    branch itself, and only on the commit it names as the last one."""
    lost = 0                                    # answers that do not come

    def __init__(self, branch, root):
        subprocess.run(["git", "clone", "--quiet", "--depth=1", branch.as_uri(), str(root)], check=True)
        super().__init__(root)
        self.there = branch

    def _ask(self, url, body=None, method=None):
        asked = body["variables"]["i"]
        if asked["expectedHeadOid"] != git(self.there, "rev-parse", asked["branch"]["branchName"]):
            return {"errors": [{"message": "the branch stands on another commit"}]}
        commit(self.there, {a["path"]: base64.b64decode(a["contents"]) for a in asked["fileChanges"]["additions"]}, asked["message"]["headline"])
        if self.lost:
            self.lost -= 1
            raise TimeoutError
        return {}

    def writes(self, line):
        """A run's own part: a line more in the record, published."""
        day = self.root / DAY
        day.write_text(day.read_text() + line + "\n")
        self.publish(line)
        assert not git(self.root, "status", "--porcelain"), "the run does not stand on what it published"


def main():
    who = {f"GIT_{w}_{n}": v for w in ("AUTHOR", "COMMITTER") for n, v in (("NAME", "a test"), ("EMAIL", "a-test@example.invalid"))}
    os.environ.update(who, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GITHUB_REPOSITORY="an/example", GITHUB_REF_NAME="main", GITHUB_RUN_ID="1", GITHUB_GRAPHQL_URL="")
    github.time.sleep = lambda seconds: None
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d).resolve()
        branch = d / "branch"
        subprocess.run(["git", "init", "--quiet", "-b", "main", str(branch)], check=True)
        commit(branch, {DAY: b"first\n", "README.md": b"a page\n"}, "the start")

        def record():
            return (branch / DAY).read_text().split()

        def commits():
            return int(git(branch, "rev-list", "--count", "HEAD"))

        # Each run calls the next one before it writes, so the next one's
        # checkout is of the commit before.
        ahead, after, late = (Checkout(branch, d / n) for n in ("ahead", "after", "late"))
        ahead.writes("second")
        after.catch_up()
        after.writes("third")
        assert record() == ["first", "second", "third"] and commits() == 3
        try:
            late.writes("fourth")
        except RuntimeError as e:
            assert "somebody else wrote" in str(e)
        else:
            raise AssertionError("a run wrote over what it had not read")
        late.catch_up()
        late.writes("fourth")
        assert record() == ["first", "second", "third", "fourth"] and commits() == 4
        print("a run reads what the one ahead of it wrote, and writes after it")

        commit(branch, {"README.md": b"a better page\n"}, "the owner's")
        late.writes("fifth")
        assert record()[-1] == "fifth" and (late.root / "README.md").read_text() == "a better page\n" == (branch / "README.md").read_text() and commits() == 6
        print("the owner's commit in between stays, and so does the robot's")

        late.lost = 1
        late.writes("sixth")
        assert record()[-2:] == ["fifth", "sixth"] and commits() == 7
        print("a commit whose answer is lost is made once")

        commit(branch, {DAY: (branch / DAY).read_bytes() + b"a stranger's\n"}, "a stranger's")
        try:
            late.writes("seventh")
        except RuntimeError as e:
            assert "somebody else wrote" in str(e)
        else:
            raise AssertionError("a run wrote over a line that it had not read")
        assert record()[-1] == "stranger's" and commits() == 8
        print("over a line that is not its own the robot writes nothing")
    return 0


if __name__ == "__main__":
    sys.exit(main())
