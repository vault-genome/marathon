# SPDX-License-Identifier: AGPL-3.0-or-later
"""How the robot writes to its repository, follows itself and calls its owner.

It writes one commit at a time through GitHub's own interface, which GitHub
signs as the robot's. A commit names the one it stands on, so nothing is ever
written over what stands there already.
"""
import base64
import datetime
import http.client
import json
import os
import pathlib
import subprocess
import time
import urllib.request

OURS = ("record/", "counter.json", "badge.json", "chips/")
HELD = datetime.timedelta(minutes=20)       # a run that was to wait and is younger than this has not waited
LISTED = 60                                 # for so many seconds a run that was asked for is looked for in GitHub's list


class Repository:
    def __init__(self, root):
        self.root = pathlib.Path(root)
        self.repo, self.branch = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_REF_NAME"]
        self.id, self._mine, self._asked = int(os.environ["GITHUB_RUN_ID"]), None, False

    def _git(self, *a):
        return subprocess.run(["git", "-C", str(self.root), *a], check=True, capture_output=True, text=True).stdout

    def _ask(self, url, body=None, method=None):
        """GitHub's answer. A question that changes nothing there is asked three
        times before it counts as unanswered."""
        req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), method=method,
                                     headers={"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "Accept": "application/vnd.github+json",
                                              "Content-Type": "application/json", "User-Agent": "vault-genome-marathon"})
        for left in reversed(range(3 if body is None else 1)):
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return json.loads(r.read() or b"null")
            except (OSError, http.client.HTTPException):
                if not left:
                    raise
            time.sleep(5)

    def _api(self, path, body=None, method=None):
        return self._ask(f"{os.environ['GITHUB_API_URL']}/repos/{self.repo}{path}", body, method)

    def run_url(self):
        return f"{os.environ['GITHUB_SERVER_URL']}/{self.repo}/actions/runs/{self.id}"

    def _runs(self, status):
        """This run, and the runs of its workflow in a state."""
        self._mine = self._mine or self._api(f"/actions/runs/{self.id}")
        return self._mine, self._api(f"/actions/workflows/{self._mine['workflow_id']}/runs?status={status}&per_page=20")["workflow_runs"]

    def next_run(self, tries=1, patience=0):
        """Starts the run after this one, unless one waits already. It waits for
        half an hour by its environment's timer; where that is not kept, no run
        starts another, or they would follow each other without a pause. A try
        that GitHub does not take is followed by another a minute later.

        GitHub lists a run only some seconds after it took the call for it. So a
        run that was asked for is looked for before another is; and a run beside
        others that began before it looks first for the one that they start
        (patience, in seconds). Otherwise a half-hour that has once had two runs
        is followed by none that has one."""
        for left in reversed(range(tries)):
            try:
                now = datetime.datetime.now(datetime.timezone.utc)
                if self._one_waits(max(patience, LISTED if self._asked else 0)):
                    return
                if os.environ.get("WAITED") == "true" and now - datetime.datetime.fromisoformat(self._mine["created_at"].replace("Z", "+00:00")) < HELD:
                    print("the half-hour is not kept: the schedule starts the next run")
                    return
                self._asked = True
                self._api(f"/actions/workflows/{self._mine['workflow_id']}/dispatches", {"ref": self.branch, "inputs": {"wait": "true"}})
                return
            except (OSError, http.client.HTTPException, KeyError, ValueError) as e:
                print("the next run could not be started:", type(e).__name__, getattr(e, "code", ""))
            if left:
                time.sleep(60)

    def _one_waits(self, patience):
        """True once GitHub lists a run that is still to begin; False when it has
        listed none for so many seconds."""
        for left in range(patience, -1, -5):
            for status in ("waiting", "pending", "queued", "requested"):
                if any(r["id"] != self.id for r in self._runs(status)[1]):
                    return True
            if left:
                time.sleep(5)
        return False

    def behind(self):
        """How many runs that began before this one are at work. Where GitHub does
        not say, this one takes it that one is."""
        def began(run):
            return next((j["started_at"] for j in self._api(f"/actions/runs/{run}/jobs")["jobs"] if j["name"] == "run" and j["status"] == "in_progress"), "")

        try:
            others = [(began(r["id"]), r["id"]) for r in self._runs("in_progress")[1] if r["id"] != self.id]
            mine = (began(self.id) or "9999", self.id) if others else None
            before = sum(bool(o[0]) and o < mine for o in others)
            if before:
                print("another run is still at work")
            return before
        except (OSError, http.client.HTTPException, KeyError, ValueError) as e:
            print("whether another run is at work is not known:", type(e).__name__, getattr(e, "code", ""))
            return 1

    def catch_up(self):
        """Stands on the branch as it is now: the run before this one may have
        written since this one's checkout."""
        self._git("fetch", "--quiet", "--depth=1", "origin", self.branch)
        self._git("reset", "--quiet", "--hard", "FETCH_HEAD")

    def publish(self, message, tries=4):
        """Commits what the robot wrote, and stands on that commit afterwards."""
        for left in reversed(range(tries)):
            self._git("add", "-A", "--", *(n for n in OURS if (self.root / n).exists()))
            names = [n for n in self._git("diff", "--cached", "--name-only", "-z", "--diff-filter=AM").split("\0") if n]
            if not names:
                return
            try:
                said = self._ask(os.environ["GITHUB_GRAPHQL_URL"], {
                    "query": "mutation($i: CreateCommitOnBranchInput!) { createCommitOnBranch(input: $i) { commit { oid } } }",
                    "variables": {"i": {
                        "branch": {"repositoryNameWithOwner": self.repo, "branchName": self.branch},
                        "message": {"headline": message},
                        "expectedHeadOid": self._git("rev-parse", "HEAD").strip(),
                        "fileChanges": {"additions": [{"path": n, "contents": base64.b64encode((self.root / n).read_bytes()).decode()} for n in names]}}}})
                why = "; ".join(e["message"] for e in said.get("errors") or [])
                if self._stand_on_the_branch():
                    return
            except (OSError, subprocess.CalledProcessError) as e:
                why = type(e).__name__
            if left:
                time.sleep(5)
        raise RuntimeError(f"GitHub took no commit: {why}")

    def _stand_on_the_branch(self):
        """Goes to where the branch is now. True when what the robot wrote stands
        there. The owner may have written in between, but never into the record."""
        self._git("fetch", "--quiet", "--depth=1", "origin", self.branch)
        there = not self._git("diff", "--cached", "--name-only", "FETCH_HEAD", "--", *OURS).strip()
        if not there and self._git("diff", "--name-only", "HEAD", "FETCH_HEAD", "--", *OURS).strip():
            raise RuntimeError("somebody else wrote into the record")
        self._git("reset", "--quiet", "--soft", "FETCH_HEAD")
        self._git("checkout", "--quiet", "FETCH_HEAD", "--", ".", *(f":!{n.rstrip('/')}" for n in OURS))
        return there

    def alarm(self, title, says, whole=True):
        """One open issue, given to the owner, while something is wrong; closed
        by the first whole run that finds it over."""
        try:
            mine = [i for i in self._api("/issues?state=open&per_page=50") if i["title"] == title and i["user"]["login"] == "github-actions[bot]"]
            body = f"{says}\n\n{self.run_url()}"
            if says and not mine:
                self._api("/issues", {"title": title, "body": body, "assignees": [os.environ["OWNER"]]})
            for i in mine:
                if says and not i["body"].startswith(says):
                    self._api(f"/issues/{i['number']}", {"body": body}, "PATCH")
                if whole and not says:
                    self._api(f"/issues/{i['number']}", {"state": "closed"}, "PATCH")
        except (OSError, KeyError, ValueError) as e:
            print(f"the issue could not be written: {type(e).__name__}")
