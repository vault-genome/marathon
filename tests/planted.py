#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Holds tools/check.py to faults planted in a record: a small fleet with keys
of its own lives four days here, its record is taken, and then every fault
below is planted into it, one at a time. The check has to refuse each, or to
end the count, and to say why.

  python3 tests/planted.py
"""
import base64
import copy
import datetime
import json
import pathlib
import sys
import tempfile

from life import FLEET, START, Life, a_round, exact, life, signed

import beacon
import check
import fleet
import journal


def chained(record):
    """The lines numbered and chained anew: what a forger would do."""
    out, prev = [], journal.FIRST
    for n, d in enumerate(record, 1):
        d = {**d, "n": n, "prev": prev}
        prev = journal.digest(fleet.canonical(d))
        out.append(d)
    return out


def taken(record, passports=FLEET, raw=None):
    c = check.Count(passports)
    for d in record:
        line = fleet.canonical(d)
        c.take(d["at"][:10], line if raw is None else raw(line), d)
    return c.counter()


def main():
    good = life()
    record = good.record
    c = taken(record)
    assert (c["days"], c["moves"], c["servers_cut"], c["custodians_cut"], c["longest_standstill_seconds"], c["ended"], c["owner_signed"]) == (4, 4, 4, 1, 52.0, [], []), c
    assert [p["server"] for p in c["path"]] == [5, 1, 2, 3, 4] and c["now"]["at_work"] and c["record"]["states_made_again"] == 0, c
    assert c["since"] == journal.text(START) and c["restarted_in_place"] == 0 and 380 <= c["states"] <= 390, c
    print(f"a good record of {len(record)} lines is taken: {c['days']} days, {c['moves']} moves, {c['states']} states")

    at = lambda kind, nth=0: [i for i, d in enumerate(record) if d["kind"] == kind][nth]                                        # noqa: E731
    looks = [i for i, d in enumerate(record) if d["kind"] == "look"]
    after = [i for i, d in enumerate(record) if d.get("purpose") == "after"]
    wrong, caught = 0, 0

    def refused(what, why, plant, rechain=True, **more):
        nonlocal wrong, caught
        r = copy.deepcopy(record)
        r = plant(r) or r
        try:
            taken(chained(r) if rechain else r, **more)
        except fleet.Refused as e:
            if why in str(e):
                caught += 1
                return
            print(f"WRONG REASON: {what}: {e}")
        else:
            print(f"NOT REFUSED: {what}")
        wrong += 1

    def ends(what, why, x):
        nonlocal wrong, caught
        try:
            c = taken(x.record)
        except fleet.Refused as e:
            print(f"REFUSED, AND THE COUNT SHOULD END: {what}: {e}")
        else:
            if c["ended"] and why in c["ended"][-1]["why"]:
                caught += 1
                return
            print(f"THE COUNT GOES ON: {what}: {c['ended']}")
        wrong += 1

    def put(i, **k):
        return lambda r: r[i].update(k)

    def inside(i, name, change, by=None):
        """A custodian's answer changed, and signed again when `by` is given."""
        def plant(r):
            v = r[i]["views"][name]
            change(v)
            if by:
                r[i]["views"][name] = signed(by, {k: x for k, x in v.items() if k != "signature"})
        return plant

    # The record's own form.
    refused("a line changed and not chained anew", "a line before it", put(at("cut"), name="Another"), rechain=False)
    refused("a line taken out", "a line before it", lambda r: r.pop(at("wait") if any(d["kind"] == "wait" for d in r) else at("answer")) and r, rechain=False)
    refused("two lines in another order", "a line before it", lambda r: r.__setitem__(slice(3, 5), [r[4], r[3]]), rechain=False)
    refused("the first line taken out", "a line before it", lambda r: r[1:], rechain=False)
    refused("a line with a space in it", "one form", lambda r: None, raw=lambda b: b.replace(b'":', b'": ', 1))
    refused("a time that goes back", "out of its time", put(looks[5], at=record[looks[2]]["at"]))
    refused("a line of a kind nobody knows", "no known kind", put(at("cut"), kind="note"))
    refused("a look without its views", "the form of its kind", lambda r: r[looks[3]].pop("views") and None)
    # What the custodians signed.
    refused("one letter in an answer", "not signed", inside(looks[4], "custodian-2", lambda v: v["ring"].update(turn=v["ring"]["turn"] + 1)))
    refused("an answer signed by a stranger", "not signed", inside(looks[4], "custodian-2", lambda v: None, by="a stranger"))
    refused("one custodian's answer under another's name", "another's", lambda r: r[looks[4]]["views"].update({"custodian-1": r[looks[4]]["views"]["custodian-2"]}) if False else r[looks[4]]["views"].update({"custodian-1": signed("custodian-1", {k: x for k, x in r[looks[4]]["views"]["custodian-2"].items() if k != "signature"})}))
    refused("an answer of an hour ago", "another question", lambda r: r[looks[6]]["views"].update({"custodian-1": r[looks[5]]["views"]["custodian-1"]}))
    refused("a custodian nobody named", "names no custodian", lambda r: r[looks[4]]["views"].update({"custodian-9": r[looks[4]]["views"]["custodian-2"]}))
    refused("an old number in the question", "seconds old", lambda r: r[looks[6]].update(pulse=r[looks[4]]["pulse"]))
    refused("a number of the time to come", "seconds old", lambda r: r[looks[4]].update(pulse=r[looks[6]]["pulse"]))
    refused("a pulse's number changed", "another question", lambda r: r[looks[4]]["pulse"].update(value="00" * 32))
    refused("a purpose changed", "another question", put(looks[4], purpose="after"))
    refused("an answer of another time than its line", "not of the time", inside(looks[4], "custodian-2", lambda v: v.update(at="2027-01-04T00:00:00Z"), by="custodian-2"))
    refused("a custodian that tells of no ring", "tells of no ring", inside(looks[4], "custodian-2", lambda v: v.pop("ring") and None, by="custodian-2"))
    refused("the reserve's answer signed by a stranger", "not signed", inside(looks[4], "reserve-1", lambda v: None, by="a stranger"))
    refused("a policy nobody signed", "does not name", inside(looks[4], "custodian-2", lambda v: v.update(policy_sha256="00" * 32), by="custodian-2"))

    def beat(i, change, by):
        def edit(v):
            b = json.loads(base64.b64decode(v["ring"]["heartbeat"]))
            change(b)
            b = signed(by, {k: x for k, x in b.items() if k != "signature"}) if by else b
            v["ring"]["heartbeat"] = base64.b64encode(json.dumps(b).encode()).decode()
        return inside(i, "custodian-1", edit, by="custodian-1")

    refused("a heartbeat changed", "heartbeat of server", beat(looks[4], lambda b: b["last"].update(generation=99), None))
    refused("a heartbeat of another server", "heartbeat of server", beat(looks[4], lambda b: None, "server 3"))
    refused("a heartbeat of another turn", "another policy or turn", beat(looks[4], lambda b: b["custody"].update(turn=7), f"server {json.loads(json.dumps(record[looks[4]]['views']['custodian-1']['ring']['primary']))}"))
    refused("a stop list the owner did not sign", "stop list", inside(looks[4], "custodian-1", lambda v: v["stop"].update(list=base64.b64encode(json.dumps(signed("a stranger", {"serial": 2, "stop_all": False, "reason": "x", "issued_at": "2027-01-04T01:00:00Z"})).encode()).decode()), by="custodian-1"))
    # The draw and the cut.
    refused("the draw changed", "the number draws", put(at("draw"), cut_at="2027-01-04T03:00:00Z"))
    refused("a second draw", "drawn once", lambda r: r.insert(at("draw") + 1, copy.deepcopy(r[at("draw")])))
    refused("a draw by a number of the day before", "its first second", lambda r: r[at("draw", 1)].update(pulse=r[at("draw", 0)]["pulse"]))
    refused("a draw by the day's second number", "its first second", lambda r: r[at("draw")].update(pulse=a_round(r[at("draw")]["pulse"]["round"] + 1)))
    refused("a cut before its minute", "before the minute", lambda r: r.insert(at("draw") + 1, {**copy.deepcopy(r[at("cut")]), "at": r[at("draw")]["at"]}))
    refused("a cut without a draw", "before the minute", lambda r: r.pop(at("draw")) and None)
    refused("a cut of a server without the model", "another server", put(at("cut"), machine="server-3"))
    refused("a second cut on one day", "a second server", lambda r: r.insert(at("answer") + 1, copy.deepcopy(r[at("cut")])))
    wednesday = next(i for i, d in enumerate(record) if d["kind"] == "cut" and d["machine"].startswith("custodian"))
    other = next(f"custodian-{n}" for n in (1, 2, 3) if f"custodian-{n}" != record[wednesday]["machine"])
    refused("a cut of another custodian than drawn", "another custodian", put(wednesday, machine=other))
    refused("a custodian cut on a day that drew none", "another custodian", lambda r: r.insert(at("answer") + 1, {**copy.deepcopy(r[at("cut")]), "machine": "custodian-1"}))
    refused("an answer to nothing", "nothing that was asked", put(at("answer"), to=1))
    refused("a wait without a reason", "without its reason", lambda r: r.insert(3, {"n": 0, "prev": "", "at": r[2]["at"], "kind": "wait", "why": ""}))
    refused("a stamp over another line", "not over the line", lambda r: r[at("stamp")].update(by=r[at("stamp", 1)]["by"]))
    refused("a line changed before a stamp, all chained anew", "not over the line", put(at("cut"), name="Another"))

    # A forger who has the custodians' keys writes what cannot be.
    def lived(change, days=2, at_turn=None):
        x = Life()
        x.look()
        x.t = START + datetime.timedelta(minutes=7)
        x.go(seconds=0)
        x.day(1)
        change(x)
        return x

    def impossible(what, why, change):
        nonlocal wrong, caught
        try:
            c = taken(lived(change).record)
        except fleet.Refused as e:
            if why in str(e):
                caught += 1
                return
            print(f"WRONG REASON: {what}: {e}")
        else:
            print(f"NOT REFUSED: {what}: {c['ended']}")
        wrong += 1

    def earlier(x):
        x.turn -= 1
        x.look()

    def two_homes(x):
        x.server = 3
        x.look()

    def off_the_path(x):
        x.move(2)
        x.server = 3
        x.look()

    def two_tales(x):
        x.moves[-1] = {**x.moves[-1], "to": 4}
        x.look()

    impossible("a move told in two ways", "in two ways", two_tales)
    impossible("an earlier turn", "an earlier turn", earlier)
    impossible("two servers in one turn", "the moves lead to", two_homes)
    impossible("the model where no move led", "the moves lead to", off_the_path)

    # What ends the count.
    def one_signature(x):
        x.move(2)
        alone = [x.moves[-1]]
        x.look(**{"custodian-2": {"ring": {"moves": []}}, "custodian-3": {"ring": {"moves": []}}, "custodian-1": {"ring": {"moves": alone}}})

    def of_two_minds(x):
        x.move(2)
        m = x.moves[-1]
        x.look(**{"custodian-2": {"ring": {"moves": [{**m, "to": 4}]}}, "custodian-3": {"ring": {"moves": [{**m, "to": 5}]}}, "custodian-1": {"ring": {"moves": [m]}}})

    def owner_moves_it(x):
        x.policy, x.turn, x.server, x.seq = 2, 0, 3, 0
        x.look()

    def owner_brings_it_back(x):
        x.look(beat={"at": exact(x.t - datetime.timedelta(hours=1))})
        x.policy, x.turn = 2, 0
        x.look()

    def owner_stops_it(x):
        x.stop = 2
        x.look(stops=True)

    ends("a move that one custodian signed", "two custodians signed", lived(one_signature))
    ends("a move the custodians tell differently", "two custodians signed", lived(of_two_minds))
    ends("the owner's new policy with the model elsewhere", "brought the model back", lived(owner_moves_it))
    ends("the owner's new policy after a standstill", "brought the model back", lived(owner_brings_it_back))
    ends("the owner's stop", "stopped the model", lived(owner_stops_it))

    # What stands in the count without ending it.
    def older(x):
        x.look()
        x.generation -= 3
        x.look()

    c = taken(lived(older).record)
    assert not c["ended"] and c["record"]["states_made_again"] == 3, c
    print("states that a server lost and made again are counted")

    def stands_and_goes_on(x):
        x.look()
        silent = exact(x.t)
        x.t += datetime.timedelta(minutes=30)
        x.look(beat={"at": silent})
        x.t += datetime.timedelta(minutes=10)
        x.started = x.t
        x.look()

    c = taken(lived(stands_and_goes_on).record)
    assert not c["ended"] and c["longest_standstill_seconds"] == 2400.0 and c["restarted_in_place"] == 1 and c["moves"] == 1, c
    print("a standstill that nobody moved the model out of is counted: 2400 seconds, and one restart in place")

    def stands_still(x):
        x.look()
        silent = exact(x.t)
        x.t += datetime.timedelta(hours=30)
        x.look(beat={"at": silent})

    c = taken(lived(stands_still).record)
    assert c["days"] == 0 and [(e["days"], e["why"]) for e in c["ended"]] == [(1, "the model stood for more than an hour")] and not c["now"]["at_work"], c
    print("a model that stands for more than an hour ends the count: the day before it stays, and none after it is counted")

    def back_before_the_look(x):
        x.look()
        silent = exact(x.t)
        x.t += datetime.timedelta(minutes=2)
        x.look(beat={"at": silent, "status": "stopped"})
        x.t += datetime.timedelta(minutes=1)
        x.started = x.t
        x.go(hours=5)
        x.look()

    c = taken(lived(back_before_the_look).record)
    assert not c["ended"] and c["longest_standstill_seconds"] == 180.0, c
    print("a standstill ends when the server's own sentinel starts again, not when somebody looks")

    def stopped_and_again(x):
        x.stop = 2
        x.look(stops=True, beat={"status": "stopped"})
        x.t += datetime.timedelta(hours=5)
        x.look(stops=True, beat={"status": "stopped"})
        x.stop = 3
        x.t += datetime.timedelta(hours=1)
        x.look()
        x.go(hours=25)
        x.look()

    c = taken(lived(stopped_and_again).record)
    assert len(c["ended"]) == 1 and c["days"] == 1 and c["moves"] == 0 and c["longest_standstill_seconds"] == 0 and len(c["owner_signed"]) == 2, c
    print("after the owner's stop a new count begins at zero, and the old one stays")

    # The first minute of the count.
    def new_year(change):
        x = Life()
        x.look()
        change(x)
        x.go(hours=25)
        x.look()
        return taken(x.record)

    def stands_after_midnight(x):
        x.t = START + datetime.timedelta(minutes=7)
        x.look(beat={"at": exact(x.t - datetime.timedelta(minutes=4))})
        x.t += datetime.timedelta(minutes=30)
        x.look()

    def stands_over_midnight(x):
        x.t = START + datetime.timedelta(minutes=7)
        x.look(beat={"at": exact(x.t - datetime.timedelta(minutes=9))})
        x.t += datetime.timedelta(minutes=30)
        x.look()

    def stands_for_hours(x):
        x.t = START + datetime.timedelta(hours=3)
        x.look(beat={"at": exact(START + datetime.timedelta(minutes=20))})
        x.t += datetime.timedelta(minutes=30)
        x.look()

    c = new_year(stands_after_midnight)
    assert (c["since"], c["days"], c["longest_standstill_seconds"]) == (journal.text(START), 1, 2040.0), c
    c = new_year(stands_over_midnight)
    assert (c["since"], c["days"], c["longest_standstill_seconds"]) == ("2027-01-04T00:37:00Z", 1, 0), c
    c = new_year(stands_for_hours)
    assert (c["since"], c["ended"], c["longest_standstill_seconds"]) == ("2027-01-04T03:30:00Z", [], 0), c
    print("the count starts with its day where the model was at work over that minute, else with the look that finds it at work")

    # A move of which nobody who answers knows the lost server's last word, and
    # one whose teller has forgotten it since.
    def followed(x):
        x.move(2)
        known = dict(x.moves[-1])
        x.moves[-1] = {k: v for k, v in known.items() if k in ("turn", "from", "to", "trigger", "continued_at")}
        x.look()

    def forgotten(x):
        x.move(2)
        x.look()
        x.moves[-1] = {k: v for k, v in x.moves[-1].items() if k in ("turn", "from", "to", "trigger", "continued_at")}
        x.look()

    c = taken(lived(followed).record)
    assert not c["ended"] and c["moves"] == 2 and c["last_moves"][-1]["seconds"] is None and c["longest_standstill_seconds"] == 52.0, c
    c = taken(lived(forgotten).record)
    assert not c["ended"] and [m["seconds"] for m in c["last_moves"]] == [52.0, 52.0] and all(m["counted"] for m in c["last_moves"]), c
    print("a move whose last word nobody knows is a move, and what a custodian told once stays told")

    # Every number is the beacon's own: of the draws and of the questions.
    with tempfile.TemporaryDirectory() as d:
        book = journal.Journal(pathlib.Path(d))
        for line in record:
            book.put(line)
        numbers = {line["pulse"]["round"] for line in record if "pulse" in line}
        beacon.number = lambda which, alike, where: a_round(which)
        assert check.the_numbers(book) == (len(numbers), 0)
        for what, other in (("a draw", record[at("draw")]), ("a question", record[looks[2]])):
            beacon.number = lambda which, alike, where: a_round(which + (which == other["pulse"]["round"])) | {"round": which}
            try:
                check.the_numbers(book)
                print(f"NOT REFUSED: {what} by a number the beacon never gave")
                wrong += 1
            except fleet.Refused:
                caught += 1

        def silent(which, alike, where):
            raise OSError("the beacon does not answer")

        beacon.number = silent
        assert check.the_numbers(book) == (len(numbers), len(numbers))

    # And what does not end it: the owner's new policy while the model is at work.
    def goes_on(x):
        x.look()
        x.policy, x.turn, x.moves = 2, 0, []
        x.go(minutes=20)
        x.look()

    c = taken(lived(goes_on).record)
    assert not c["ended"] and [(h["what"], h["serial"]) for h in c["owner_signed"]] == [("policy", 2)], c
    print(f"the owner's new policy while the model is at work is shown, and the count goes on")
    print(f"{caught} planted faults of {caught + wrong} are caught")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
