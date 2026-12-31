#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The robot's runs and alarms, on a GitHub of paper: each run starts the next
one, and steps back beside one at work. One open issue while something is wrong,
given to the owner; closed by the first whole run that finds it over; nobody
else's issue is touched. And a record that somebody changed: the robot says so,
asks nobody and switches nothing.

  python3 tests/alarms.py
"""
import contextlib
import datetime
import http.client
import io
import json
import os
import pathlib
import sys
import tempfile
import urllib.error

from life import FLEET, life

import fleet
import github
import journal
import robot

ROBOT = "github-actions[bot]"


class Paper(github.Repository):
    """GitHub's interface to issues and runs, as far as the robot uses it."""
    issues, commits, started = [], [], []
    runs = {100: ("in_progress", "2027-01-04T10:00:00Z")}       # each run's state, and when its job began
    created = "2027-01-04T09:30:00Z"
    fails = []                                                  # what becomes of the next calls for a run: not taken, or taken without an answer

    def _api(self, path, body=None, method=None):
        if path.startswith("/issues?state=open"):
            return [dict(i) for i in self.issues if i["state"] == "open"]
        if path == "/issues":
            self.issues.append({"number": len(self.issues) + 1, "state": "open", "user": {"login": ROBOT}, **body})
            return self.issues[-1]
        if path.startswith("/issues/") and method == "PATCH":
            self.issues[int(path.rsplit("/", 1)[1]) - 1].update(body)
            return {}
        if path == "/actions/workflows/7/dispatches":
            fails = self.fails.pop(0) if self.fails else ""
            if fails == "not taken":
                raise urllib.error.HTTPError(path, 502, "Bad Gateway", {}, None)
            self.started.append(body)
            self.runs[200 + len(self.started)] = ("waiting", None)
            if fails:
                raise TimeoutError
            return None
        if path.startswith("/actions/workflows/7/runs?status="):
            return {"workflow_runs": [{"id": n} for n, (state, _) in self.runs.items() if f"status={state}&" in path]}
        if path.startswith("/actions/runs/") and path.endswith("/jobs"):
            state, began = self.runs[int(path.split("/")[3])]
            return {"jobs": [{"name": "wait", "status": "completed", "started_at": "2027-01-04T09:00:00Z"}, *([{"name": "run", "status": state, "started_at": began}] if began else [])]}
        if path == "/actions/runs/100":
            return {"workflow_id": 7, "created_at": self.created}
        raise AssertionError(f"the robot asked for {path}")

    def catch_up(self):
        """What a run finds on the branch is tests/commits.py's to try."""

    def publish(self, message, tries=4):
        self.commits.append(message)


def ask():
    """A question that changes nothing is asked three times, a call once."""
    asked, answers = [], []

    def urlopen(req, timeout):
        asked.append(req.get_method())
        if len(asked) < answers[0]:
            raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, None) if len(asked) == 1 else http.client.IncompleteRead(b"")
        return contextlib.closing(io.BytesIO(b'{"id": 1}'))

    os.environ.update(GITHUB_TOKEN="a-token", GITHUB_API_URL="https://github.invalid")
    there, github.urllib.request.urlopen = github.urllib.request.urlopen, urlopen
    try:
        for body, comes, want in ((None, 1, 1), (None, 3, 3), (None, 4, 0), ({}, 1, 1), ({}, 2, 0)):
            asked[:], answers[:] = [], [comes]
            try:
                got = github.Repository(".")._api("/issues", body) == {"id": 1}
            except (urllib.error.HTTPError, http.client.IncompleteRead):
                got = False
            assert got == bool(want) and len(asked) == (min(comes, 3) if body is None else 1), (body, comes, asked)
    finally:
        github.urllib.request.urlopen = there
    print("a question that GitHub does not answer is asked again, twice; what changes something there is asked for once")


def open_ones():
    return [i["title"] for i in Paper.issues if i["state"] == "open"]


