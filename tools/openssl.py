# SPDX-License-Identifier: AGPL-3.0-or-later
"""OpenSSL, for the two things Python's own library does not check: AMD's
certificates and the time stamps. The LibreSSL of a Mac reads neither whole.
"""
import functools
import re
import shutil
import subprocess


class Missing(Exception):
    """There is no OpenSSL 3 here."""


@functools.lru_cache(maxsize=None)
def program():
    for p in (shutil.which("openssl"), "/opt/homebrew/bin/openssl", "/usr/local/opt/openssl@3/bin/openssl"):
        try:
            found = re.match(r"OpenSSL (\d+)\.", subprocess.run([p, "version"], capture_output=True, text=True).stdout) if p else None
        except OSError:
            continue
        if found and int(found.group(1)) >= 3:
            return p
    raise Missing("the chips and the time stamps are read with OpenSSL 3, and there is none here; on a Mac: brew install openssl")


def run(*args, stdin=None):
    return subprocess.run([program(), *args], input=stdin, capture_output=True)
