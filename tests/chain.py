#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The robot's chain of runs, two days of it on a GitHub of paper: one run waits at a
time and one looks at the fleet, whatever happens. GitHub lists a run only some
seconds after it took the call for it, and as long after a run began, or ended, it
still lists it as it was before. A run is at work for half an hour and more on a
day's cut, and the next one begins beside it. Several begin in one second, or late.
GitHub's schedule starts runs of its own. GitHub does not take a call, or takes it
and says nothing.

  python3 tests/chain.py
"""
import contextlib
import datetime
import heapq
import io
import itertools
import json
import os
import random
import re
import sys
import tempfile
import threading
import urllib.error

from life import FLEET  # noqa: F401  (puts tools/ on the path)

import github
import robot

MINUTE, HALF_AN_HOUR, DAY = 60, 1800, 86400
BEGAN = datetime.datetime(2027, 1, 4, tzinfo=datetime.timezone.utc)


class Runs:
    """Two days of runs, on one clock that only their pauses and GitHub's answers move: of
    all runs that pause, the one whose pause is over first goes on."""

    def __init__(self, called, work, fails=None, schedule=(), listed=lambda: 9, runner=lambda: 10):
        """called: when runs begin that somebody called a half-hour before. work: for how
        long a run is at work. fails: what becomes of the calls, by their number. schedule:
        when GitHub's schedule starts a run. listed: after how many seconds GitHub's list has
        what happened. runner: how many seconds after its time a run gets its machine."""
        self.now, self.count, self.asleep, self.over = 0.0, itertools.count(), [], threading.Event()
        self.runs, self.looks, self.here, self.calls = {}, [], threading.local(), 0
        self.work, self.fails, self.listed, self.runner = work, fails or {}, listed, runner
        for at in called:
            self.start(at - HALF_AN_HOUR, True)
        self.after = sorted(schedule)
        threading.Thread(target=self.schedule, args=(self.pause(0),), daemon=True).start()

    def start(self, asked, waits):
        n = 100 + len(self.runs)
        begins = asked + (HALF_AN_HOUR if waits else 0) + self.runner()
        run = self.runs[n] = {"id": n, "asked": asked, "waits": waits, "due": asked + (HALF_AN_HOUR if waits else 0), "began": None, "ended": None,
                              "said": [(asked + self.listed(), "waiting" if waits else "queued")]}
        threading.Thread(target=self.live, args=(run, self.pause(begins)), daemon=True).start()

    def pause(self, until):
        heapq.heappush(self.asleep, (until, next(self.count), mine := threading.Event()))
        return mine

    def schedule(self, mine):
        mine.wait()
        for at in self.after:
            self.sleep(at - self.now)
            self.start(self.now, False)
        self.hand_over()

    def live(self, run, mine):
        mine.wait()
        self.here.run, run["began"] = run, self.now
        run["said"].append((self.now + self.listed(), "in_progress"))
        os.environ.update(GITHUB_RUN_ID=str(run["id"]), WAITED="true" if run["waits"] else "")
        robot.main()
        run["ended"] = self.now
        run["said"].append((self.now + self.listed(), "completed"))
        self.hand_over()

    def sleep(self, seconds):
        mine = self.pause(self.now + seconds)
        self.hand_over()
        mine.wait()

    def hand_over(self):
        if not self.asleep or self.asleep[0][0] > 2 * DAY:
            return self.over.set()
        self.now, _, other = heapq.heappop(self.asleep)
        other.set()

    def run(self, *a):
        """A run at its work: it looks at the custodians at once, and on a day's cut once
        more when the model is at work again."""
        self.looks.append([self.now, None])
        mine = self.looks[-1]
        self.sleep(self.work(self.here.run))
        mine[1] = self.now
        return 0

    def api(self, repo, path, body=None, method=None):
        self.sleep(0.4)
        if body:
            fails, self.calls = self.fails.get(self.calls), self.calls + 1
            if fails != "not taken":
                self.start(self.now, True)
            if fails:
                raise urllib.error.HTTPError(path, 502, "Bad Gateway", {}, None)
            return None
        if path == f"/actions/runs/{repo.id}":
            return self.told(self.runs[repo.id])
        assert re.fullmatch("/actions/workflows/7/runs[?]per_page=30", path), path
        there = [r for r in self.runs.values() if self.now >= r["said"][0][0]]
        return {"workflow_runs": [self.told(r) for r in sorted(there, key=lambda r: (-r["asked"], -r["id"]))[:30]]}

    def told(self, run):
        """A run as GitHub tells of it."""
        return {"id": run["id"], "workflow_id": 7, "event": "workflow_dispatch" if run["waits"] else "schedule",
                "display_title": "robot, in half an hour" if run["waits"] else github.NOW,
                "created_at": self.at(run["asked"]).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "status": [what for at, what in run["said"] if at <= self.now or what in ("waiting", "queued")][-1]}

    def at(self, second):
        return BEGAN + datetime.timedelta(seconds=second)

    def go(self):
        there = github.Repository._api, github.Repository._now, github.time.sleep, robot.run
        github.Repository._api, github.Repository._now = lambda *a: self.api(*a), lambda repo: self.at(self.now)
        github.time.sleep, robot.run = self.sleep, self.run
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.hand_over()
                self.over.wait()
        finally:
            github.Repository._api, github.Repository._now, github.time.sleep, robot.run = there
        return self

    def waiting(self, at):
        return [r["id"] for r in self.runs.values() if r["waits"] and r["asked"] <= at < r["due"]]

    def gap(self):
        """The longest time from the end of one look to the beginning of the next."""
        return max(b[0] - (a[1] or a[0]) for a, b in itertools.pairwise([*self.looks, [2 * DAY, None]]))

    def together(self):
        return [b[0] for a, b in itertools.pairwise(self.looks) if a[1] is None or b[0] < a[1]]


def a_look(run):
    return 14


def with_cuts():
    """A run that finds the drawn minute near waits for it, and is at work until the model is back."""
    cuts = [DAY // 2 + 70, DAY + DAY // 3 + 1790]
    return lambda run: cuts.pop(0) - run["began"] + 70 if cuts and cuts[0] - run["began"] < 2400 else 14


def any_day(seed):
    """Two days on which all of it happens, as this number has it."""
    r = random.Random(seed)
    cuts = [r.uniform(DAY / 12, DAY * 11 / 12), r.uniform(DAY * 13 / 12, DAY * 23 / 12)]
    return {"called": [r.uniform(0, 3) for _ in range(r.choice([1, 1, 2, 3, 5]))],
            "work": lambda run: cuts.pop(0) - run["began"] + 70 if cuts and cuts[0] - run["began"] < 2400 else r.uniform(9, 25),
            "fails": {n: r.choice(["not taken", "no answer"]) for n in range(200) if r.random() < 0.06},
            "schedule": [h * 3600 + m * MINUTE + r.uniform(0, 1500) for h in range(47) for m in (7, 37) if r.random() < 0.7],
            "listed": lambda: r.uniform(0, 45), "runner": lambda: r.uniform(4, 40)}


def main():
    os.environ.update(GITHUB_REPOSITORY="an/example", GITHUB_REF_NAME="main",
                      MARATHON=json.dumps({"consoles": {}, "machines": {}, "gcp": {}, "azure": {}, "aws": {}, "asker": {"key": "", "crt": ""}}))
    half_hours = [h * 1800 + 400 for h in range(95)]
    for what, day in (
            ("a day like any other", {"called": [0], "work": a_look}),
            ("a run that has nothing to do but see that another is at work", {"called": [0, 1], "work": a_look}),
            ("two that begin in one second", {"called": [0, 0], "work": a_look}),
            ("five that begin together", {"called": [0, 0, 1, 1, 2], "work": a_look}),
            ("the day's cut", {"called": [0], "work": with_cuts()}),
            ("the schedule's runs beside the chain", {"called": [0], "work": with_cuts(), "schedule": half_hours}),
            ("the schedule's run in the second in which the next one begins", {"called": [0], "work": a_look, "schedule": [s * 1800 + s for s in range(1, 90)]}),
            ("calls that GitHub does not take", {"called": [0], "work": a_look, "fails": {5: "not taken", 9: "no answer", 14: "not taken", 15: "not taken"}}),
            *((f"any two days, number {seed}", any_day(seed)) for seed in range(60))):
        with tempfile.TemporaryDirectory() as d:
            os.environ["RUNNER_TEMP"] = d
            day = Runs(**day).go()
        for at in range(HALF_AN_HOUR + 5 * MINUTE, 2 * DAY, MINUTE):
            assert len(day.waiting(at)) <= 1, f"{what}: the runs {day.waiting(at)} wait at {day.at(at)}, of {len(day.runs)}"
        assert not day.together(), f"{what}: two looked at once at {[str(day.at(t)) for t in day.together()]}"
        assert day.gap() < 50 * MINUTE, f"{what}: nobody looked for {day.gap():.0f} seconds"
        print(f"{what}: {len(day.runs)} runs in two days, {len(day.looks)} looked, one at a time; one waited at a time; "
              f"never more than {day.gap() / 60:.0f} minutes from one look to the next")
    return 0


if __name__ == "__main__":
    sys.exit(main())
