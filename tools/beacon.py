# SPDX-License-Identifier: AGPL-3.0-or-later
"""The number nobody here chooses: quicknet, the public beacon of drand.

Every three seconds the League of Entropy (Cloudflare, EPFL and others) signs the
number of the round, by a threshold of its members together. A round's value is
the SHA-256 of that signature: nobody has it before its time, and afterwards
everybody gets the same. The round of a day's first second draws the day's cut,
and the newest round goes into every question a custodian is asked.
"""
import datetime
import hashlib
import http.client
import json
import urllib.request

UTC = datetime.timezone.utc
CHAIN = "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"
WHERE = ("api.drand.sh", "drand.cloudflare.com", "api2.drand.sh", "api3.drand.sh")
FIRST, EVERY = 1692803367, 3                # when its first round was, and the seconds from one to the next
FRESH = datetime.timedelta(minutes=1)


def at(pulse):
    """The second a round belongs to."""
    return datetime.datetime.fromtimestamp(FIRST + (pulse["round"] - 1) * EVERY, UTC)


def round_of(day):
    """The round of a day's first second, UTC."""
    midnight = int(datetime.datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp())
    return (midnight - FIRST) // EVERY + 1


def _ask(host, which):
    request = urllib.request.Request(f"https://{host}/{CHAIN}/public/{which}", headers={"User-Agent": "marathon"})
    with urllib.request.urlopen(request, timeout=8) as r:
        said = json.loads(r.read(4096))
    if which not in ("latest", said["round"]):
        raise ValueError(f"{host} gives round {said['round']}")
    return {"round": said["round"], "value": hashlib.sha256(bytes.fromhex(said["signature"])).hexdigest()}


def number(which, alike=2, where=WHERE):
    """A round, or the latest, as so many of the beacon's addresses give it alike."""
    said, by = None, set()
    for host in where * 2:
        if host in by:
            continue
        try:
            one = _ask(host, said["round"] if said else which)
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            continue
        if said and one != said:
            raise OSError(f"{host} gives another number for round {said['round']}")
        said = one
        by.add(host)
        if len(by) == alike:
            return said
    raise OSError("the beacon does not answer")


def newest():
    pulse = number("latest")
    if abs(datetime.datetime.now(UTC) - at(pulse)) > FRESH:
        raise OSError("the beacon stands still")
    return pulse


def first(day):
    return number(round_of(day))


def draw(day, pulse):
    """What a day's first round decides: the minute of the cut, from 02:00 to
    21:59 UTC, and on a Wednesday which custodian loses its power too."""
    value = int(pulse["value"], 16)
    minute = 120 + value % 1200
    drawn = {"cut_at": f"{day}T{minute // 60:02d}:{minute % 60:02d}:00Z"}
    if datetime.date.fromisoformat(day).weekday() == 2:
        drawn["custodian"] = f"custodian-{value // 1200 % 3 + 1}"
    return drawn
