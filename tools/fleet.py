# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the three custodians say of the fleet, read by the keys in fleet.json.

A custodian answers one question at a time: whoever asks shows a number, and
the custodian signs what it knows of the fleet together with that number
(vault-genome/fleet-view/v1, ADR 0046 of the product). In it lies the last
heartbeat of the server at work, as that server's own sentinel signed it. So
an answer names who said it and is no older than the number.
"""
import base64
import hashlib
import http.client
import json
import re
import secrets
import ssl

import ed25519


class Refused(Exception):
    """Something here is not what its signature or its form says."""


def canonical(v):
    """The bytes the product signs: keys in order, no spaces, the letters as they are."""
    s = json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    for c, e in (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        s = s.replace(c, e)
    return s.encode()


def signed(doc, key, what):
    """Holds a document's own signature to a key, in hex."""
    if doc.get("alg"):
        raise Refused(f"{what} is signed under {doc['alg']}, not Ed25519")
    rest = {k: v for k, v in doc.items() if k != "signature"}
    try:
        signature = base64.b64decode(doc["signature"], validate=True)
    except (KeyError, ValueError):
        raise Refused(f"{what} has no signature")
    if not ed25519.verify(bytes.fromhex(key), canonical(rest), signature):
        raise Refused(f"{what} is not signed by the key fleet.json names")


def question(pulse, purpose, custodian):
    """The number a custodian is asked with: whoever has the beacon's can count it again."""
    return hashlib.sha256(canonical({
        "schema": "vault-genome/marathon/question/v1",
        "pulse": pulse,
        "purpose": purpose,
        "custodian": custodian,
    })).digest()


def read_view(fleet, custodian, view, number=None):
    """A custodian's answer, held to its key, to the number it was asked with
    and to the policy; what it says of the ring, and the heartbeat within. The
    reserve knows of no ring before it takes a place."""
    who = next((c for c in fleet["custodians"] if c["name"] == custodian), None)
    if who is None:
        raise Refused(f"fleet.json names no custodian {custodian}")
    signed(view, who["public_key"], f"{custodian}'s answer")
    if view.get("schema") != "vault-genome/fleet-view/v1" or view.get("custodian") != custodian:
        raise Refused(f"{custodian}'s answer is of another kind, or another's")
    if number is not None and base64.b64decode(view["nonce"]) != number:
        raise Refused(f"{custodian} answered another question")
    policy = next((p for p in fleet["policies"] if p["serial"] == view["policy_serial"]), None)
    if policy is None or policy["sha256"] != view["policy_sha256"]:
        raise Refused(f"{custodian} stands under a policy fleet.json does not name")
    ring = view.get("ring")
    if ring is None and who.get("reserve"):
        return None, None
    if ring is None:
        raise Refused(f"{custodian} tells of no ring")
    beat = None
    if ring.get("heartbeat"):
        beat = json.loads(base64.b64decode(ring["heartbeat"]))
        server = next((s for s in fleet["servers"] if s["server"] == ring["primary"] and policy["serial"] in s["policies"]), None)
        if server is None:
            raise Refused(f"fleet.json names no server {ring['primary']} under policy {policy['serial']}")
        signed(beat, server["public_key"], f"the heartbeat of server {ring['primary']}")
        said = beat.get("custody") or {}
        if (said.get("policy_serial"), said.get("policy_sha256"), said.get("turn")) != (policy["serial"], policy["sha256"], ring["turn"]):
            raise Refused(f"the heartbeat {custodian} shows is of another policy or turn than its ring")
    return ring, beat


def ready(rings):
    """The servers that two custodians at least would move the model to now."""
    votes = [s["server"] for ring in rings for s in ring["servers"] if s["score"] > 0 and s["server"] != ring["primary"]]
    return sorted(n for n in set(votes) if votes.count(n) >= 2)


def _tlv(b, at):
    """One value of a DER encoding: where it begins, where its content does, where it ends."""
    n, i = b[at + 1], at + 2
    if n & 0x80:
        k = n & 0x7F
        n, i = int.from_bytes(b[i:i + k], "big"), i + k
    return at, i, i + n


def issued_by(der, key):
    """True when that key signed the certificate (RFC 5280, section 4.1; RFC 8410)."""
    _, inside, _ = _tlv(der, 0)
    a, _, end = _tlv(der, inside)
    _, _, after = _tlv(der, end)
    _, bits, stop = _tlv(der, after)
    return der[after] == 3 and ed25519.verify(key, der[a:end], der[bits + 1:stop])


class Asker:
    """A person of the fleet's console with the role of a viewer: a key and its certificate."""

    def __init__(self, certificate, key, timeout=15):
        self.tls = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
        # The custodian is known by the key that signed its certificate, held
        # below before a word is sent, and by no list of authorities.
        self.tls.check_hostname = False
        self.tls.verify_mode = ssl.CERT_NONE
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_3
        self.tls.load_cert_chain(certificate, key)
        self.timeout = timeout

    def post(self, address, key, path, body):
        host, port = address.rsplit(":", 1)
        c = http.client.HTTPSConnection(host, int(port), timeout=self.timeout, context=self.tls)
        try:
            c.connect()
            if not issued_by(c.sock.getpeercert(True), bytes.fromhex(key)):
                raise Refused("what answers there is not that custodian")
            c.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            r = c.getresponse()
            raw = r.read(4 << 20)
        finally:
            c.close()
        if r.status != 200:
            said = re.search(rb'"(?:code|error)"\s*:\s*"([a-z_]+)"', raw)
            raise Refused(f"it answered {r.status} {said.group(1).decode() if said else ''}".strip())
        return json.loads(raw)

    def fleet(self, address, key, number=None):
        number = number or secrets.token_bytes(32)
        return self.post(address, key, "/v1/console/fleet", {"nonce_hex": number.hex()})
