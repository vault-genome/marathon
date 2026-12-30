# SPDX-License-Identifier: AGPL-3.0-or-later
"""Two strangers' clocks: RFC 3161 time stamps over the record.

A stamp says that a line, and with it every line before it, stood at that
second. Whoever stamps is given the line's SHA-256 and nothing else. OpenSSL
reads what they answer, and tools/tsa has the root each of them stands under.
"""
import calendar
import hashlib
import pathlib
import secrets
import tempfile
import time
import urllib.request

import openssl
from fleet import Refused

OF = {"digicert": "http://timestamp.digicert.com", "sectigo": "http://timestamp.sectigo.com"}
ROOTS = pathlib.Path(__file__).resolve().parent / "tsa"
SHA256 = bytes.fromhex("0609608648016503040201")


def _der(tag, content):
    n = len(content)
    size = bytes([n]) if n < 128 else bytes([0x80 | (n.bit_length() + 7) // 8]) + n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([tag]) + size + content


def ask(line, who):
    """That authority's stamp over a line, as it answers."""
    imprint = _der(0x30, _der(0x30, SHA256 + b"\x05\x00") + _der(0x04, hashlib.sha256(line).digest()))
    query = _der(0x30, b"\x02\x01\x01" + imprint + _der(0x02, b"\x01" + secrets.token_bytes(8)) + b"\x01\x01\xff")
    req = urllib.request.Request(OF[who], data=query, headers={"Content-Type": "application/timestamp-query"})
    with urllib.request.urlopen(req, timeout=30) as r:
        answer = r.read(1 << 20)
    if not over(answer, line):
        raise Refused(f"{who} gave no stamp over the line")
    return answer


def over(answer, line):
    """True when the stamp was granted and names this line's SHA-256."""
    return answer[:1] == b"\x30" and b"\x30\x03\x02\x01\x00" in answer[:16] and _der(0x04, hashlib.sha256(line).digest()) in answer


def verify(answer, line, who, at):
    """Holds a stamp to the authority's root, and its time to the record's."""
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        (d / "stamp").write_bytes(answer), (d / "line").write_bytes(line)
        said = openssl.run("ts", "-reply", "-in", str(d / "stamp"), "-text").stdout.decode("utf-8", "replace")
        given = next((s.split(":", 1)[1].strip() for s in said.splitlines() if s.startswith("Time stamp:")), "")
        try:
            second = calendar.timegm(time.strptime(given.split(".")[0] if "." in given else given, "%b %d %H:%M:%S %Y GMT"))
        except ValueError:
            raise Refused(f"{who}'s stamp has no time") from None
        r = openssl.run("ts", "-verify", "-attime", str(second), "-in", str(d / "stamp"), "-data", str(d / "line"), "-CAfile", str(ROOTS / (who + ".pem")))
    if r.returncode != 0 or b"Verification: OK" not in r.stdout + r.stderr:
        raise Refused(f"{who} did not give that stamp")
    if abs(second - at.timestamp()) > 300:
        raise Refused(f"{who}'s stamp is of {given}, and the line of {at:%b %d %H:%M:%S %Y}")
