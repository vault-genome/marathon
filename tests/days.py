#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The robot's days on a small fleet, with a clock of their own: GitHub starts
it late or not at all, takes no commit, the beacons fall silent, clouds refuse,
a server does not come back, a custodian is gone or its clock is wrong.
Whatever comes, no day has two cuts, no cut is before its minute, the model is
never cut while fewer than two others are ready, and the check takes the whole
record.

  python3 tests/days.py [DAYS]
"""
import concurrent.futures
import contextlib
import datetime
import hashlib
import io
import json
import pathlib
import random
import sys
import tempfile

from life import FLEET, UTC, Life, a_round

import beacon
import check
import chip
import clouds
import fleet
import journal
import robot
import stamps

OWN = {1: "aws", 2: "azure", 3: "aws", 4: "gcp", 5: "gcp"}


NEVER = datetime.datetime.max.replace(tzinfo=UTC)


class World:
    """The fleet, the clouds and the clock that the robot meets."""

    def __init__(self, luck):
        self.life, self.luck = Life(), luck
        self.off, self.ready_at, self.lost_custodians = set(), {}, {}
        self.cuts, self.refuse = [], 0.0
        self.never = set()              # servers that come back and are not let in
        self.wrong_clock = set()        # custodians that tell a wrong time

    # The clock.
    def now(self):
        return self.life.t

    def sleep(self, s):
        self.life.go(seconds=s)
        for machine, at in list(self.ready_at.items()):
            if self.life.t >= at:
                del self.ready_at[machine]

    def ready(self, n):
        return f"server-{n}" not in self.off and f"server-{n}" not in self.ready_at and n not in self.never

    # The clouds.
    def cut(self, machine):
        if self.luck.random() < self.refuse:
            raise clouds.CloudSaid("a cloud: 503")
        kind, n = machine.split("-")
        if kind == "custodian":
            self.lost_custodians[machine] = self.life.t + datetime.timedelta(seconds=90)
            if machine != "custodian-1":        # the clouds of the others give no power back by themselves
                self.off.add(machine)
                self.lost_custodians[machine] = NEVER
            return {"call": "off"}
        n, x = int(n), self.life
        others = [s for s in range(1, 6) if s != x.server and self.ready(s)]
        self.cuts.append((x.t, n, x.server, len(others)))
        if OWN[n] == "gcp":
            self.ready_at[machine] = x.t + datetime.timedelta(seconds=86)
        else:
            self.off.add(machine)
        if n == x.server and others:
            x.move(others[0])
        return {"call": "off"}

    def start(self, machine):
        self.off.discard(machine)
        back = self.lost_custodians if machine.startswith("custodian") else self.ready_at
        back[machine] = self.life.t + datetime.timedelta(seconds=80)
        return {"call": "on"}

    # A custodian that is asked.
    def fleet(self, address, key, number):
        x = self.life
        until = self.lost_custodians.get(address)
        if until and x.t < until:
            raise TimeoutError
        x.t += datetime.timedelta(seconds=0.4)
        x.seq += 1
        servers = [{"server": n, "score": 100 if self.ready(n) and n != x.server else 0} for n in range(1, 6)]
        true, x.t = x.t, x.t + datetime.timedelta(minutes=10 if address in self.wrong_clock else 0)
        self.ready_now = [s["server"] for s in servers if s["score"]]
        view = x.view(address, number, ring={"servers": servers})
        x.t = true
        return view


class Cloud:
    def __init__(self, world, name, by_itself):
        self.w, self.name, self.returns_by_itself = world, name, by_itself

    def cut(self, m): return self.w.cut(m["id"])                                                    # noqa: E704
    def start(self, m): return self.w.start(m["id"])                                                # noqa: E704
    def state(self, m): return "off" if m["id"] in self.w.off else "on"                             # noqa: E704


def stamp(line, who):
    return b"\x30\x00\x30\x03\x02\x01\x00" + stamps._der(4, hashlib.sha256(line).digest())


def live(days, luck, late, refuse, never=(), silent=(), wrong_clock=(), lost=0.0):
    """So many days of the robot; the count at their end, and the world."""
    w = World(luck)
    w.refuse, w.never, w.wrong_clock = refuse, set(never), set(wrong_clock)
    for c in silent:
        w.lost_custodians[c] = NEVER

    def newest():
        if luck.random() < lost:
            raise OSError("the beacon does not answer")
        w.life.t += datetime.timedelta(seconds=luck.choice((0, 0, 0, 25)))      # it may take its time
        return w.life.pulse()

    def first(day):
        if luck.random() < lost:
            raise OSError("the beacon does not answer")
        return a_round(beacon.round_of(day))

    beacon.newest, beacon.first = newest, first
    stamps.ask = stamp
    chip.stands = lambda *a, **k: ""
    check.rules = lambda root: {"RULES.md": "00" * 32}
    machines = {**{f"server-{n}": {"cloud": OWN[n], "id": f"server-{n}"} for n in OWN},
                "custodian-1": {"cloud": "gcp", "id": "custodian-1"}, "custodian-2": {"cloud": "aws", "id": "custodian-2"}, "custodian-3": {"cloud": "azure", "id": "custodian-3"}}
    secret = {"consoles": {n: n for n in ("custodian-1", "custodian-2", "custodian-3", "reserve-1")}, "machines": machines}
    makers = {"gcp": Cloud(w, "Google Cloud", True), "aws": Cloud(w, "Amazon Web Services", False), "azure": Cloud(w, "Microsoft Azure", False)}
    troubles = []
    with tempfile.TemporaryDirectory() as d:
        root = pathlib.Path(d)
        (root / "fleet.json").write_text(fleet.canonical(FLEET).decode())
        end = w.life.t + datetime.timedelta(days=days, hours=1, minutes=30)
        there = {}                                      # what GitHub has of the record

        def publish(message):
            if message:
                assert json.loads((root / "counter.json").read_text()) == r.taken.counter(), f"published beside another count: {message}"
            if luck.random() < lost:
                raise OSError("GitHub takes no commit")
            there.update({p.name: p.read_bytes() for p in root.glob("record/*")})
            there["taken"] = r.taken

        while w.life.t < end:
            for p in root.glob("record/*"):             # a run begins with what the one before it published
                p.write_bytes(there[p.name]) if p.name in there else p.unlink()
            r = robot.Robot(root, FLEET, secret, w, makers, publish, "a run", w, there.get("taken"))
            with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(OSError):
                r.once()
            troubles.append((w.life.t, {k for k, v in r.trouble.items() if v}))
            w.sleep(luck.choice(late) * 60)
        lost = 0.0
        publish("")
        c = check.count(root)
        assert json.loads((root / "counter.json").read_text()) == c.counter(), "the robot counted otherwise than the check"
        record = [d for _, _, d in journal.Journal(root / "record").lines()]
    return c, w, record, troubles


def held(what, days, c, w, record, least):
    """What has to be so whatever comes; the line that tells of it."""
    by_day = {}
    for at, n, at_work_on, others in w.cuts:
        by_day.setdefault(at.date(), []).append(n)
        assert n == at_work_on, f"{what}: server {n} was cut with the model on {at_work_on}"
        assert others >= 2, f"{what}: a cut at {at} with {others} others ready"
    assert all(len(v) == 1 for v in by_day.values()), f"{what}: {by_day}"
    assert len(w.cuts) >= least, f"{what}: {len(w.cuts)} cuts in {days} days"
    n = c.counter()
    whole = int((c.worked - journal.when(n["since"])).total_seconds() // 86400)
    assert not c.past and n["days"] == whole >= days - 1, f"{what}: {n['days']} days, ended {c.past}"
    waits = sorted({d["why"] for d in record if d["kind"] == "wait"})
    return f"{what}: {n['days']} days, {n['moves']} moves, {n['custodians_cut']} custodians cut, {len(record)} lines" + (f"; the cut waited: {', '.join(waits)}" if waits else "")


def on_time(days, luck):
    c, w, record, troubles = live(days, luck, [30], 0.0)
    assert not any(t for _, t in troubles), [t for t in troubles if t[1]][:3]
    now = c.counter()["now"]
    assert now["ready"] == w.ready_now and len(w.ready_now) in (2, 3, 4) and now["custodians"] == ["custodian-1", "custodian-2", "custodian-3"], (now, w.ready_now)
    assert set(now["without_power"]) == w.off, (now, w.off)
    off = {}
    for d in record:
        if d["kind"] == "cut":
            off[d["machine"]] = d["at"]
        if d["kind"] == "on" and d["machine"].startswith("server"):
            hours = (journal.when(d["at"]) - journal.when(off[d["machine"]])).total_seconds() / 3600
            assert 48 <= hours < 49 or "fewer than two" in d["why"], f"{d['machine']} was off {hours:.1f} hours"
    return held("GitHub on time", days, c, w, record, days)


def late(days, luck):
    c, w, record, _ = live(days, luck, [30, 30, 47, 95, 210, 400], 0.0)
    return held("GitHub late by hours", days, c, w, record, days - 3)


def not_let_in(days, luck):
    c, w, record, troubles = live(days, luck, [30], 0.0, never=[5])
    assert any("A machine needs its owner" in t for _, t in troubles), "nobody was told of the server that did not come back"
    return held("a server that is not let in again", days, c, w, record, days - 1)


def custodian_gone(days, luck):
    _, w, record, troubles = live(days, luck, [30], 0.0, silent=["custodian-3"])
    assert not w.cuts and any(d["kind"] == "wait" and "2 of 3" in d["why"] for d in record) and any("A machine needs its owner" in t for _, t in troubles)
    return "a custodian that is gone: no server is cut, and the owner is told"


def wrong_clock(days, luck):
    c, w, record, troubles = live(days, luck, [30], 0.0, wrong_clock=["custodian-2"])
    assert not w.cuts and not any("custodian-2" in d["views"] for d in record if d["kind"] == "look") and not c.past and c.counter()["days"] == days
    assert not any("The check refuses the record" in t for _, t in troubles)
    return "a custodian with a wrong clock: its answers are left out, and the check takes the record"


def cut_short(days, luck):
    c, w, record, _ = live(days, luck, [30], 0.1, lost=0.12)
    found = sum(d["kind"] == "on" and d["why"] == "it was found off" for d in record)
    return held("runs that break off", days, c, w, record, days - 2) + f"; {found} times a machine was found off whose cut had no answer in the record"


def refusing(days, luck):
    c, w, record, _ = live(days, luck, [30], 0.4)
    assert len({at.date() for at, *_ in w.cuts}) == len(w.cuts) and c.counter()["days"] == days and any("refused" in d for d in record)
    return f"clouds that refuse: {len(w.cuts)} cuts in {days} days, none twice"


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    with concurrent.futures.ProcessPoolExecutor() as pool:
        told = [pool.submit(f, days, random.Random(2027 + n)) for n, f in enumerate((on_time, late, not_let_in, custodian_gone, wrong_clock, cut_short, refusing))]
        for t in told:
            print(t.result())
    return 0


if __name__ == "__main__":
    sys.exit(main())
