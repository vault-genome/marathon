# SPDX-License-Identifier: AGPL-3.0-or-later
"""The robot's three keys that are no keys: GitHub signs who the runner is,
each cloud takes that for an hour's right to switch the marathon's machines
off and on, and nothing else is stored anywhere. Plain HTTP requests.

  Google Cloud  instances.reset      the machine's memory is gone; it starts again by itself
  Amazon EC2    StopInstances with SkipOsShutdown, StartInstances
  Azure         powerOff with skipShutdown, start
"""
import datetime
import email.utils
import hashlib
import hmac
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request


class CloudSaid(Exception):
    """A cloud refused, and what it said."""


def _call(url, body=None, headers=None, method=None, timeout=60):
    data = body if body is None or isinstance(body, bytes) else urllib.parse.urlencode(body).encode()
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        code = re.search(rb'"(?:code|error|status)"\s*:\s*"?([A-Za-z0-9_. -]+)|<Code>([A-Za-z0-9_.]+)', e.read())
        said = next((g for g in code.groups() if g), b"").decode() if code else ""
        raise CloudSaid(f"{urllib.parse.urlsplit(url).hostname}: {e.code} {said}".strip()) from None


def _utc(said):
    """A cloud's own time of its answer, in the record's form."""
    try:
        t = email.utils.parsedate_to_datetime(said) if "," in said else datetime.datetime.fromisoformat(said)
        return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return ""


