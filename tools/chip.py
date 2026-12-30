# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the processor itself says of the server at work: every heartbeat in the
record carries a report of the chip it was written on, signed with a key AMD
vouches for. Read here with OpenSSL and AMD's own published certificates.

The report names the measurement of the machine's start, and binds the very
heartbeat it stands in: its REPORT_DATA begin with the heartbeat's SHA-256.
On Azure the chip vouches for the key of a virtual TPM, and that key signs
the heartbeat's SHA-256 (a TPM 2.0 quote).
"""
import base64
import functools
import hashlib
import json
import pathlib
import tempfile
import urllib.request

import openssl
from fleet import Refused, canonical

HERE = pathlib.Path(__file__).resolve().parent
CHIPS = HERE.parent / "chips"
# AMD's root keys, by the SHA-256 of their certificates (ARK-Milan, ARK-Genoa).
ROOTS = {"milan": "69d063b45344d26a2e94e1f4210de49ef555308287d4c174445c95639a540bcd", "genoa": "4c6598d19c18719c5dfd4a7d335f674e5bfe1d8f800cea2cf270c10d103db2f1"}
LINE = {(0x19, 0x01): "milan", (0x19, 0x11): "genoa"}


def _der_int(b):
    b = b.lstrip(b"\0") or b"\0"
    b = b"\0" + b if b[0] & 0x80 else b
    return bytes([2, len(b)]) + b


@functools.lru_cache(maxsize=None)
def _key_of(certificate, line, vlek):
    """The public key of a chip's certificate, once AMD's root has vouched for it."""
    chain = (HERE / "amd" / f"{line}{'-vlek' if vlek else ''}.pem").read_text()
    parts = [p + "-----END CERTIFICATE-----\n" for p in chain.split("-----END CERTIFICATE-----")[:2]]
    root = base64.b64decode("".join(l for l in parts[1].splitlines() if l and "-----" not in l))
    if hashlib.sha256(root).hexdigest() != ROOTS[line]:
        raise Refused(f"the root in tools/amd is not AMD's for {line}")
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        (d / "ask.pem").write_text(parts[0]), (d / "ark.pem").write_text(parts[1]), (d / "chip.der").write_bytes(certificate)
        openssl.run("x509", "-inform", "DER", "-in", str(d / "chip.der"), "-out", str(d / "chip.pem"))
        said = openssl.run("verify", "-no-CApath", "-no-CAstore", "-CAfile", str(d / "ark.pem"), "-untrusted", str(d / "ask.pem"), str(d / "chip.pem"))
        if said.returncode != 0:
            raise Refused("AMD's root does not vouch for the chip's certificate")
        return openssl.run("x509", "-in", str(d / "chip.pem"), "-noout", "-pubkey").stdout


def certificate_of(report, fetch=False):
    """The certificate AMD gives for the chip of a report at its firmware (VCEK),
    kept in chips/; with fetch it is taken from AMD when it is not there."""
    line = LINE.get((report[0x188], report[0x189]))
    if line is None:
        raise Refused("the report is of a processor this check does not know")
    chip, tcb = report[0x1A0:0x1E0].hex(), report[0x180:0x188]
    p = CHIPS / f"{line}-{chip[:16]}-{tcb.hex()}.der"
    if not p.exists():
        if not fetch:
            raise Refused(f"chips/{p.name} is not there")
        url = (f"https://kdsintf.amd.com/vcek/v1/{line.capitalize()}/{chip}"
               f"?blSPL={tcb[0]:02d}&teeSPL={tcb[1]:02d}&snpSPL={tcb[6]:02d}&ucodeSPL={tcb[7]:02d}")
        with urllib.request.urlopen(url, timeout=30) as r:
            p.write_bytes(r.read(1 << 16))
    return line, p.read_bytes()


def _report_stands(report, line, certificate, vlek=False):
    if len(report) != 1184 or int.from_bytes(report[0x34:0x38], "little") != 1:
        raise Refused("this is no signed report of an SEV-SNP chip")
    r, s = (report[a:a + 72][::-1] for a in (0x2A0, 0x2E8))
    sig = _der_int(r) + _der_int(s)
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        (d / "key.pem").write_bytes(_key_of(certificate, line, vlek)), (d / "sig").write_bytes(bytes([0x30, len(sig)]) + sig)
        if openssl.run("dgst", "-sha384", "-verify", str(d / "key.pem"), "-signature", str(d / "sig"), stdin=report[:0x2A0]).returncode != 0:
            raise Refused("the chip's key did not sign the report")
    if int.from_bytes(report[8:16], "little") >> 19 & 1:
        raise Refused("the machine may be looked into: its policy allows debugging")


def _quote_stands(evidence, report, content):
    """On Azure: the report vouches for the vTPM's key, and that key quoted the content."""
    raw, message, signature = (base64.b64decode(evidence[k]) for k in ("hcl_report", "quote_message", "quote_signature"))
    size = int.from_bytes(raw[32 + 1184 + 16:32 + 1184 + 20], "little")
    said = raw[32 + 1184 + 20:32 + 1184 + 20 + size]
    if raw[:4] != b"HCLA" or report[0x50:0x90] != hashlib.sha256(said).digest() + bytes(32):
        raise Refused("the chip does not vouch for that vTPM's keys")
    key = next(k for k in json.loads(said)["keys"] if k["kid"] == "HCLAkPub" and k["kty"] == "RSA" and "sign" in k["key_ops"])
    n, e = (base64.urlsafe_b64decode(key[k] + "=" * (-len(key[k]) % 4)) for k in ("n", "e"))
    # RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017, section 8.2.2)
    size, value = len(signature), pow(int.from_bytes(signature, "big"), int.from_bytes(e, "big"), int.from_bytes(n, "big"))
    info = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(message).digest()
    if value.to_bytes(size, "big") != b"\0\1" + b"\xff" * (size - len(info) - 3) + b"\0" + info:
        raise Refused("the vTPM's key did not sign the quote")
    name = int.from_bytes(message[6:8], "big")
    extra = message[8 + name:][2:2 + int.from_bytes(message[8 + name:10 + name], "big")]
    if message[:6] != bytes.fromhex("ff5443478018") or extra != hashlib.sha256(content).digest():
        raise Refused("the vTPM quoted something else than this heartbeat")


def stands(beat, server, fetch=False):
    """Holds a heartbeat to the chip it was written on, and the chip to AMD and
    to what fleet.json says of that server. Returns the measurement."""
    a = beat.get("attestation")
    if not a or a["kind"] != server["protection"]:
        raise Refused("the heartbeat carries no report of its chip")
    content = canonical({k: v for k, v in beat.items() if k not in ("signature", "alg", "attestation")})
    evidence = base64.b64decode(a["evidence"])
    if a["kind"] == "aws-sev-snp":
        e = json.loads(evidence)
        report = base64.b64decode(e["report"])
        _report_stands(report, "milan", base64.b64decode(e["vlek"]), vlek=True)
    elif a["kind"] == "azure-sev-snp":
        e = json.loads(evidence)
        report = base64.b64decode(e["hcl_report"])[32:32 + 1184]
        _report_stands(report, *certificate_of(report, fetch))
        _quote_stands(e, report, content)
    else:
        report = evidence
        _report_stands(report, *certificate_of(report, fetch))
    if a["kind"] != "azure-sev-snp" and report[0x50:0x70] != hashlib.sha256(content).digest():
        raise Refused("the chip's report is not of this heartbeat")
    measurement = report[0x90:0xC0].hex()
    if measurement not in server["measurements"]:
        raise Refused("the machine started from something else than fleet.json says")
    return measurement
