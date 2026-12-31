# SPDX-License-Identifier: AGPL-3.0-or-later
"""One run of the marathon's robot, on a runner of GitHub's, every half-hour.

It asks the custodians what they know and writes down what they signed; it
switches on what has been off for long enough; it lets the beacon draw the
day's minute, and in that minute it takes the power of the server the model is
on. All it may do in the clouds is to switch these machines off and on: it
moves no model and holds no key of one. The custodians do that among
themselves, and RULES.md says what comes of it.
"""
import base64
import copy
import datetime
import json
import os
import pathlib
import sys
import time
import traceback

import beacon
import check
import chip
import clouds
import fleet
import github
import journal
import stamps
from journal import text, when

ROOT = pathlib.Path(__file__).resolve().parent.parent
HOUR = datetime.timedelta(hours=1)
OFF = 48 * HOUR         # a server of Amazon or Azure stays off so long after its cut
LATE = 6 * HOUR         # a machine that has not been ready for so long needs its owner
BLIND = 3 * HOUR        # and so does a robot that has written nothing for so long
WAIT = HOUR * 45 / 60   # a run waits so long for the drawn minute, and the next comes sooner than that
WATCH = 480             # so many seconds for a move
RETURN = 300            # and so many for a custodian to come back
TROUBLES = ("The model is not at work", "The check refuses the record", "A chip's report does not stand", "A machine needs its owner", "The robot does not get through")


class Clock:
    now = staticmethod(lambda: datetime.datetime.now(datetime.timezone.utc))
    sleep = staticmethod(time.sleep)


