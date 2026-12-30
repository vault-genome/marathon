#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checks the marathon's record and counts it, out of signatures alone.

  tools/check.py             every line, every signature, and the count
  tools/check.py --chips     and the processor's own report in every heartbeat
  tools/check.py --numbers   and every number of the beacon, at the beacon
  tools/check.py --stamps    and the time stamps of the two authorities
  tools/check.py --all       all of it
  tools/check.py --write     writes counter.json and badge.json anew

It needs Python 3.9; the chips and the stamps need OpenSSL 3 as well.
counter.json is what this program says of the record, and nothing else writes
it. RULES.md has the rules that it holds the record to.
"""
import argparse
import base64
import concurrent.futures
import datetime
import functools
import hashlib
import json
import pathlib
import sys

import beacon
import fleet
import journal
import stamps
from fleet import Refused
from journal import text, when

ROOT = pathlib.Path(__file__).resolve().parent.parent
ALIVE = 60              # a heartbeat no older than this is of a model at work
STANDS = 3600           # a model that stood for longer has not lived on
NUMBER_AGE = 15 * 60    # a question's number is no older than this
ANSWER = (-30, 240)     # an answer was given within these seconds of its line


def seconds(a, b):
    return (b - a).total_seconds()


def many(n, what):
    return f"{n} {what}" + ("" if n == 1 else "s")


def answered(view, name, at):
    """When a custodian answered, held to the time of the line it stands in."""
    said = when(view["at"])
    if not ANSWER[0] <= seconds(at, said) <= ANSWER[1]:
        raise Refused(f"{name}'s answer is not of the time of its line")
    return said


def rules(root):
    """What the count is held to, by its bytes: the keys, the rules, this program."""
    names = ["RULES.md", "fleet.json", *(f"tools/{p.name}" for p in (root / "tools").glob("*.py"))]
    return {n: hashlib.sha256((root / n).read_bytes()).hexdigest() for n in sorted(names) if (root / n).exists()}


class Count:
    """The record, taken line by line, and what it amounts to so far."""

    def __init__(self, passports, chips=False):
        self.f, self.chips = passports, chips
        self.start = when(passports["start"])
        self.names = {s["server"]: s for s in passports["servers"]}
        self.n, self.prev, self.at, self.raw = 0, journal.FIRST, None, b""
        self.day = self.drawn = None
        self.cut_today, self.calls, self.stops = set(), {}, {}
        self.state = None           # the last look in which two custodians agreed
        self.worked = None          # when the model was last seen at work
        self.quiet = None           # its last word, while it is not
        self.stopped = False        # whether the owner's stop is in force
        self.moves = {}             # (policy, turn) -> what each custodian says of that move
        self.path = []              # where the model was, from when to when
        self.off = {}               # the machines the robot left without power, since when
        self.now = None             # the count that runs
        self.past = []              # the counts that ended, and why
        self.broken = False         # whether anything has ended, a count or the wait for one
        self.hand = []              # what the owner signed
        self.rules, self.changed = None, []
        self.total = dict.fromkeys(("looks", "answers", "chips", "stamps", "remade"), 0)

    def take(self, day, raw, d):
        """The next line, or why it is none."""
        try:
            self.line(day, raw, d)
        except (KeyError, TypeError, ValueError, StopIteration, IndexError) as e:
            raise Refused(f"record/{day}.jsonl, line {d.get('n')}: it has not the form of its kind ({type(e).__name__}: {e})") from None
        except Refused as e:
            raise Refused(f"record/{day}.jsonl, line {d.get('n')}: {e}") from None

    def line(self, day, raw, d):
        if fleet.canonical(d) != raw:
            raise Refused("the line is not in the record's one form")
        if d["n"] != self.n + 1 or d["prev"] != self.prev:
            raise Refused("a line before it is missing or was changed")
        at = when(d["at"])
        if d["at"][:10] != day or (self.at and at < self.at):
            raise Refused("the line is out of its time")
        if day != self.day:
            self.day, self.drawn, self.cut_today = day, None, set()
        self.at = at
        getattr(self, "on_" + d["kind"], self.unknown)(d)
        self.n, self.prev, self.raw = d["n"], journal.digest(raw), raw

    def unknown(self, d):
        raise Refused(f"a line of no known kind: {d['kind']}")

    # What the custodians signed.
    def on_look(self, d):
        age = seconds(beacon.at(d["pulse"]), self.at)
        if not -5 <= age <= NUMBER_AGE:
            raise Refused(f"the question's number is {age:.0f} seconds old")
        told = {}
        for name, view in d["views"].items():
            ring, beat = fleet.read_view(self.f, name, view, fleet.question(d["pulse"], d["purpose"], name))
            said = answered(view, name, self.at)
            if beat and self.chips:
                self.chip(ring["heartbeat"], ring["primary"])
            self.owner(view, said)
            if ring:
                told.setdefault((view["policy_serial"], ring["turn"], ring["primary"]), []).append((name, said, ring, beat))
            self.total["answers"] += 1
        self.total["looks"] += 1
        key, agree = max(told.items(), key=lambda kv: len(kv[1]), default=(None, []))
        if len(agree) >= 2:
            self.seen(*key, agree)

    @functools.lru_cache(maxsize=None)
    def chip(self, heartbeat, server):
        import chip
        chip.stands(json.loads(base64.b64decode(heartbeat)), self.names[server])
        self.total["chips"] += 1

    def owner(self, view, said):
        """The owner's stop list in an answer: a new one is the owner's hand."""
        raw = (view.get("stop") or {}).get("list")
        if not raw or raw in self.stops:
            return
        stop = json.loads(base64.b64decode(raw))
        fleet.signed(stop, self.f["owner_public_key"], "the owner's stop list")
        if stop["serial"] > max(self.stops.values(), default=self.f["first_stop_list"]):
            self.stopped = bool(stop.get("stop_all"))
            self.hand.append({"at": stop["issued_at"], "what": "stop list", "serial": stop["serial"], "why": stop["reason"]})
            if self.stopped:
                self.end(said, "the owner stopped the model: " + stop["reason"])
        self.stops[raw] = stop["serial"]

    def seen(self, policy, turn, server, agree):
        """What two custodians at least say alike, held to what they said before."""
        said = max(s for _, s, _, _ in agree)
        beat = max((b for *_, b in agree if b), key=lambda b: when(b["at"]), default={})
        last = beat.get("last") or {}
        for name, _, ring, _ in agree:
            for m in ring.get("moves", []):
                told = self.moves.setdefault((policy, m["turn"]), {})
                was = told.get(name, m)
                if (was["from"], was["to"], was["continued_at"]) != (m["from"], m["to"], m["continued_at"]):
                    raise Refused(f"{name} tells the move of turn {m['turn']} in two ways")
                told[name] = max(was, m, key=len)
        was, now = self.state, {
            "policy": policy, "turn": turn, "server": server, "said": said, "generation": last.get("generation"), "sealed_at": last.get("sealed_at"),
            "started_at": beat.get("started_at"), "at_work": beat.get("status") == "watching" and seconds(when(beat["at"]), said) <= ALIVE,
            "ready": fleet.ready([ring for _, _, ring, _ in agree]), "custodians": sorted(name for name, *_ in agree)}
        if was is None:
            self.path.append({"server": server, "from": text(said)})
        elif (policy, turn) < (was["policy"], was["turn"]):
            raise Refused("the custodians went back to an earlier turn")
        else:
            (self.by_the_owner if policy > was["policy"] else self.by_themselves)(was, now, said)
            if now["generation"] is None:
                now["generation"], now["sealed_at"] = was["generation"], was["sealed_at"]
            if now["started_at"] is None and (now["policy"], now["turn"]) == (was["policy"], was["turn"]):
                now["started_at"] = was["started_at"]
        self.state = now
        self.work(was, now, beat, said)

    def by_themselves(self, was, now, said):
        """From the last look to this one by the moves the custodians signed."""
        at = was["server"]
        for turn in range(was["turn"], now["turn"]):
            m = self.move(now["policy"], turn)
            if m is None or m["from"] != at:
                self.end(said, f"the model left server {at} by no move that two custodians signed")
                self.arrive(now["server"], said, said)
                return
            at = m["to"]
            self.arrive(at, when(m["said_at"] or m["continued_at"]), when(m["continued_at"]))
        if at != now["server"]:
            raise Refused(f"in turn {now['turn']} the model is on server {now['server']}, and the moves lead to server {at}")
        if None not in (was["generation"], now["generation"]):
            self.total["remade"] += max(0, was["generation"] + (now["turn"] > was["turn"]) - now["generation"])

    def by_the_owner(self, was, now, said):
        """Under a policy that the owner signed since: the count goes on only
        where the model was at work and went on from where it was."""
        p = next(p for p in self.f["policies"] if p["serial"] == now["policy"])
        self.hand.append({"at": p["signed_at"], "what": "policy", "serial": p["serial"], "why": p["why"]})
        if not was["at_work"] or now["server"] != was["server"] or (now["generation"] or was["generation"] or 0) < (was["generation"] or 0):
            self.end(said, "the owner brought the model back: " + p["why"])
        if now["server"] != was["server"]:
            self.arrive(now["server"], said, said)

    def arrive(self, server, left, came):
        self.path[-1]["to"] = text(left)
        self.path.append({"server": server, "from": text(came)})

    def work(self, was, now, beat, said):
        """Whether the model is at work, since when, and how long it was not."""
        stood, self.quiet = self.quiet, None
        if not now["at_work"]:
            self.quiet = stood or (when(beat["at"]) if beat else said)
        elif self.now and was and (was["policy"], was["turn"]) == (now["policy"], now["turn"]):
            anew = was["started_at"] != now["started_at"]
            if stood:
                self.now["stood"].append(round(max(0.0, seconds(stood, min(said, when(now["started_at"])) if anew else said)), 1))
            self.now["restarts"] += anew
        if self.now and self.amount()["longest_standstill_seconds"] > STANDS:
            self.end(said, "the model stood for more than an hour")
        if self.now is None and said >= self.start and not self.stopped:
            # With the day it is set for, where the model was at work before that
            # minute and has not stood since before it; else with this look.
            over = bool(was) and was["at_work"] and was["said"] < self.start and not self.broken and (
                self.quiet is None or self.quiet >= self.start and seconds(self.quiet, said) <= STANDS)
            if over or now["at_work"]:
                self.now = {"since": self.start if over else said, "first": now["generation"], "cuts": 0, "custodians_cut": 0, "restarts": 0, "stood": []}
        if now["at_work"]:
            self.worked = said

    def move(self, policy, turn):
        """A move as two custodians at least tell it alike, or None. One that only
        followed the others does not know the lost server's last word."""
        told = {}
        for name, m in self.moves.get((policy, turn), {}).items():
            told.setdefault((m["from"], m["to"], m["continued_at"]), {})[name] = m
        best = max(told.values(), key=len, default={})
        if len(best) < 2:
            return None
        said = max((m["said_at"] for m in best.values() if m.get("said_at")), default=None)
        return {**max(best.values(), key=len), "said_at": said, "signed_by": sorted(best)}

    # What the robot did.
    def on_rules(self, d):
        if self.rules is not None:
            names = sorted(n for n in {**self.rules, **d["files"]} if self.rules.get(n) != d["files"].get(n))
            self.changed.append({"at": d["at"], "files": names})
        self.rules = d["files"]

    def on_draw(self, d):
        if self.drawn or d["pulse"]["round"] != beacon.round_of(self.day):
            raise Refused("a day is drawn once, by the round of its first second")
        drawn = beacon.draw(self.day, d["pulse"])
        if {k: d[k] for k in ("cut_at", "custodian") if k in d} != drawn:
            raise Refused(f"the number draws {drawn}")
        self.drawn = drawn

    def on_cut(self, d):
        if not self.drawn or self.at < when(self.drawn["cut_at"]):
            raise Refused("the cut is before the minute drawn for it")
        kind = d["machine"].split("-")[0]
        if kind in self.cut_today:
            raise Refused(f"a second {kind} is cut on one day")
        if kind == "server" and (not self.state or d["machine"] != f"server-{self.state['server']}"):
            raise Refused("the cut is of another server than the one the model is on")
        if kind != "server" and d["machine"] != self.drawn.get("custodian"):
            raise Refused("the cut is of another custodian than the one drawn")
        self.cut_today.add(kind)
        self.calls[d["n"]] = d

    def on_on(self, d):
        self.calls[d["n"]] = d

    def on_answer(self, d):
        asked = self.calls.pop(d["to"], None)
        if asked is None:
            raise Refused("an answer to nothing that was asked")
        if "refused" in d:
            return
        if asked["kind"] == "on":
            self.off.pop(asked["machine"], None)
            return
        if asked["cloud"] != "Google Cloud":        # a reset gives the power back at once
            self.off[asked["machine"]] = d["at"]
        if self.now:
            self.now["cuts" if asked["machine"].startswith("server") else "custodians_cut"] += 1

    def on_wait(self, d):
        if not d.get("why"):
            raise Refused("a wait without its reason")

    def on_stamp(self, d):
        for who, token in d["by"].items():
            if who not in stamps.OF or not stamps.over(base64.b64decode(token), self.raw):
                raise Refused(f"{who}'s stamp is not over the line before it")
            self.total["stamps"] += 1

    # What it amounts to.
    def end(self, at, why):
        """The count ends; the next begins with the next look that finds the model at work."""
        if self.now:
            self.past.append({**self.amount(), "to": text(at), "why": why})
        self.now, self.broken = None, True

    def done(self):
        """The moves that are done: from the lost server's last word, by its own
        clock, to the first state the next one sealed, by that one's."""
        out = []
        for policy, turn in sorted(self.moves):
            m = self.move(policy, turn)
            if m:
                out.append({"turn": turn, "from": m["from"], "to": m["to"], "sign": m.get("trigger"), "last_word": m["said_at"], "first_state": m["continued_at"],
                            "seconds": round(seconds(when(m["said_at"]), when(m["continued_at"])), 1) if m["said_at"] else None, "signed_by": m["signed_by"]})
        return out

    def amount(self):
        """What the count that runs amounts to: its days up to the last look
        that found the model at work."""
        c = self.now or {"since": None, "first": None, "cuts": 0, "custodians_cut": 0, "restarts": 0, "stood": []}
        moves = [m for m in self.done() if c["since"] and when(m["first_state"]) >= c["since"]]
        stood = [m["seconds"] for m in moves if m["seconds"] is not None] + c["stood"] + ([round(seconds(self.quiet, self.at), 1)] if self.quiet and self.now else [])
        return {"since": text(c["since"]) if c["since"] else None,
                "days": max(0, int(seconds(c["since"], self.worked) // 86400)) if c["since"] else 0,
                "states": self.state["generation"] - c["first"] if None not in (c["first"], self.state and self.state["generation"]) else 0,
                "moves": len(moves), "longest_standstill_seconds": max(stood, default=0), "restarted_in_place": c["restarts"],
                "servers_cut": c["cuts"], "custodians_cut": c["custodians_cut"]}

    def counter(self):
        s, since = self.state, self.now and self.now["since"]
        since_start = lambda t: when(t) >= self.start                                                   # noqa: E731
        return {
            "schema": "vault-genome/marathon/counter/v1", "at": text(self.at) if self.at else None, "start": self.f["start"], **self.amount(),
            "now": {"server": s["server"], **{k: self.names[s["server"]][k] for k in ("name", "cloud", "place")}, "at_work": s["at_work"],
                    "seen_at": text(self.worked) if self.worked else None, "generation": s["generation"], "newest_state": s["sealed_at"], "turn": s["turn"], "policy": s["policy"],
                    "ready": s["ready"], "custodians": s["custodians"], "without_power": dict(sorted(self.off.items()))} if s else None,
            "path": [p for p in self.path if "to" not in p or since_start(p["to"])],
            "last_moves": [{**m, "counted": bool(since) and when(m["first_state"]) >= since} for m in self.done()[-8:]],
            "owner_signed": [h for h in self.hand if since_start(h["at"])], "ended": self.past, "rules_changed": [c for c in self.changed if since_start(c["at"])],
            "record": {"lines": self.n, "sha256": self.prev, "looks": self.total["looks"], "answers": self.total["answers"], "states_made_again": self.total["remade"]},
        }


def count(root=ROOT, chips=False):
    """The whole record of a directory, checked and counted."""
    c = Count(json.loads((root / "fleet.json").read_text()), chips)
    for day, raw, d in journal.Journal(root / "record").lines():
        c.take(day, raw, d)
    return c


def write(root, c):
    """counter.json, and what the badge says."""
    (root / "counter.json").write_text(json.dumps(c, indent=1, ensure_ascii=False) + "\n")
    hand = len(c["owner_signed"])
    message = f"{many(c['days'], 'day')}, {many(c['moves'], 'move')}" + (f", {hand} signed by a person" if hand else "")
    (root / "badge.json").write_text(json.dumps({"schemaVersion": 1, "label": "at work", "message": message, "color": "1d1d1f"}) + "\n")


def the_numbers(record):
    """Asks the beacon for every number once more, at another address than the
    robot asks first; how many it gave no answer for."""
    said = {d["pulse"]["round"]: d for _, _, d in record.lines() if "pulse" in d}

    def once_more(which):
        try:
            return beacon.number(which, 1, beacon.WHERE[1:])
        except OSError:
            return None

    with concurrent.futures.ThreadPoolExecutor(8) as several:
        found = dict(zip(said, several.map(once_more, said)))
    for which, pulse in found.items():
        if pulse and pulse != said[which]["pulse"]:
            raise Refused(f"the beacon gave another number for round {which} than line {said[which]['n']} says")
    return len(found), sum(p is None for p in found.values())


def the_stamps(record):
    """Holds every stamp to the authority's root and to its line's time."""
    before = b""
    for _, raw, d in record.lines():
        for who, token in d["by"].items() if d["kind"] == "stamp" else ():
            stamps.verify(base64.b64decode(token), before, who, when(d["at"]))
        before = raw


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("chips", "numbers", "stamps", "all", "write"):
        p.add_argument("--" + name, action="store_true")
    p.add_argument("directory", nargs="?", type=pathlib.Path, default=ROOT, help="where fleet.json and record/ are; this repository")
    a = p.parse_args()
    record, also = journal.Journal(a.directory / "record"), ""
    try:
        c = count(a.directory, chips=a.chips or a.all)
        if a.numbers or a.all:
            numbers, silent = the_numbers(record)
            also += f"The {numbers} numbers are the beacon's{f', but it did not answer for {silent}' if silent else ''}. "
        if a.stamps or a.all:
            the_stamps(record)
            also += f"The {c.total['stamps']} time stamps are of the two authorities. "
        said, kept = c.counter(), a.directory / "counter.json"
        if a.write:
            write(a.directory, said)
        if kept.exists() and json.loads(kept.read_text()) != said:
            raise Refused("counter.json says something else than the record")
    except Refused as e:
        print("REFUSED:", e)
        return 1
    except stamps.openssl.Missing as e:
        print("NOT CHECKED:", e)
        return 2
    if not c.n:
        print(f"The record is empty. The count begins at {said['start']}.")
        return 0
    n = said["now"] or {}
    print((f"The record stands: {said['record']['lines']} lines, {said['record']['answers']} signed answers"
           + (f", {c.total['chips']} reports of the chips" if c.chips else "") + ". " + also).rstrip())
    if said["since"]:
        print(f"{many(said['days'], 'day')} since {said['since']}: {many(said['states'], 'state')}, {many(said['moves'], 'move')}, "
              f"the longest standstill {said['longest_standstill_seconds']} seconds.")
    else:
        print(f"The count begins at {said['start']}." if not said["ended"] else "No count runs now.")
    print(f"The model is {'at work' if n.get('at_work') else 'not at work'} on server {n.get('server')}, {n.get('name')}.")
    for h in said["owner_signed"]:
        print(f"The owner signed {h['what']} {h['serial']} at {h['at']}: {h['why']}")
    for e in said["ended"]:
        print(f"A count of {many(e['days'], 'day')} ended at {e['to']}: {e['why']}")
    for r in said["rules_changed"]:
        print(f"Changed at {r['at']}: {', '.join(r['files'])}")
    if c.rules is not None and c.rules != rules(a.directory):
        print("The files here are not yet those the record names: the robot writes a change down at its next run.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
