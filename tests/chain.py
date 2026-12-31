#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The robot's chain of runs, two days of it on a GitHub of paper: one run waits
at a time, whatever happens. GitHub lists a run only some seconds after it took
the call for it; a run is at work for as long as half an hour on a day's cut, and
the next one begins beside it; several begin in one second; GitHub does not take
a call, or takes it and says nothing.

  python3 tests/chain.py
"""
import contextlib
import datetime
import heapq
import io
import itertools
import json
import os
import re
import sys
import tempfile
import threading
import urllib.error

from life import FLEET  # noqa: F401  (puts tools/ on the path)

import github
import robot

HALF_AN_HOUR, LATE, DAY = 1800, 9, 86400        # LATE: so many seconds after a call GitHub lists the run
BEGAN = datetime.datetime(2026, 1, 4, tzinfo=datetime.timezone.utc)     # long ago: each of these runs has waited its half-hour


class Runs:
    """Two days of runs, on one clock that only their pauses and GitHub's answers
    move: of all runs that pause, the one whose pause is over first goes on."""

    def __init__(self, begin, work, fails=()):
        self.now, self.count, self.asleep, self.over = 0.0, itertools.count(), [], threading.Event()
        self.runs, self.looked, self.work, self.fails, self.here = {}, [], work, dict(fails), threading.local()
        for at in begin:
            self.start(at - HALF_AN_HOUR, at)

    def start(self, asked, begins):
        run = {"id": 100 + len(self.runs), "asked": asked, "begins": begins, "began": None, "ended": None}
        self.runs[run["id"]] = run
        heapq.heappush(self.asleep, (begins, next(self.count), mine := threading.Event()))
        threading.Thread(target=self.live, args=(run, mine), daemon=True).start()

    def live(self, run, mine):
        mine.wait()
        self.here.run, run["began"] = run, self.now
        os.environ["GITHUB_RUN_ID"] = str(run["id"])
        robot.main()
        run["ended"] = self.now
        self.hand_over()

    def sleep(self, seconds):
        heapq.heappush(self.asleep, (self.now + seconds, next(self.count), mine := threading.Event()))
        self.hand_over()
        mine.wait()

    def hand_over(self):
        if not self.asleep or self.asleep[0][0] > 2 * DAY:
            return self.over.set()
        self.now, _, other = heapq.heappop(self.asleep)
        other.set()

    def looks(self, *a):
        """A run at its work: a look at the custodians, and on a day's cut one more
        when the model is at work again."""
        self.looked.append(self.now)
        self.sleep(self.work(self.here.run))
        self.looked.append(self.now)
        return 0

    def api(self, repo, path, body=None, method=None):
        self.sleep(0.4)
        if path == f"/actions/runs/{repo.id}":
            return {"workflow_id": 7, "created_at": self.told(self.runs[repo.id]["asked"])}
        if body:
            fails = self.fails.pop(len(self.runs), "")
            if fails != "not taken":
                self.start(self.now, self.now + HALF_AN_HOUR + 5)
            if fails:
                raise urllib.error.HTTPError(path, 502, "Bad Gateway", {}, None)
            return None
        if of := re.fullmatch("/actions/runs/([0-9]+)/jobs", path):
            run = self.runs[int(of[1])]
            return {"jobs": [{"name": "run", "status": "in_progress", "started_at": self.told(run["began"])}] if self.at_work(run) else []}
        status = re.search("status=([a-z_]+)&", path)[1]
        is_so = {"waiting": self.waits, "in_progress": self.at_work}.get(status, lambda run: False)
        return {"workflow_runs": [{"id": n} for n, run in self.runs.items() if self.now >= run["asked"] + LATE and is_so(run)]}

    def waits(self, run):
        return run["began"] is None

    def at_work(self, run):
        return run["began"] is not None and run["ended"] is None

    def told(self, at):
        return (BEGAN + datetime.timedelta(seconds=int(at))).strftime("%Y-%m-%dT%H:%M:%SZ")

    def go(self):
        there = github.Repository._api, github.time.sleep, robot.run
        github.Repository._api, github.time.sleep, robot.run = lambda *a: self.api(*a), self.sleep, self.looks
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.hand_over()
                self.over.wait()
        finally:
            github.Repository._api, github.time.sleep, robot.run = there
        return self


def main():
    os.environ.update(GITHUB_REPOSITORY="an/example", GITHUB_REF_NAME="main", WAITED="true",
                      MARATHON=json.dumps({"consoles": {}, "machines": {}, "gcp": {}, "azure": {}, "aws": {}, "asker": {"key": "", "crt": ""}}))
    cuts = [DAY // 2, DAY + DAY // 3]

    def on_a_day_with_a_cut(run):               # the run that finds the drawn minute near waits for it
        return cuts.pop(0) - run["began"] + 70 if cuts and cuts[0] - run["began"] < 2400 else 14

    for what, begin, work, fails in (
            ("a day like any other", [0], lambda run: 14, {}),
            ("a run that has nothing to do but see that another is at work", [0, 1], lambda run: 14, {}),
            ("five that begin together", [0, 0, 1, 1, 2], lambda run: 14, {}),
            ("the day's cut", [0], on_a_day_with_a_cut, {}),
            ("calls that GitHub does not take", [0], lambda run: 14, {5: "not taken", 9: "no answer", 14: "not taken"})):
        with tempfile.TemporaryDirectory() as d:
            os.environ["RUNNER_TEMP"] = d
            day = Runs(begin, work, fails).go()
        begun = sorted(r["began"] for r in day.runs.values() if r["began"] is not None)
        for a in range(HALF_AN_HOUR + 120, 2 * DAY, HALF_AN_HOUR // 2):
            waiting = [n for n, r in day.runs.items() if r["asked"] <= a and (r["began"] is None or r["began"] > a)]
            assert len(waiting) <= 1, f"{what}: {len(waiting)} runs wait at {day.told(a)}, of {len(day.runs)}"
        gap = max(b - a for a, b in itertools.pairwise(day.looked + [2 * DAY]))
        assert gap < 2700, f"{what}: nobody looked for {gap:.0f} seconds"
        print(f"{what}: {len(begun)} runs in two days, one waiting at a time, never more than {gap / 60:.0f} minutes from one look to the next")
    return 0


if __name__ == "__main__":
    sys.exit(main())