class Robot:
    def __init__(self, root, passports, secret, asker, makers, publish, run, clock=Clock, taken=None):
        self.f, self.s, self.asker, self.makers = passports, secret, asker, makers
        self.publish, self.run, self.clock = publish, run, clock
        self.root, self.record = pathlib.Path(root), journal.Journal(pathlib.Path(root) / "record")
        self.taken = taken or check.count(self.root)    # the record as the check takes it, up to its last line
        self.trouble = dict.fromkeys(TROUBLES, "")

    def say(self, *words):
        print(text(self.clock.now())[11:19], *words, flush=True)

    def add(self, kind, at=None, **says):
        """Puts a line down once the check has taken it: what the check would
        refuse is not written."""
        at = max(at or self.clock.now(), self.taken.at or when("1970-01-01T00:00:00Z"))
        d = self.record.next(kind, at, run=self.run, **says)
        after = copy.deepcopy(self.taken)
        after.take(d["at"][:10], fleet.canonical(d), d)
        self.record.put(d)
        self.taken = after
        return d

    def name(self, machine):
        """What people call it: Azure Netherlands; custodian-1 at Google Frankfurt."""
        if machine.startswith("server-"):
            return next(s["name"] for s in self.f["servers"] if f"server-{s['server']}" == machine)
        return f"{machine} at " + next(c["label"] for c in self.f["custodians"] if c["name"] == machine)

    # Asking.
    def look(self, purpose, tries=3, keep=True):
        """Every custodian asked with the newest number: what two of them at
        least say alike, and the line that keeps what each of them signed."""
        pulse, views, silent, told = beacon.newest(), {}, {}, {}
        at = when(text(self.clock.now()))
        for c in self.f["custodians"]:
            name = c["name"]
            number = fleet.question(pulse, purpose, name)
            for again in range(tries):
                try:
                    view = self.asker.fleet(self.s["consoles"][name], c["public_key"], number)
                    ring, beat = fleet.read_view(self.f, name, view, number)
                    said = check.answered(view, name, at)
                    views[name] = view
                    if ring:
                        told.setdefault((view["policy_serial"], ring["turn"], ring["primary"]), []).append((said, ring, beat))
                    silent.pop(name, None)
                    break
                except (OSError, ValueError, KeyError, fleet.Refused) as e:
                    silent[name] = str(e) if isinstance(e, fleet.Refused) else type(e).__name__
                    if again + 1 < tries:
                        self.clock.sleep(2)
        key, agree = max(told.items(), key=lambda kv: len(kv[1]), default=(None, []))
        found = Found(key, agree if len(agree) >= 2 else [], [n for n in views if views[n].get("ring")])
        line = {"at": at, "purpose": purpose, "pulse": pulse, "views": views, **({"silent": silent} if silent else {})}
        if keep:
            self.keep(found, line)
        return found, line

    def keep(self, found, line):
        """Writes a look down, with the certificate of a chip it is the first to
        show. False when the check refuses it."""
        try:
            self.add("look", **line)
        except fleet.Refused as e:
            self.trouble["The check refuses the record"] = str(e)
            self.say("REFUSED:", e)
            return False
        for _, ring, beat in found.agree:
            if beat:
                try:
                    chip.stands(beat, next(s for s in self.f["servers"] if s["server"] == ring["primary"]), fetch=True)
                except fleet.Refused as e:
                    self.trouble["A chip's report does not stand"] = f"{self.name('server-%d' % ring['primary'])}: {e}"
                except OSError as e:
                    self.say(f"the certificate of a chip could not be fetched: {type(e).__name__}")
        return True

    # Switching.
    def maker(self, machine):
        return self.makers[self.s["machines"][machine]["cloud"]]

    def call(self, line, act):
        """The cloud is asked, and what it answers is written down."""
        try:
            said = act(self.s["machines"][line["machine"]])
        except (clouds.CloudSaid, OSError, ValueError, KeyError, AttributeError) as e:
            said = str(e) if isinstance(e, clouds.CloudSaid) else type(e).__name__
            self.add("answer", to=line["n"], refused=said)
            self.say(f"{self.name(line['machine'])}: {said}")
            return False
        self.add("answer", to=line["n"], said=said)
        self.say(f"{self.name(line['machine'])}: {said['call']}")
        return True

    def switch_on(self, machine, why):
        maker = self.maker(machine)
        return self.call(self.add("on", machine=machine, cloud=maker.name, why=why), maker.start)

    def is_off(self, machine):
        """True for a machine without power that does not start again by itself."""
        maker = self.maker(machine)
        if maker.returns_by_itself:
            return False
        try:
            return maker.state(self.s["machines"][machine]) == "off"
        except (clouds.CloudSaid, OSError, ValueError, KeyError) as e:
            self.say(f"{self.name(machine)}: {e if isinstance(e, clouds.CloudSaid) else type(e).__name__}")
            return False

    def off_since(self):
        """When each machine lost its power that has not been given back."""
        cuts, asked = {}, {}
        for _, _, d in self.record.lines(self.record.files()[-5:]):
            if d["kind"] in ("cut", "on"):
                asked[d["n"]] = d
            elif d["kind"] == "answer" and "said" in d and d["to"] in asked:
                call = asked[d["to"]]
                if call["kind"] == "cut":
                    cuts[call["machine"]] = when(call["at"])
                else:
                    cuts.pop(call["machine"], None)
        return {m: at for m, at in cuts.items() if not self.maker(m).returns_by_itself}

    def bring_back(self):
        """Switches on what is off: a server after its two days; a custodian, and
        what nobody here cut, at once."""
        cuts = self.off_since()
        for machine in self.s["machines"]:
            since = cuts.get(machine)
            if since and machine.startswith("server-") and self.clock.now() - since < OFF:
                continue
            if self.is_off(machine):
                self.switch_on(machine, "its time off is over" if since else "it was found off")

    def bring_one_back(self):
        """Switches on the server that has been off the longest, before its two days are over."""
        off = {m: at for m, at in self.off_since().items() if m.startswith("server-")}
        if off:
            self.switch_on(min(off, key=off.get), "fewer than two others are ready")

    # The day's cut.
    def today(self, kind):
        day = text(self.clock.now())[:10]
        return [d for f, _, d in self.record.lines(self.record.files()[-1:]) if f == day and d["kind"] == kind]

    def draw(self):
        drawn = self.today("draw")
        if drawn:
            return drawn[-1]
        day = text(self.clock.now())[:10]
        try:
            pulse = beacon.first(day)
        except OSError as e:
            self.say(f"{e}: the day is not drawn yet")
            return None
        d = self.add("draw", pulse=pulse, **beacon.draw(day, pulse))
        self.stamp()
        self.say(f"today's cut is drawn for {d['cut_at'][11:16]} UTC")
        return d

    def cut(self, machine):
        maker = self.maker(machine)
        line = self.add("cut", machine=machine, name=self.name(machine), cloud=maker.name)
        self.tell(f"{self.name(machine)} is about to lose its power")
        return self.call(line, maker.cut)

    def cut_of_the_day(self, drawn):
        """The cut, or the reason why it waits; what was found last."""
        found, line = self.look("before", keep=False)
        why = ("no two custodians agree" if not found.agree else f"{len(found.answer)} of 3 custodians answer" if len(found.answer) < 3 else
               "a move is under way" if found.moving() else "the model is not at work" if not found.at_work() else
               "fewer than two other servers are ready" if len(found.others()) < 2 else None)
        if why:
            waits = self.today("wait")
            if not waits or waits[-1]["why"] != why:
                self.add("wait", why=why)
            self.say("the cut waits:", why)
            if found.agree and len(found.others()) < 2:
                self.bring_one_back()
            return found
        if not self.keep(found, line):
            return found
        policy, turn, server = found.key
        if self.cut(f"server-{server}"):
            found = self.watch(policy, turn)
            if drawn.get("custodian") and found.moved(policy, turn) and len(found.answer) == 3:
                self.cut_a_custodian(drawn["custodian"])
        self.stamp()
        return found

    def watch(self, policy, turn):
        """Until two custodians have the model at work on another server."""
        end = self.clock.now() + datetime.timedelta(seconds=WATCH)
        while True:
            found, line = self.look("after", tries=1, keep=False)
            if found.moved(policy, turn) or self.clock.now() >= end:
                break
            self.clock.sleep(4)
        self.keep(found, line)
        self.say(f"the model is at work on {self.name('server-%d' % found.key[2])}" if found.moved(policy, turn) else "the model has not moved")
        return found

    def cut_a_custodian(self, machine):
        """The other two are asked while it is gone, and all three once it is back."""
        if not self.cut(machine):
            return
        self.clock.sleep(30)
        self.look("two of three", tries=1)
        end = self.clock.now() + datetime.timedelta(seconds=RETURN)
        while True:
            if self.is_off(machine):
                self.switch_on(machine, "its time off is over")
            found, line = self.look("three again", tries=1, keep=False)
            if machine in found.answer or self.clock.now() >= end:
                break
            self.clock.sleep(6)
        self.keep(found, line)

    def stamp(self):
        """Two strangers' time over all that the record has so far."""
        last, by = self.record.files()[-1].read_bytes().splitlines()[-1], {}
        for who in stamps.OF:
            try:
                by[who] = base64.b64encode(stamps.ask(last, who)).decode()
            except (OSError, fleet.Refused) as e:
                self.say(f"{who}: {e if isinstance(e, fleet.Refused) else type(e).__name__}")
        if by:
            self.add("stamp", by=by)

    # A run.
    def write_the_rules(self):
        """The keys, the rules and the programs by their bytes, when they are new or changed."""
        files = check.rules(self.root)
        if files != self.taken.rules:
            self.add("rules", files=files)
            self.stamp()

    def once(self):
        try:
            self.write_the_rules()
            found, _ = self.look("look")
            self.say(f"{len(found.answer)} custodians answer;", f"turn {found.key[1]}, the model on {self.name('server-%d' % found.key[2])}" if found.agree else "no two agree")
            self.bring_back()
            drawn = self.draw()
            if drawn and not any(d["machine"].startswith("server-") for d in self.today("cut")):
                until = when(drawn["cut_at"]) - self.clock.now()
                if until <= WAIT:
                    self.tell(f"The fleet at {text(self.clock.now())[11:16]} UTC; the cut is drawn for {drawn['cut_at'][11:16]}")
                    self.clock.sleep(max(0, until.total_seconds()))
                    found = self.cut_of_the_day(drawn)
            if not found.at_work():
                self.clock.sleep(120)
                found, _ = self.look("again")
                if not found.at_work():
                    self.trouble["The model is not at work"] = "Two custodians at least do not have it at work. The record has what each of them says."
            late = self.unready()
            if late:
                self.trouble["A machine needs its owner"] = "Not ready for six hours: " + ", ".join(map(self.name, late))
        finally:
            self.tell(f"The fleet at {text(self.clock.now())[11:16]} UTC")

    def unready(self):
        """The machines that have their power and have not been ready for six hours, by the record."""
        seen, off, first = {}, self.off_since(), None
        for _, _, d in self.record.lines(self.record.files()[-3:]):
            at = when(d["at"])
            first = first or at
            if d["kind"] == "look":
                for name, view in d["views"].items():
                    ring = view.get("ring") or {"servers": [], "primary": 0}
                    seen.update({name: at, f"server-{ring['primary']}": at, **{f"server-{s['server']}": at for s in ring["servers"] if s["score"] > 0}})
            elif d["kind"] == "on":
                seen[d["machine"]] = at
        return [m for m in {**self.s["machines"], **self.s["consoles"]} if m not in off and self.clock.now() - seen.get(m, first) >= LATE]

    def tell(self, message):
        """Publishes the record so far, and beside it what the check makes of it."""
        check.write(self.root, self.taken.counter())
        self.publish(message)