def runner_token(audience):
    """Who this runner is, signed by GitHub for that audience."""
    url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&audience=" + urllib.parse.quote(audience, safe="")
    _, _, raw = _call(url, headers={"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
    return json.loads(raw)["value"]


class Google:
    name = "Google Cloud"
    returns_by_itself = True

    def __init__(self, c, token=None):
        self.c, self.token = c, token or self._token

    def _token(self):
        pool = f"//iam.googleapis.com/projects/{self.c['number']}/locations/global/workloadIdentityPools/github/providers/marathon"
        _, _, raw = _call("https://sts.googleapis.com/v1/token", {
            "grantType": "urn:ietf:params:oauth:grant-type:token-exchange", "audience": pool,
            "scope": "https://www.googleapis.com/auth/cloud-platform",
            "requestedTokenType": "urn:ietf:params:oauth:token-type:access_token",
            "subjectToken": runner_token("https:" + pool), "subjectTokenType": "urn:ietf:params:oauth:token-type:jwt"})
        return json.loads(raw)["access_token"]

    def cut(self, m):
        url = f"https://compute.googleapis.com/compute/v1/projects/{self.c['project']}/zones/{m['zone']}/instances/{m['id']}/reset"
        _, _, raw = _call(url, b"", {"Authorization": "Bearer " + self.token()}, "POST")
        a = json.loads(raw)
        return {"call": "instances.reset", "operation": a["name"], "at": _utc(a["insertTime"])}


class Azure:
    name = "Microsoft Azure"
    returns_by_itself = False

    def __init__(self, c, token=None):
        self.c, self.token = c, token or self._token

    def _token(self):
        _, _, raw = _call(f"https://login.microsoftonline.com/{self.c['tenant']}/oauth2/v2.0/token", {
            "grant_type": "client_credentials", "client_id": self.c["client"], "scope": "https://management.azure.com/.default",
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
            "client_assertion": runner_token("api://AzureADTokenExchange")})
        return json.loads(raw)["access_token"]

    def _vm(self, m, act="", method="GET", query=""):
        url = (f"https://management.azure.com/subscriptions/{self.c['subscription']}/resourceGroups/{self.c['group']}"
               f"/providers/Microsoft.Compute/virtualMachines/{m['id']}{act}?api-version=2024-07-01{query}")
        _, h, raw = _call(url, b"" if method == "POST" else None, {"Authorization": "Bearer " + self.token()}, method)
        return h, json.loads(raw) if raw else {}

    def cut(self, m):
        h, _ = self._vm(m, "/powerOff", "POST", "&skipShutdown=true")
        return {"call": "powerOff, skipShutdown", "operation": h.get("x-ms-request-id", ""), "at": _utc(h.get("Date", ""))}

    def start(self, m):
        h, _ = self._vm(m, "/start", "POST")
        return {"call": "start", "operation": h.get("x-ms-request-id", ""), "at": _utc(h.get("Date", ""))}

    def state(self, m):
        _, v = self._vm(m, "/instanceView")
        code = next((s["code"] for s in v.get("statuses", []) if s["code"].startswith("PowerState/")), "")
        return {"PowerState/running": "on", "PowerState/stopped": "off", "PowerState/deallocated": "off"}.get(code, "between")


class Amazon:
    name = "Amazon Web Services"
    returns_by_itself = False

    def __init__(self, c, keys=None):
        self.c, self.keys = c, keys or self._keys

    def _keys(self):
        _, _, raw = _call("https://sts.us-east-2.amazonaws.com/", {
            "Action": "AssumeRoleWithWebIdentity", "Version": "2011-06-15", "RoleArn": self.c["role"],
            "RoleSessionName": "marathon", "WebIdentityToken": runner_token("sts.amazonaws.com")})
        return [re.search(f"<{t}>([^<]+)</{t}>".encode(), raw).group(1).decode() for t in ("AccessKeyId", "SecretAccessKey", "SessionToken")]

    def _ec2(self, m, action, **more):
        """One call of EC2's Query API, signed as AWS Signature Version 4 has it."""
        kid, secret, session = self.keys()
        region, host = m["region"], f"ec2.{m['region']}.amazonaws.com"
        body = urllib.parse.urlencode({"Action": action, "Version": "2016-11-15", "InstanceId.1": m["id"], **more}).encode()
        at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        h = {"content-type": "application/x-www-form-urlencoded; charset=utf-8", "host": host, "x-amz-date": at, "x-amz-security-token": session}
        if not session:
            del h["x-amz-security-token"]
        names = ";".join(sorted(h))
        asked = "\n".join(["POST", "/", "", *(f"{k}:{h[k]}" for k in sorted(h)), "", names, hashlib.sha256(body).hexdigest()])
        scope = f"{at[:8]}/{region}/ec2/aws4_request"
        k = ("AWS4" + secret).encode()
        for part in scope.split("/"):
            k = hmac.new(k, part.encode(), hashlib.sha256).digest()
        sig = hmac.new(k, "\n".join(["AWS4-HMAC-SHA256", at, scope, hashlib.sha256(asked.encode()).hexdigest()]).encode(), hashlib.sha256).hexdigest()
        h["Authorization"] = f"AWS4-HMAC-SHA256 Credential={kid}/{scope}, SignedHeaders={names}, Signature={sig}"
        _, back, raw = _call(f"https://{host}/", body, h)
        return back, raw

    def _act(self, m, action, call, **more):
        back, raw = self._ec2(m, action, **more)
        return {"call": call, "operation": re.search(rb"<requestId>([^<]+)", raw).group(1).decode(), "at": _utc(back.get("Date", ""))}

    def cut(self, m):
        return self._act(m, "StopInstances", "StopInstances, SkipOsShutdown", SkipOsShutdown="true", Force="true")

    def start(self, m):
        return self._act(m, "StartInstances", "StartInstances")

    def state(self, m):
        _, raw = self._ec2(m, "DescribeInstances")
        found = re.search(rb"<instanceState>.*?<name>([a-z-]+)</name>", raw, re.S)
        return {b"running": "on", b"stopped": "off"}.get(found and found.group(1), "between")


def of(secret):
    """The three clouds, by the names fleet.json calls them."""
    return {"gcp": Google(secret["gcp"]), "aws": Amazon(secret["aws"]), "azure": Azure(secret["azure"])}
