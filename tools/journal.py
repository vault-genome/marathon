# SPDX-License-Identifier: AGPL-3.0-or-later
"""The marathon's record: one file a day, one line an event, and every line
names the SHA-256 of the line before it, from the first line to the last.

A line is JSON in one form (fleet.canonical), so its bytes follow from what it
says. Whoever changes a line has to change every line after it, and the time
stamps two strangers put over them.
"""
import datetime
import hashlib
import json
import pathlib

import fleet

FIRST = "0" * 64


def text(t):
    return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def when(s):
    """A time as the record and the product write it, to the microsecond."""
    head, _, rest = s.rstrip("Z").partition(".")
    return datetime.datetime.fromisoformat(head + "+00:00").replace(microsecond=int((rest + "000000")[:6]))


def digest(line):
    return hashlib.sha256(line).hexdigest()


class Journal:
    """The record in a directory, read line by line and added to at its end."""

    def __init__(self, root):
        self.dir = pathlib.Path(root)

    def files(self):
        return sorted(self.dir.glob("20[0-9][0-9]-[01][0-9]-[0-3][0-9].jsonl"))

    def lines(self, files=None):
        """(the file's day, the line's bytes, what it says), in order."""
        for p in self.files() if files is None else files:
            for line in p.read_bytes().splitlines():
                yield p.stem, line, json.loads(line)

    def last(self):
        """The number of the last line and its SHA-256."""
        for p in reversed(self.files()):
            lines = p.read_bytes().splitlines()
            if lines:
                return json.loads(lines[-1])["n"], digest(lines[-1])
        return 0, FIRST

    def next(self, kind, at, **says):
        """The line that would come after the last one."""
        n, prev = self.last()
        return {"n": n + 1, "prev": prev, "at": text(at), "kind": kind, **says}

    def put(self, d):
        """Puts a line at the end of its day."""
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / (d["at"][:10] + ".jsonl"), "ab") as f:
            f.write(fleet.canonical(d) + b"\n")