class Found:
    """What two custodians at least say alike, and which of them answer."""

    def __init__(self, key, agree, answer):
        self.key, self.agree, self.answer = key, agree, answer

    def others(self):
        return fleet.ready([ring for _, ring, _ in self.agree])

    def moving(self):
        return any(ring.get("moving") for _, ring, _ in self.agree)

    def at_work(self):
        return any(beat and beat["status"] == "watching" and (said - when(beat["at"])).total_seconds() <= check.ALIVE for said, _, beat in self.agree)

    def moved(self, policy, turn):
        done = [m for _, ring, _ in self.agree for m in ring.get("moves", []) if m["turn"] == turn and m.get("continued_at")]
        return bool(self.agree) and self.key[0] == policy and self.key[1] > turn and len(done) >= 2 and self.at_work()


def main():
    secret = json.loads(os.environ["MARATHON"])
    for hidden in [a.rsplit(":", 1)[0] for a in secret["consoles"].values()] + [m["id"] for m in secret["machines"].values()] + \
            [v for c in ("gcp", "azure", "aws") for v in secret[c].values() if v]:
        print(f"::add-mask::{hidden}")
    here = pathlib.Path(os.environ["RUNNER_TEMP"])
    for part in ("key", "crt"):
        (here / part).touch(0o600)
        (here / part).write_text(secret["asker"][part])
    repo = github.Repository(ROOT)
    behind = repo.behind()
    if behind:                                  # that one looks; this one sees to it that a run waits after it
        repo.next_run(tries=12, patience=behind * github.LISTED)
        return 0
    repo.next_run()
    try:
        return run(repo, secret, here)
    finally:
        repo.next_run(tries=12)                 # one waits when this one ends, also where GitHub did not take the first call


def run(repo, secret, here):
    trouble, whole, began = dict.fromkeys(TROUBLES, ""), False, None
    try:
        repo.catch_up()
        passports = json.loads((ROOT / "fleet.json").read_text())
        robot = Robot(ROOT, passports, secret, fleet.Asker(str(here / "crt"), str(here / "key")), clouds.of(secret), repo.publish, repo.run_url())
        trouble, began = robot.trouble, robot.taken.at
        robot.once()
        whole = True
    except fleet.Refused as e:
        trouble["The check refuses the record"] = str(e)
        print("REFUSED:", e)
    except Exception as e:                      # a run that breaks off is followed by the next; many of them need a person
        traceback.print_exc()
        if began and Clock.now() - began >= BLIND:
            trouble["The robot does not get through"] = f"It has written nothing since {text(began)}: {type(e).__name__}."
    for title, says in trouble.items():
        repo.alarm(title, says, whole)
    return 0


if __name__ == "__main__":
    sys.exit(main())
