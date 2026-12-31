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
HALF_AN_HOUR = datetime.timedelta(minutes=30)
HELD = datetime.timedelta(minutes=20)       # a run that was to wait and is younger than this has not waited
LATE = datetime.timedelta(minutes=2)        # so long after its time a run may still begin before those behind it take its place
LISTED = 60                                 # after so many seconds GitHub's list has what happened
NOW = "robot, now"                          # the title of a run that does not wait (robot.yml)


class Repository:
    def __init__(self, root):
        self.root = pathlib.Path(root)
        self.repo, self.branch = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_REF_NAME"]
        self.id, self._me, self._asked = int(os.environ["GITHUB_RUN_ID"]), None, False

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

    def _mine(self):
        """This run's turn."""
        if self._me is None:
            self._me = self._api(f"/actions/runs/{self.id}")
        return self._turn(self._me)

    def _waits(self, run):
        """Whether a run was called to begin half an hour later."""
        return run["event"] == "workflow_dispatch" and run["display_title"] != NOW

    def _turn(self, run):
        """When the turn of a run comes, and its number. All know of one that waits long
        before it begins. Of one that does not they know once it is listed: its turn comes
        so much later."""
        asked = datetime.datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
        return asked + (HALF_AN_HOUR if self._waits(run) else datetime.timedelta(seconds=LISTED)), run["id"]

    def _others(self):
        """The robot's other runs, of the newest thirty: those before this one, and those
        after it.

        GitHub's list has a run, and what a run is at, some seconds late. The turns stay
        as they are, and all runs go by them: of those that are not over the oldest looks
        at the fleet, and the youngest starts the next one."""
        mine = self._mine()
        runs = self._api(f"/actions/workflows/{self._me['workflow_id']}/runs?per_page=30")["workflow_runs"]
        return [r for r in runs if self._turn(r) < mine], [r for r in runs if self._turn(r) > mine]

    def next_run(self, tries=1):
        """Starts the run after this one, unless there is a younger one: that one does.
        It waits for half an hour by its environment's timer; where that is not kept, no
        run starts another, or they would follow each other without a pause. A try that
        GitHub does not take is followed by another a minute later."""
        for left in reversed(range(tries)):
            try:
                if self._one_comes():
                    return
                if os.environ.get("WAITED") == "true" and self._now() < self._mine()[0] - HALF_AN_HOUR + HELD:
                    print("the half-hour is not kept: the schedule starts the next run")
                    return
                self._asked = True
                self._api(f"/actions/workflows/{self._me['workflow_id']}/dispatches", {"ref": self.branch, "inputs": {"wait": "true"}})
                if tries > 1:
                    self._one_comes()
                return
            except (OSError, http.client.HTTPException, KeyError, ValueError) as e:
                print("the next run could not be started:", type(e).__name__, getattr(e, "code", ""))
            if left:
                time.sleep(60)

    def _one_comes(self):
        """Whether there is a younger run that is not over. Where there may be one that
        GitHub does not list yet, for another run was there to ask for it, it is looked for
        until it would be, also where the other began a minute late. The one that this run
        asked for is looked for in any case: until it is listed, the others know of it by
        this run alone."""
        for left in range(2 * LISTED, -1, -5):
            before, after = self._others()
            come = [r for r in after if r["status"] != "completed"]
            if any(map(self._waits, come)) or come and not (self._asked and left):
                return True
            if not left or not (self._asked or after or any(r["status"] != "completed" for r in before)):
                return False
            time.sleep(5)

    def behind(self):
        """Whether another run is at work or begins just now, and looks at the fleet: an
        older one, or a younger one where this one comes late. Where GitHub does not say,
        this one takes it that there is one."""
        try:
            now, (before, after) = self._now(), self._others()
            if any(r["status"] == "in_progress" or r["status"] != "completed" and now < self._turn(r)[0] + LATE for r in before) or \
                    now > self._mine()[0] + LATE and any(r["status"] == "in_progress" for r in after):
                print("another run is at work")
                return True
            return False
        except (OSError, http.client.HTTPException, KeyError, ValueError) as e:
            print("whether another run is at work is not known:", type(e).__name__, getattr(e, "code", ""))
            return True

    def _now(self):
        return datetime.datetime.now(datetime.timezone.utc)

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
