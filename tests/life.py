# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small fleet for the tests, with keys of its own that guard nothing: where
its model is, what its custodians and its servers' sentinels sign, and the
marathon's record of it.
"""
import base64
import datetime
import functools
import hashlib
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import beacon  # noqa: E402
import ed25519  # noqa: E402
import fleet  # noqa: E402
import journal  # noqa: E402
import stamps  # noqa: E402

UTC = datetime.timezone.utc
START = datetime.datetime(2027, 1, 4, tzinfo=UTC)       # a Monday
POLICY = hashlib.sha256(b"a policy").hexdigest()
NEXT = hashlib.sha256(b"the next policy").hexdigest()


def seed(name):
    return hashlib.sha256(name.encode()).digest()


@functools.lru_cache(maxsize=None)
def keys(name):
    return (*ed25519._expand(seed(name)), ed25519.public_of(seed(name)))


def sign(name, message):
    """RFC 8032, section 5.1.6. The keys of this file guard nothing."""
    a, prefix, public = keys(name)
    r = ed25519._hash(prefix, message)
    big_r = ed25519._bytes(ed25519._mul(r, ed25519.B))
    return big_r + ((r + ed25519._hash(big_r, public, message) * a) % ed25519.L).to_bytes(32, "little")


def signed(name, doc):
    return {**doc, "signature": base64.b64encode(sign(name, fleet.canonical(doc))).decode()}


def key(name):
    return keys(name)[2].hex()


def exact(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


FLEET = {
    "schema": "vault-genome/marathon/fleet/v1", "start": journal.text(START), "first_stop_list": 1, "owner_public_key": key("owner"),
    "policies": [{"serial": 1, "sha256": POLICY, "signed_at": "2027-01-03T20:00:00Z", "why": "the first"},
                 {"serial": 2, "sha256": NEXT, "signed_at": "2027-01-06T09:00:00Z", "why": "a machine was made anew"}],
    "servers": [{"server": n, "name": f"Server {n}", "cloud": "a cloud", "place": "a place", "protection": "none", "measurements": [],
                 "public_key": key(f"server {n}"), "policies": [1, 2]} for n in range(1, 6)],
    "custodians": [*({"name": f"custodian-{n}", "label": f"Place {n}", "public_key": key(f"custodian-{n}")} for n in range(1, 4)),
                   {"name": "reserve-1", "label": "Place 4", "public_key": key("reserve-1"), "reserve": True}],
}


def a_round(n):
    """A round of a beacon of paper."""
    return {"round": n, "value": hashlib.sha256(f"round {n}".encode()).hexdigest()}


class Life:
    """The small fleet: where its model is, and what its custodians sign."""

    def __init__(self):
        self.t, self.server, self.turn, self.generation, self.seq = START - datetime.timedelta(hours=1), 5, 0, 10, 1
        self.policy, self.stop, self.moves, self.sealed = 1, 1, [], self.t
        self.record, self.silent, self.started = [], set(), self.t

    def add(self, kind, **says):
        prev = journal.digest(fleet.canonical(self.record[-1])) if self.record else journal.FIRST
        d = {"n": len(self.record) + 1, "prev": prev, "at": journal.text(self.t), "kind": kind, "run": "a run", **says}
        self.record.append(d)
        return d

    def pulse(self, t=None):
        return a_round((int((t or self.t).timestamp()) - beacon.FIRST) // beacon.EVERY + 1)

    def view(self, name, number, **other):
        digest = {1: POLICY, 2: NEXT}[self.policy]
        beat = signed(f"server {self.server}", {
            "schema": "vault-genome/heartbeat/v4", "sentinel": f"server {self.server}", "seq": self.seq, "at": exact(self.t), "started_at": exact(self.started), "status": "watching",
            "last": {"generation": self.generation, "bundle_sha256": hashlib.sha256(str(self.generation).encode()).hexdigest(), "sealed_at": exact(self.sealed)},
            "custody": {"policy_serial": self.policy, "policy_sha256": digest, "turn": self.turn}, **other.get("beat", {})})
        ring = {"turn": self.turn, "primary": self.server, "heartbeat": base64.b64encode(json.dumps(beat).encode()).decode(),
                "servers": [{"server": n, "score": 0 if n == self.server else 100} for n in range(1, 6)], "moves": self.moves[-8:], **other.get("ring", {})}
        stop = signed("owner", {"schema": "vault-genome/revocation/v1", "serial": self.stop, "issued_at": journal.text(self.t), "stop_all": other.get("stops", False), "reason": "a list"})
        return signed(other.get("by", name), {
            "schema": "vault-genome/fleet-view/v1", "policy_serial": self.policy, "policy_sha256": digest, "custodian": name,
            "nonce": base64.b64encode(number).decode(), "at": exact(self.t), **({} if name.startswith("reserve") else {"ring": ring}),
            "stop": {"list": base64.b64encode(json.dumps(stop).encode()).decode()}})

    def look(self, purpose="look", **other):
        self.seq += 1
        pulse, views = self.pulse(), {}
        for c in FLEET["custodians"]:
            if c["name"] not in self.silent:
                mine = {**other, **other.get(c["name"], {})}
                views[c["name"]] = self.view(c["name"], fleet.question(pulse, purpose, c["name"]), **mine)
        return self.add("look", purpose=purpose, pulse=pulse, views=views)

    def go(self, **step):
        """Time goes on, and the model makes a state in every quarter of an hour."""
        t = self.t + datetime.timedelta(**step)
        self.generation += int((t - self.sealed).total_seconds() // 900)
        self.sealed += datetime.timedelta(seconds=900) * int((t - self.sealed).total_seconds() // 900)
        self.t = t

    def move(self, to):
        said = self.t
        self.t += datetime.timedelta(seconds=52)
        self.moves.append({"turn": self.turn, "from": self.server, "to": to, "trigger": "heartbeat-timeout", "said_at": exact(said),
                           "restored_at": exact(said + datetime.timedelta(seconds=32)), "continued_at": exact(self.t)})
        self.server, self.turn, self.generation, self.seq, self.sealed, self.started = to, self.turn + 1, self.generation + 1, 0, self.t, self.t
        self.t += datetime.timedelta(seconds=3)

    def day(self, to):
        """A day of the marathon: a look an hour, the draw, the cut in its minute."""
        day = self.t.date().isoformat()
        end = self.t.replace(hour=23, minute=20)
        pulse = a_round(beacon.round_of(day))
        self.look()
        d = self.add("draw", pulse=pulse, **beacon.draw(day, pulse))
        cut_at, done = journal.when(d["cut_at"]), False
        while self.t < end:
            if not done and cut_at - self.t <= datetime.timedelta(hours=2):
                self.go(seconds=(cut_at - self.t).total_seconds())
                self.look("before")
                c = self.add("cut", machine=f"server-{self.server}", name=f"Server {self.server}", cloud="a cloud")
                self.add("answer", to=c["n"], said={"call": "off"})
                self.move(to)
                self.look("after")
                if "custodian" in d:
                    c = self.add("cut", machine=d["custodian"], name=d["custodian"], cloud="a cloud")
                    self.add("answer", to=c["n"], said={"call": "off"})
                    self.silent = {d["custodian"]}
                    self.look("two of three")
                    self.silent = set()
                    o = self.add("on", machine=d["custodian"], cloud="a cloud", why="its time off is over")
                    self.add("answer", to=o["n"], said={"call": "on"})
                last = fleet.canonical(self.record[-1])
                self.add("stamp", by={"digicert": base64.b64encode(b"\x30\x00\x30\x03\x02\x01\x00" + stamps._der(4, hashlib.sha256(last).digest())).decode()})
                done = True
            self.go(seconds=min(7200, (end - self.t).total_seconds()))
            self.look()
        self.go(minutes=47)


def life(days=4):
    x = Life()
    x.look()
    x.t = START + datetime.timedelta(minutes=7)
    x.go(seconds=0)
    for to in (1, 2, 3, 4)[:days]:
        x.day(to)
    x.look()
    return x
