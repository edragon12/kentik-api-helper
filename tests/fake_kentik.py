"""A tiny fake Kentik API for testing (no real credentials or network needed).

It speaks the Kentik v6 REST shapes the app uses (camelCase, wrapped in {"device": ...} etc.) and is STRICT:
every request body is validated against Kentik's REAL OpenAPI schemas (tests/api_schemas.json, generated from
github.com/kentik/api-schema-public by tests/extract_schemas.py): unknown fields, wrong types or bad enum values get a
400 (the real API would silently drop unknown fields, which hides bugs). PUT on a device REPLACES it (like the real
v6 API), so tests prove the app really does read-merge-write.
"""
import json
import re
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import schema_check

GOOD_EMAIL, GOOD_TOKEN = "tester@example.com", "test-token-1234567890"

SITE_TYPES = {"SITE_TYPE_DATA_CENTER", "SITE_TYPE_CLOUD", "SITE_TYPE_BRANCH", "SITE_TYPE_CONNECTIVITY",
              "SITE_TYPE_CUSTOMER", "SITE_TYPE_OTHER"}


class FakeKentik:
    def __init__(self):
        self.log = []                 # list of dicts: method, path, headers, body
        self.fail_429_next = 0        # number of upcoming requests that should return 429
        self.credentials_new_api = True      # False -> the credential API returns 404 (text-box fallback test)
        self.agents_forbidden = False        # True -> the agents API returns 403 (member user)
        self.agents_status = None            # e.g. 404 / 500 -> the agents API returns that status
        self.agent_caps = {}                 # agent id -> [{"name": ..., "enabled": True}]
        self.caps_status = None              # e.g. 403 -> capabilities call fails
        self.agents = [{"id": "agent-1", "running": True, "config": {"name": "dc-agent-1", "siteId": "5"}},
                       {"id": "agent-2", "running": False, "config": {"name": "lab-agent"}}]
        self.credentials = [{"name": "snmp_v2c_cred", "type": "CREDENTIAL_TYPE_SNMP_V2C"},
                            {"name": "snmp_v3_cred", "type": "CREDENTIAL_TYPE_SNMP_V3"},
                            {"name": "st_cred", "type": "CREDENTIAL_TYPE_STREAMING_TELEMETRY"},
                            {"name": "bgp_md5", "type": "CREDENTIAL_TYPE_BGP_MD5"}]
        self.plans = [{"id": "11", "name": "Default", "active": True, "maxDevices": 50, "devices": []},
                      {"id": "12", "name": "Old plan", "active": False, "maxDevices": 5, "devices": []}]
        self.sites = [{"id": "5", "title": "Example DC", "lat": 30.27, "lon": -97.74, "type": "SITE_TYPE_DATA_CENTER",
                       "postalAddress": {"address": "1 Example St", "city": "Austin", "country": "US"}}]
        self.labels = [{"id": "1", "name": "edge", "color": "#111111"},
                       {"id": "2", "name": "core", "color": "#222222"},
                       {"id": "3", "name": "backup", "color": "#333333"}]
        # internal device records use the *write* (concise) shape + labels; GET converts to the detailed shape
        self.devices = [
            {"id": "101", "deviceName": "demo_rtr_one", "deviceSubtype": "router", "planId": 11, "siteId": 5,
             "deviceSampleRate": 1000, "sendingIps": ["192.0.2.1"], "deviceSnmpIp": "192.0.2.1",
             "deviceSnmpCommunity": "secret-community", "minimizeSnmp": False, "deviceBgpType": "none",
             "deviceDescription": "lab router one", "monitoringTemplateId": 3, "labels": [1, 2]},
            {"id": "102", "deviceName": "demo_rtr_two", "deviceSubtype": "router", "planId": 11,
             "deviceSampleRate": 512, "sendingIps": ["192.0.2.2"], "minimizeSnmp": False, "deviceBgpType": "none",
             "labels": []},
        ]
        self._next_id = 200
        self._next_label = 50
        self.httpd = None

    # -- helpers
    def detailed(self, d):
        """Concise -> detailed, the way GET returns it. Secrets (community, passphrases) are NOT returned."""
        plan = next((p for p in self.plans if p["id"] == str(d.get("planId"))), None)
        site = next((s for s in self.sites if s["id"] == str(d.get("siteId"))), None)
        out = {k: v for k, v in d.items() if k not in ("planId", "siteId", "labels", "deviceSampleRate",
                                                       "deviceSnmpCommunity", "deviceBgpPassword")}
        out["deviceSampleRate"] = str(d.get("deviceSampleRate", ""))
        out["deviceSnmpCommunity"] = ""
        out["plan"] = {"id": plan["id"], "name": plan["name"]} if plan else {}
        if site:
            out["site"] = {"id": site["id"], "siteName": site["title"]}
        out["labels"] = [{"id": l["id"], "name": l["name"]} for l in self.labels if int(l["id"]) in d.get("labels", [])]
        out["deviceType"] = "router"
        has_auth = bool(d.get("deviceSnmpCommunity") or d.get("deviceSnmpV3Conf") or d.get("flowSnmpCredentialName"))
        out["snmpEnabled"] = "true" if d.get("deviceSnmpIp") and has_auth else "false"
        out["deviceSnmpV3ConfEnabled"] = bool(d.get("deviceSnmpV3Conf"))
        if d.get("deviceSnmpV3Conf"):
            out["deviceSnmpV3Conf"] = {k: v for k, v in d["deviceSnmpV3Conf"].items() if "assphrase" not in k}
        return out

    @staticmethod
    def _bad(msg):
        return 400, {"code": 3, "message": msg, "details": []}

    def _validate(self, root, body):
        errs = schema_check.validate(root, body)
        return self._bad("; ".join(errs)) if errs else None

    # -- server plumbing
    def start(self, port=0):
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _handle(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n).decode() if n else ""
                body = json.loads(raw) if raw else None
                fake.log.append({"method": self.command, "path": self.path, "body": body,
                                 "headers": {k: v for k, v in self.headers.items()}})
                code, payload = fake.route(self.command, self.path, body, self.headers)
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                if code == 429:
                    self.send_header("Retry-After", "0")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _handle

        self.httpd = HTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.httpd.server_port}"

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()

    # -- routing
    def route(self, method, path, body, headers):
        if self.fail_429_next > 0:
            self.fail_429_next -= 1
            return 429, {"code": 8, "message": "rate limited"}
        if headers.get("X-CH-Auth-Email") != GOOD_EMAIL or headers.get("X-CH-Auth-API-Token") != GOOD_TOKEN:
            return 401, {"code": 16, "message": "Access Denied"}
        p = path.split("?")[0].rstrip("/")

        # ---- agents + credential vault (read-only lists used by the NMS pickers)
        if p == "/kagent/v202401/agents" and method == "GET":
            if self.agents_forbidden:
                return 403, {"code": 7, "message": "permission denied", "details": []}
            if self.agents_status:
                return self.agents_status, {"code": 5, "message": "simulated error", "details": []}
            return 200, {"agents": self.agents}
        m = re.fullmatch(r"/kagent/v202401/agents/([^/]+)/capabilities", p)
        if m and method == "GET":
            if self.caps_status:
                return self.caps_status, {"code": 7, "message": "permission denied", "details": []}
            return 200, {"capabilities": [dict(c) for c in self.agent_caps.get(m.group(1), [])]}
        if p == "/credential/v20261020alpha1/overviews" and method == "GET":
            if not self.credentials_new_api:
                return 404, {"code": 12, "message": "not implemented", "details": []}
            return 200, {"overviews": [dict(c) for c in self.credentials]}
        # ---- v6
        if p == "/plans/v202501alpha1" and method == "GET":
            return 200, {"plans": self.plans}
        if p == "/site/v202509/sites":
            if method == "GET":
                return 200, {"sites": self.sites, "invalidCount": 0}
            if method == "POST":
                err = self._validate("site.create", body)
                if err:
                    return err
                s = body["site"]
                if not s.get("title") or s.get("type") not in SITE_TYPES:
                    return self._bad("title and a valid type are required")
                self._next_id += 1
                s = dict(s, id=str(self._next_id))
                self.sites.append(s)
                return 200, {"site": s}
        if p == "/label/v202210/labels":
            if method == "GET":
                return 200, {"labels": self.labels, "invalidCount": 0}
            if method == "POST":
                err = self._validate("label.create", body)
                if err:
                    return err
                l = body["label"]
                if not l.get("name"):
                    return self._bad("name is required")
                self._next_label += 1
                l = dict(l, id=str(self._next_label))
                self.labels.append(l)
                return 200, {"label": l}

        parts = p.split("/")[1:]                       # ['device','v202504beta2','device', ...]
        if parts[:3] == ["device", "v202504beta2", "device"]:
            rest = parts[3:]
            if not rest and method == "GET":
                return 200, {"devices": [self.detailed(d) for d in self.devices], "invalidCount": 0}
            if not rest and method == "POST":
                err = self._validate("device.create", body)
                if err:
                    return err
                dev = body["device"]
                if any(x["deviceName"] == dev.get("deviceName") for x in self.devices):
                    return 409, {"code": 6, "message": "device name already exists", "details": []}
                self._next_id += 1
                rec = dict(dev, id=str(self._next_id), labels=[])
                self.devices.append(rec)
                return 200, {"device": self.detailed(rec)}
            if len(rest) == 1:
                d = next((x for x in self.devices if x["id"] == rest[0]), None)
                if not d:
                    return 404, {"code": 5, "message": "device not found", "details": []}
                if method == "GET":
                    return 200, {"device": self.detailed(d)}
                if method == "PUT":
                    err = self._validate("device.update", body)
                    if err:
                        return err
                    dev = body["device"]
                    labels = d.get("labels", [])
                    d.clear()                           # REPLACE the whole configuration
                    d.update(dev, id=rest[0], labels=labels)
                    return 200, {"device": self.detailed(d)}
            if len(rest) == 2 and rest[1] == "labels" and method == "PUT":
                d = next((x for x in self.devices if x["id"] == rest[0]), None)
                if not d:
                    return 404, {"code": 5, "message": "device not found", "details": []}
                err = self._validate("device.labels", body)
                if err:
                    return err
                labs = body["labels"]
                d["labels"] = [int(x["id"]) for x in labs]      # REPLACES the label set
                return 200, {"device": self.detailed(d)}
        return 404, {"code": 5, "message": f"no route {method} {path}", "details": []}