def main():
    os.environ.update(GITHUB_REPOSITORY="an/example", GITHUB_REF_NAME="main", GITHUB_RUN_ID="100", GITHUB_SERVER_URL="https://github.invalid", OWNER="the-owner")
    pauses, github.time.sleep = [], lambda seconds: pauses.append(seconds)
    ask()
    pauses.clear()
    gh = Paper(".")
    gh.next_run()
    assert Paper.started == [{"ref": "main", "inputs": {"wait": "true"}}] and not gh.behind()
    gh.next_run()
    assert len(Paper.started) == 1, "a second run waits beside the first"
    looked = [5] * 12                           # for a run that was asked for, before another is
    for fails, tries, started, waited in ((["not taken"], 1, 0, []), (["not taken", "not taken"], 12, 1, [60, *looked] * 2), (["no answer"], 12, 1, [60]),
                                          (["not taken"] * 12, 12, 0, ([60, *looked] * 11))):
        Paper.runs, Paper.fails, Paper.started[:], pauses[:] = {100: Paper.runs[100]}, list(fails), [], []
        with contextlib.redirect_stdout(io.StringIO()) as said:
            gh._asked = False
            gh.next_run(tries)
        assert (len(Paper.started), pauses, Paper.fails) == (started, waited, []), (fails, Paper.started, pauses)
        assert "HTTPError 502" in said.getvalue() or fails == ["no answer"], said.getvalue()
    Paper.runs = {100: Paper.runs[100]}
    Paper.runs[101] = ("in_progress", None)
    assert not gh.behind(), "a run steps back before one whose half-hour has just ended"
    Paper.runs[101] = ("in_progress", "2027-01-04T10:00:01Z")
    assert not gh.behind(), "a run steps back before one that began after it"
    Paper.runs[101] = ("in_progress", "2027-01-04T09:59:59Z")
    assert gh.behind() == 1, "two runs are at work"
    Paper.runs[101] = ("in_progress", "2027-01-04T10:00:00Z")
    assert not gh.behind()
    Paper.runs[99] = ("in_progress", "2027-01-04T10:00:00Z")
    assert gh.behind() == 1, "of two that began in one second the earlier one goes on"
    Paper.runs[98] = ("in_progress", "2027-01-04T09:59:00Z")
    assert gh.behind() == 2
    del Paper.runs[98], Paper.runs[99], Paper.runs[101]
    with contextlib.redirect_stdout(io.StringIO()) as said:
        gone, Paper._api = Paper._api, lambda *a: (_ for _ in ()).throw(TimeoutError())
        assert gh.behind() == 1 and "not known: TimeoutError" in said.getvalue()
        Paper._api = gone
    os.environ["WAITED"], Paper.created = "true", datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    gh = Paper(".")
    with contextlib.redirect_stdout(io.StringIO()) as said:
        gh.next_run()
    assert not Paper.started and "not kept" in said.getvalue(), "runs follow each other without a pause"
    os.environ["WAITED"], Paper.created = "false", "2027-01-04T09:30:00Z"
    print("each run starts the next one, one at a time and also where GitHub does not take the first call, and steps back beside one that began before it")

    Paper.issues.append({"number": 1, "state": "open", "title": "A machine needs its owner", "body": "a stranger's", "user": {"login": "a-stranger"}})
    gh.alarm("A machine needs its owner", "")
    assert not Paper.issues[1:] and open_ones() == ["A machine needs its owner"]
    gh.alarm("A machine needs its owner", "Not ready: Azure Netherlands")
    gh.alarm("A machine needs its owner", "Not ready: Azure Netherlands")
    assert len(Paper.issues) == 2 and Paper.issues[1]["assignees"] == ["the-owner"] and "/actions/runs/100" in Paper.issues[1]["body"]
    gh.alarm("A machine needs its owner", "Not ready: Azure Netherlands, Google Iowa")
    assert len(Paper.issues) == 2 and Paper.issues[1]["body"].startswith("Not ready: Azure Netherlands, Google Iowa")
    gh.alarm("A machine needs its owner", "", whole=False)
    assert Paper.issues[1]["state"] == "open", "a run that broke off closed an issue"
    gh.alarm("A machine needs its owner", "")
    assert Paper.issues[1]["state"] == "closed" and Paper.issues[0]["state"] == "open" and Paper.issues[0]["body"] == "a stranger's"
    gh.alarm("A machine needs its owner", "Not ready: Google Iowa")
    assert len(Paper.issues) == 3 and Paper.issues[2]["state"] == "open"
    print("an alarm is one issue, given to the owner, and closed when it is over")

    Paper.issues.clear()
    github.Repository = Paper
    machines = {"server-1": {"cloud": "aws", "id": "a-machine"}}
    os.environ["MARATHON"] = json.dumps({"consoles": {"custodian-1": "a-place:1"}, "machines": machines, "gcp": {}, "azure": {}, "aws": {}, "asker": {"key": "", "crt": ""}})
    with tempfile.TemporaryDirectory() as d:
        root = pathlib.Path(d)
        os.environ["RUNNER_TEMP"] = d
        (root / "fleet.json").write_text(json.dumps(FLEET))
        book = journal.Journal(root / "record")
        for n, line in enumerate(life(1).record):
            book.put({**line, "name": "Another"} if line["kind"] == "cut" else line)
        before = {p.name: p.read_bytes() for p in (root / "record").iterdir()}
        robot.ROOT, robot.fleet.Asker, robot.clouds.of = root, lambda *a: None, lambda secret: {}
        with contextlib.redirect_stdout(io.StringIO()) as said:
            assert robot.main() == 0
        assert open_ones() == ["The check refuses the record"] and not Paper.commits and "REFUSED" in said.getvalue(), said.getvalue()
        assert before == {p.name: p.read_bytes() for p in (root / "record").iterdir()}
        Paper.runs, Paper.started[:] = {100: Paper.runs[100], 99: ("in_progress", "2027-01-04T09:59:00Z")}, []
        with contextlib.redirect_stdout(io.StringIO()) as said:
            assert robot.main() == 0
        assert "still at work" in said.getvalue() and len(Paper.issues) == 1 and len(Paper.started) == 1 and pauses[-12:] == looked
        for does, fails in ((lambda *a: 0, ["not taken", "not taken"]), (lambda *a: 1 / 0, ["not taken"])):
            whole, robot.run = robot.run, does
            Paper.runs, Paper.fails, Paper.started[:] = {100: Paper.runs[100]}, list(fails), []
            with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(ZeroDivisionError):
                robot.main()
            robot.run = whole
            assert len(Paper.started) == 1 and not Paper.fails, "a run ended and none waits"
    print("over a record that somebody changed the robot writes nothing, and says so; beside another run it starts the next and ends; when a run ends, however it does, one waits")
    return 0


if __name__ == "__main__":
    sys.exit(main())
