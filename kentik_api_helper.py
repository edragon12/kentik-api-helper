"""
Kentik API Helper - a small local, Postman-style web app for the Kentik API.

Run:   py kentik_api_helper.py                         (Windows - opens your browser)
       py -m streamlit run kentik_api_helper.py        (alternative)
       python3 kentik_api_helper.py                    (Mac / Linux)

Uses only the newest published version of each Kentik v6 API (checked against github.com/kentik/api-schema-public):
  devices  /device/v202504beta2   sites  /site/v202509   labels  /label/v202210   plans  /plans/v202501alpha1
  agents   /kagent/v202401        credentials  /credential/v20261020alpha1
on https://grpc.api.kentik.com (US) or https://grpc.api.kentik.eu (EU).

Your Kentik email and API token are held in memory only (this browser session).
They are never written to disk or logged, and are only ever sent to Kentik's API hosts.
Every change (write) shows a preview and needs an explicit click.
v6 updates REPLACE the whole object, so every update here reads the current object, merges your
change into it, and sends the full merged object (the preview shows that merged body).

The top half of this file is plain Python (request building, validation, HTTP client)
so it can be tested without a browser. The Streamlit UI starts at "UI".
"""
from __future__ import annotations

import csv
import io
import ipaddress
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

APP_VERSION = "2.5.0"

# --- API versions (from github.com/kentik/api-schema-public) ---------------------------------
DEVICE_VERSION = "v202504beta2"     # newest device API (beta)
SITE_VERSION = "v202509"            # newest site API
LABEL_VERSION = "v202210"           # newest label API
PLAN_VERSION = "v202501alpha1"      # newest (only) plan API (alpha)
AGENT_VERSION = "v202401"           # kagent (Universal agent) API - to pick the NMS agent
CREDENTIAL_VERSION = "v20261020alpha1"   # credential vault: names + types only (newest, alpha)

DEVICES_PATH = f"/device/{DEVICE_VERSION}/device"
SITES_PATH = f"/site/{SITE_VERSION}/sites"
LABELS_PATH = f"/label/{LABEL_VERSION}/labels"
PLANS_PATH = f"/plans/{PLAN_VERSION}"
AGENTS_PATH = f"/kagent/{AGENT_VERSION}/agents"
AGENT_CAPABILITIES_PATH = AGENTS_PATH + "/{agent_id}/capabilities"   # per agent: {"capabilities": [{"name", "enabled", ...}]}
CREDENTIALS_PATH = f"/credential/{CREDENTIAL_VERSION}/overviews"

V6_HOSTS = {"US": "https://grpc.api.kentik.com", "EU": "https://grpc.api.kentik.eu"}
# Optional override of the host root (a proxy, or local testing).
BASE_URL_ENV = "KENTIK_API_BASE_URL"

DEFAULT_LABEL_COLOR = "#5340A5"

# Device subtypes from the Kentik KB ("Supported Device Types", Router category).
ROUTER_SUBTYPES = [
    "router", "advanced_sflow", "cisco_asa", "cisco_asa_syslog", "cisco_nbar",
    "cisco_nvzflow", "cisco_sdwan_xe", "cisco_zone_based_firewall",
    "fortinet_fortigate", "ios_xr", "istio", "juniper_ddos", "meraki", "mpls",
    "nokialayer2", "paloalto", "paloalto_prismasdwan", "pfe_syslog",
    "sflow_tunnel", "silverpeak", "syslog", "versa", "viptela",
    "vmware_velocloud", "vmware_vsphere", "vxlan",
]
# v202509 SiteType enum (SITE_TYPE_UNSPECIFIED is invalid)
SITE_TYPES = ["SITE_TYPE_DATA_CENTER", "SITE_TYPE_CLOUD", "SITE_TYPE_BRANCH",
              "SITE_TYPE_CONNECTIVITY", "SITE_TYPE_CUSTOMER", "SITE_TYPE_OTHER"]

# Fields of the v6 DeviceConcise message (what create/update accept). Source: device.swagger.json
DEVICE_WRITE_FIELDS = [
    "id", "deviceName", "deviceSubtype", "cdnAttr", "deviceDescription", "sendingIps", "deviceSampleRate",
    "planId", "siteId", "minimizeSnmp", "deviceSnmpIp", "deviceSnmpCommunity", "deviceSnmpV3Conf",
    "deviceBgpType", "deviceBgpNeighborIp", "deviceBgpNeighborIp6", "deviceBgpNeighborAsn",
    "deviceBgpPassword", "useBgpDeviceId", "deviceBgpFlowspec", "nms", "deviceBgpCredentialName",
    "flowSnmpCredentialName", "monitoringTemplateId", "deviceAlert",
]

MONITORING_TEMPLATE_HELP = (
    "Optional. The numeric ID of a Kentik NMS monitoring template (what the portal shows as 'Monitoring "
    "Template'). Kentik's API cannot list templates, so find the ID in the portal: Network Monitoring System > "
    "Devices > Manage > Monitoring Templates. Leave blank to use the default - new devices automatically get the "
    "'Everything' template."
)

SECRET_KEY_RE = re.compile(r"(community|passphrase|password|token|secret|public_?key|private_?key)", re.I)
MASK = "********"

DEVICE_CSV_COLUMNS = [
    "device_name", "device_subtype", "sending_ips", "device_sample_rate",
    "plan", "site", "device_description", "device_snmp_ip",
    "device_snmp_community", "minimize_snmp", "monitoring_template_id",
    # NMS (Network Monitoring System) - leave all blank for a classic flow device
    "nms_agent_id", "nms_ip_address", "nms_snmp_credential", "nms_snmp_port", "nms_snmp_timeout",
    "nms_st_credential", "nms_st_port", "nms_st_timeout", "nms_st_secure",
    "flow_snmp_credential_name",
]


def _csv_template(rows: List[dict]) -> str:
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=DEVICE_CSV_COLUMNS, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return out.getvalue()


DEVICE_CSV_TEMPLATE = _csv_template([
    {"device_name": "example_edge_rtr_01", "device_subtype": "router", "sending_ips": "192.0.2.11",
     "device_sample_rate": "1000", "device_description": "Flow device with classic SNMP",
     "device_snmp_ip": "192.0.2.11", "device_snmp_community": "public", "minimize_snmp": "false"},
    {"device_name": "example_nms_rtr_02", "device_subtype": "router", "sending_ips": "192.0.2.12;192.0.2.13",
     "device_sample_rate": "1000", "device_description": "Flow + NMS (SNMP via a Universal agent)",
     "device_snmp_ip": "192.0.2.12", "device_snmp_community": "public",
     "monitoring_template_id": "12345", "nms_agent_id": "AGENT-ID-FROM-PORTAL", "nms_ip_address": "192.0.2.12",
     "nms_snmp_credential": "my_snmp_credential"},
])
LABELS_CSV_TEMPLATE = (
    "device_name,labels\n"
    "example_edge_rtr_01,edge;datacenter\n"
    "example_edge_rtr_02,edge;backup\n"
)


# --------------------------------------------------------------------------- #
# Requests, results, masking
# --------------------------------------------------------------------------- #
@dataclass
class ApiRequest:
    method: str
    path: str                      # relative to the API base, e.g. "/device/v202504beta2/device"
    body: Optional[dict] = None
    note: str = ""                 # human description shown in the preview

    def url(self, base: str) -> str:
        return base.rstrip("/") + self.path


@dataclass
class ApiResult:
    ok: bool
    status: Optional[int] = None
    data: Any = None
    text: str = ""
    error: str = ""
    elapsed: float = 0.0
    attempts: int = 1


def mask_secrets(obj: Any) -> Any:
    """Return a deep copy with secret-looking values replaced by ********."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if SECRET_KEY_RE.search(str(k)) and v not in (None, "", [], {}):
                out[k] = MASK
            else:
                out[k] = mask_secrets(v)
        return out
    if isinstance(obj, list):
        return [mask_secrets(v) for v in obj]
    return obj


def preview_dict(req: ApiRequest, base: str, email: str) -> dict:
    """What will be sent. The token is always hidden; body secrets are masked."""
    d: Dict[str, Any] = {
        "method": req.method,
        "url": req.url(base),
        "headers": {
            "X-CH-Auth-Email": email or "<your email>",
            "X-CH-Auth-API-Token": MASK,
            "Content-Type": "application/json",
        },
    }
    if req.body is not None:
        d["body"] = mask_secrets(req.body)
    return d


def hint_for_status(status: Optional[int]) -> str:
    return {
        400: "Bad request - the API did not like a field. Read the message above.",
        401: "401 = authentication failed. Check the email, the API token, and that the region (US/EU) matches your portal.",
        403: "403 = this user is not allowed to do that. Writes need an Admin-level Kentik user (Member users are read-only).",
        404: "404 = not found. Check the ID or path.",
        409: "409 = conflict - something with that name/IP probably already exists.",
        422: "422 = a field value was rejected. Read the message above.",
        429: "429 = rate limited. The helper retries automatically; try again in a minute.",
    }.get(status or 0, "")


def extract_error(data: Any, text: str) -> str:
    if isinstance(data, dict):
        for key in ("message", "error", "errors", "detail", "msg"):
            if data.get(key):
                v = data[key]
                return v if isinstance(v, str) else json.dumps(v)
    if text:
        return text.strip()[:500]
    return ""


class KentikClient:
    """Tiny HTTP client. Holds credentials in memory only."""

    def __init__(self, email: str, token: str, base_url: str,
                 session: Optional[requests.Session] = None,
                 max_retries: int = 4, sleep: Callable[[float], None] = time.sleep,
                 timeout: float = 30.0):
        self.email = email
        self._token = token
        self.base_url = base_url.rstrip("/")                       # v6 host root
        self.session = session or requests.Session()
        self.max_retries = max_retries
        self._sleep = sleep
        self.timeout = timeout

    def _redact(self, s: str) -> str:
        return s.replace(self._token, MASK) if self._token else s

    def send(self, req: ApiRequest) -> ApiResult:
        if "://" in req.path or req.path.startswith("//") or not req.path.startswith("/"):
            return ApiResult(False, error="Path must start with / and be relative to the API base URL.")
        headers = {
            "X-CH-Auth-Email": self.email,
            "X-CH-Auth-API-Token": self._token,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"kentik-api-helper/{APP_VERSION}",
        }
        url = req.url(self.base_url)
        t0 = time.time()
        attempt = 0
        while True:
            attempt += 1
            try:
                resp = self.session.request(
                    req.method.upper(), url, headers=headers,
                    data=json.dumps(req.body) if req.body is not None else None,
                    timeout=self.timeout)
            except requests.RequestException as e:  # never include headers/token
                return ApiResult(False, error=self._redact(f"{type(e).__name__}: {e}"),
                                 elapsed=time.time() - t0, attempts=attempt)
            if resp.status_code == 429 and attempt <= self.max_retries:
                try:
                    wait = float(resp.headers.get("Retry-After", ""))
                except ValueError:
                    wait = min(2 ** attempt, 30)
                self._sleep(min(max(wait, 0.0), 60.0))
                continue
            break
        text = resp.text or ""
        try:
            data = resp.json() if text.strip() else None
        except ValueError:
            data = None
        ok = 200 <= resp.status_code < 300
        return ApiResult(ok, resp.status_code, data, self._redact(text),
                         "" if ok else self._redact(extract_error(data, text)),
                         time.time() - t0, attempt)


def unwrap(data: Any, key: str) -> list:
    """v6 list endpoints return {"devices": [...]} / {"sites": [...]} / {"plans": [...]} / {"labels": [...]}."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        v = data.get(key)
        if isinstance(v, list):
            return v
    return []


def unwrap_one(data: Any, key: str) -> dict:
    """v6 single-object responses look like {"device": {...}} / {"site": {...}} / {"label": {...}}."""
    if isinstance(data, dict):
        v = data.get(key)
        if isinstance(v, dict):
            return v
        return data
    return {}


READ_REQUESTS = {
    "devices": ApiRequest("GET", DEVICES_PATH),
    "plans": ApiRequest("GET", PLANS_PATH),
    "sites": ApiRequest("GET", SITES_PATH),
    "labels": ApiRequest("GET", LABELS_PATH),
    "agents": ApiRequest("GET", AGENTS_PATH),               # Universal agents (NMS agent picker)
    "credentials": ApiRequest("GET", CREDENTIALS_PATH),     # credential names + types (NMS credential picker)
}
LIST_KEYS = {"devices": "devices", "plans": "plans", "sites": "sites", "labels": "labels",
             "agents": "agents", "credentials": "overviews"}


def get_device_request(device_id: Any) -> ApiRequest:
    return ApiRequest("GET", f"{DEVICES_PATH}/{device_id}")


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #
def parse_ips(text: str) -> List[str]:
    return [p for p in re.split(r"[\s,;]+", text or "") if p]


def is_ip(s: str) -> bool:
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


DEVICE_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


def device_name_warnings(name: str) -> List[str]:
    w = []
    if not (4 <= len(name) <= 60):
        w.append("Kentik docs: device names are 4-60 characters.")
    if not DEVICE_NAME_RE.match(name or ""):
        w.append("Kentik docs: valid characters are letters, numbers and underscores "
                 "(hyphens/spaces may be rejected by the API).")
    return w


def parse_template_id(value: Any) -> Tuple[Optional[int], Optional[str]]:
    """Optional monitoring template ID. Returns (id or None, error or None)."""
    s = str(value if value is not None else "").strip()
    if not s:
        return None, None
    if not re.fullmatch(r"\d+", s) or int(s) < 1:
        return None, "Monitoring template ID must be a positive whole number (or blank)."
    return int(s), None


def to_int_or_none(v: Any) -> Optional[int]:
    try:
        return int(str(v))
    except (TypeError, ValueError):
        return None


# ---- NMS (Kentik Network Monitoring System) block ------------------------------------------------ #
def parse_duration(value: Any) -> Tuple[Optional[str], Optional[str]]:
    """Protobuf Duration as JSON is '<seconds>s', e.g. '2s' or '1.5s'. A bare number means seconds."""
    s = str(value if value is not None else "").strip().lower()
    if not s:
        return None, None
    if re.fullmatch(r"\d+(\.\d{1,9})?", s):
        s += "s"
    if not re.fullmatch(r"\d+(\.\d{1,9})?s", s):
        return None, f"Timeout '{value}' must look like 2s or 30s."
    return s, None


def _port(value: Any, label: str) -> Tuple[Optional[int], Optional[str]]:
    s = str(value if value is not None else "").strip()
    if not s:
        return None, None
    if not re.fullmatch(r"\d+", s) or not 1 <= int(s) <= 65535:
        return None, f"{label} port must be a number from 1 to 65535."
    return int(s), None


def build_nms_config(agent_id: Any = "", ip_address: str = "", snmp_credential: str = "", snmp_port: Any = "",
                     snmp_timeout: Any = "", st_credential: str = "", st_port: Any = "", st_timeout: Any = "",
                     st_secure: bool = False) -> Tuple[Optional[dict], List[str]]:
    """The `nms` block of a v6 device (DeviceNmsConfig): {agentId, ipAddress, snmp:{credentialName, port, timeout},
    st:{credentialName, port, timeout, secure}}.  Returns (None, []) when nothing was filled in.
    No `snmp` block = a ping-only NMS device (per the swagger)."""
    agent_id = str(agent_id or "").strip()
    ip_address = (ip_address or "").strip()
    snmp_credential, st_credential = (snmp_credential or "").strip(), (st_credential or "").strip()
    anything = any([agent_id, ip_address, snmp_credential, str(snmp_port or "").strip(), str(snmp_timeout or "").strip(),
                    st_credential, str(st_port or "").strip(), str(st_timeout or "").strip(), st_secure])
    if not anything:
        return None, []
    errors: List[str] = []
    if not agent_id:
        errors.append("NMS: an agent is required (the Universal agent that will poll the device).")
    if not ip_address:
        errors.append("NMS: the device IP address the agent should poll is required.")
    elif not is_ip(ip_address):
        errors.append(f"NMS: '{ip_address}' is not a valid IP address.")
    nms: Dict[str, Any] = {}
    if agent_id:
        nms["agentId"] = agent_id
    if ip_address:
        nms["ipAddress"] = ip_address
    sp, spe = _port(snmp_port, "NMS SNMP")
    stp, stpe = _port(st_port, "NMS streaming telemetry")
    sto, stoe = parse_duration(snmp_timeout)
    sto2, sto2e = parse_duration(st_timeout)
    errors += [e for e in (spe, stpe, stoe, sto2e) if e]
    if snmp_credential or sp or sto:
        if not snmp_credential:
            errors.append("NMS: an SNMP credential name is required when an SNMP port or timeout is set.")
        snmp: Dict[str, Any] = {"credentialName": snmp_credential}
        if sp:
            snmp["port"] = sp
        if sto:
            snmp["timeout"] = sto
        nms["snmp"] = snmp
    if st_credential or stp or sto2 or st_secure:
        if not st_credential:
            errors.append("NMS: a streaming-telemetry credential name is required when its port, timeout or secure is set.")
        st_cfg: Dict[str, Any] = {"credentialName": st_credential}
        if stp:
            st_cfg["port"] = stp
        if sto2:
            st_cfg["timeout"] = sto2
        if st_secure:
            st_cfg["secure"] = True
        nms["st"] = st_cfg
    if errors:
        return None, errors
    return nms, []


def _prune(v: Any) -> Any:
    """Drop empty strings / zeros / empty containers recursively (GET returns zero-values for unset fields)."""
    if isinstance(v, dict):
        out = {k: _prune(x) for k, x in v.items()}
        return {k: x for k, x in out.items() if x not in (None, "", 0, [], {}, "0")}
    if isinstance(v, list):
        return [_prune(x) for x in v]
    return v


SNMP_CRED_TYPES = ("SNMP_V1", "SNMP_V2C", "SNMP_V3")


def credential_options(items: List[dict], snmp_only: bool = True) -> List[str]:
    """Credential names for a dropdown. Only the name and type are ever read from the API response."""
    names = []
    for c in items:
        t = str(c.get("type", "")).upper()
        if snmp_only and t and not any(x in t for x in SNMP_CRED_TYPES):
            continue
        if c.get("name"):
            names.append(str(c["name"]))
    return sorted(set(names), key=str.lower)


def fetch_credentials(client: "KentikClient") -> dict:
    """Credential names + types for the NMS picker, from the newest credential API (names-only listing).
    If it fails, the picker is empty and the user types the credential name."""
    res = client.send(READ_REQUESTS["credentials"])
    if res.ok:
        items = [{"name": o.get("name"), "type": o.get("type")} for o in unwrap(res.data, "overviews")]
        return {"items": items, "ok": True, "error": "", "status": res.status,
                "raw": res.data if res.data is not None else (res.text or "")}
    return {"items": [], "ok": False, "error": res.error, "status": res.status,
            "raw": res.data if res.data is not None else (res.text or "")}


def _text(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


def _sub(d: Any, *keys: str) -> Any:
    """Nested dict lookup that tolerates missing levels and non-dicts."""
    cur = d
    for k in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


AGENT_LIST_SCOPE_HINT = ("Listing Universal agents needs the \"ua-admin:read\" API permission (kagent v202401 ListAgents). "
                         "Member-level users can view agents in the portal, but if this call is refused, use an Admin-level "
                         "API user, or type the agent ID below.")


def fetch_agents(client: "KentikClient") -> dict:
    """All Universal agents (GET /kagent/v202401/agents - no pagination in the schema, no filters sent),
    plus each agent's capabilities (GET /kagent/v202401/agents/{id}/capabilities, best effort)."""
    res = client.send(READ_REQUESTS["agents"])
    entry: Dict[str, Any] = {"items": [], "ok": res.ok, "error": res.error, "status": res.status,
                             "raw": res.data if res.data is not None else (res.text or ""), "caps_status": None}
    if not res.ok:
        return entry
    agents = [dict(a) for a in parse_agents_response(res.data)]
    cap_fail = None
    for a in agents:
        aid = agent_id_of(a)
        if not aid or agent_capabilities(a):
            continue
        caps, st_ = fetch_agent_capabilities(client, aid)
        if caps:
            a["_capabilities"] = caps
        elif st_ is not None and not (200 <= st_ < 300):
            cap_fail = st_
    entry["items"] = agents
    entry["caps_status"] = cap_fail
    return entry


def agent_id_of(a: dict) -> str:
    v = a.get("id") if isinstance(a, dict) else None
    return str(v).strip() if v not in (None, "") else ""


def agent_display_name(a: dict) -> Tuple[str, str]:
    """Display name for a Universal agent and where it came from.
    kagent v202401 Agent has no alias field; the portal's Name is config.name ("User-friendly name of the agent")
    and, when that was never set, the portal falls back to the host name (install.hostMetadata.hostname)."""
    for source, value in (
        ("alias", a.get("alias")),
        ("alias", _sub(a, "config", "alias")),
        ("name", _sub(a, "config", "name")),
        ("name", a.get("name")),
        ("host name", _sub(a, "install", "hostMetadata", "hostname")),
        ("host name", _sub(a, "install", "host_metadata", "hostname")),
        ("host name", a.get("hostname")),
        ("host name", a.get("hostName")),
    ):
        if _text(value):
            return _text(value), source
    aid = agent_id_of(a)
    return (f"agent {aid}" if aid else "(unnamed)"), "id"


def agent_status(a: dict) -> str:
    """Portal-style status: Up / Down, from Agent.running ("actively sending heartbeats")."""
    r = a.get("running")
    if r is True:
        return "Up"
    if r is False:
        return "Down"
    return "status unknown"


def _capability_names(v: Any) -> List[str]:
    out: List[str] = []
    if isinstance(v, list):
        for c in v:
            if isinstance(c, str) and c.strip():
                out.append(c.strip())
            elif isinstance(c, dict):
                n = _text(c.get("name")) or _text(_sub(c, "capability", "name"))
                if n:
                    out.append(n)
    return out


def agent_capabilities(a: dict) -> List[str]:
    """Capability names if the agent object carries them (the list call normally doesn't - see
    fetch_agent_capabilities). Checks the enriched `_capabilities` key and any nested state."""
    out: List[str] = []
    for v in (a.get("_capabilities"), a.get("capabilities"),
              _sub(a, "currentState", "capabilities"), _sub(a, "desiredState", "capabilities")):
        for n in _capability_names(v):
            if n not in out:
                out.append(n)
    return out


def fetch_agent_capabilities(client: "KentikClient", agent_id: str) -> Tuple[List[str], Optional[int]]:
    res = client.send(ApiRequest("GET", AGENT_CAPABILITIES_PATH.format(agent_id=agent_id)))
    if not res.ok:
        return [], res.status
    return _capability_names(unwrap(res.data, "capabilities")), res.status


def nms_capable(caps: List[str]) -> bool:
    return any(re.search(r"nms|snmp", c, re.I) for c in caps)


def _caps_short(caps: List[str], limit: int = 3) -> str:
    if not caps:
        return ""
    shown = ", ".join(caps[:limit])
    return shown + (f", +{len(caps) - limit} more" if len(caps) > limit else "")


def agent_options(agents: List[dict]) -> Dict[str, str]:
    """{'name  [Up]  ID 6094  -  caps' : id} for EVERY agent (no filtering), Up + NMS/SNMP-capable first."""
    rows = []
    for a in agents:
        if not isinstance(a, dict):
            continue
        aid = agent_id_of(a)
        if not aid:
            continue                      # nothing to put in nms.agentId
        name, _src = agent_display_name(a)
        status = agent_status(a)
        caps = agent_capabilities(a)
        label = f"{name}  [{status}]  ID {aid}"
        short = _caps_short(caps)
        if short:
            label += f"  -  {short}"
        rows.append(((status != "Up", not nms_capable(caps), name.lower(), aid), label, aid))
    rows.sort(key=lambda r: r[0])
    out: Dict[str, str] = {}
    for _k, label, aid in rows:
        base, n = label, 2
        while label in out:               # identical labels must not hide an agent
            label = f"{base}  #{n}"
            n += 1
        out[label] = aid
    return out


def parse_agents_response(data: Any) -> List[dict]:
    """Agents from GET /kagent/v202401/agents ({"agents": [...]}). Also tolerates a bare list or a
    snake_case wrapper; never drops an agent because of its status or capabilities."""
    if isinstance(data, list):
        return [a for a in data if isinstance(a, dict)]
    if isinstance(data, dict):
        for key in ("agents", "items", "results"):
            v = data.get(key)
            if isinstance(v, list):
                return [a for a in v if isinstance(a, dict)]
    return []


def snmp_nms_report(dev: dict) -> Tuple[List[dict], List[str]]:
    """Facts + plain-English findings about a device's SNMP / NMS state, from a GET response (DeviceDetailed)."""
    nms = dev.get("nms") or {}
    snmp = nms.get("snmp") or {}
    facts = [
        ("deviceSnmpIp (classic SNMP target)", dev.get("deviceSnmpIp") or "(empty)"),
        ("deviceSnmpCommunity", "(Kentik never returns the stored community, so empty here is normal)"),
        ("deviceSnmpV3ConfEnabled", dev.get("deviceSnmpV3ConfEnabled")),
        ("minimizeSnmp", dev.get("minimizeSnmp")),
        ("snmpEnabled", dev.get("snmpEnabled") or "(empty)"),
        ("snmpDisabledReason", " ".join(x for x in (dev.get("snmpDisabledReason"), dev.get("snmpDisabledReasonOther")) if x) or "(none)"),
        ("flowSnmpCredentialName", dev.get("flowSnmpCredentialName") or "(none)"),
        ("nms.agentId", nms.get("agentId") or "(no nms block)"),
        ("nms.ipAddress", nms.get("ipAddress") or "(none)"),
        ("nms.snmp.credentialName", snmp.get("credentialName") or "(none)"),
        ("nms.snmp.port / timeout", f"{snmp.get('port') or 161} / {snmp.get('timeout') or '2s'}" if snmp else "(none)"),
        ("nms.st (streaming telemetry)", json.dumps(nms.get("st")) if nms.get("st") else "(none)"),
        ("monitoringTemplateId", dev.get("monitoringTemplateId") or "(none)"),
    ]
    notes: List[str] = []
    if not dev.get("deviceSnmpIp") and not nms:
        notes.append("This is a flow-only device: no SNMP IP and no NMS block. That is exactly what Kentik shows as 'no SNMP info'. "
                     "Use Update a device to add SNMP and/or NMS.")
    elif not dev.get("deviceSnmpIp"):
        notes.append("No classic SNMP IP is set (device settings > SNMP polling will be empty). NMS polling is configured separately.")
    if dev.get("deviceSnmpIp") and str(dev.get("snmpEnabled", "")).lower() in ("false", "0", "no"):
        notes.append("A SNMP IP is set but Kentik reports SNMP as disabled" +
                     (f" ({dev.get('snmpDisabledReason')})" if dev.get("snmpDisabledReason") else "") +
                     ". The community may be missing/wrong - re-enter it with Update a device.")
    if not nms:
        notes.append("There is no `nms` block, so this device is NOT in Network Monitoring System > Devices and no monitoring "
                     "template applies. Add an agent + SNMP credential in Update a device to enable NMS polling.")
    elif not snmp:
        notes.append("The `nms` block has no `snmp` section, so NMS treats this as a ping-only device (no SNMP metrics).")
    return [{"field": k, "value": str(v)} for k, v in facts], notes


# --------------------------------------------------------------------------- #
# Request builders (pure functions - these are what the tests check)
# All v6 bodies use the camelCase field names from the Kentik swagger files.
# --------------------------------------------------------------------------- #
def snmp_v3_conf(user: str, auth_proto: str, auth_pass: str,
                 priv_proto: str, priv_pass: str) -> dict:
    return {
        "username": user,
        "authenticationProtocol": auth_proto,
        "authenticationPassphrase": auth_pass,
        "privacyProtocol": priv_proto,
        "privacyPassphrase": priv_pass,
    }


def validate_snmp_v3(conf: dict) -> List[str]:
    e = []
    ap, pp = conf.get("authenticationProtocol", "NoAuth"), conf.get("privacyProtocol", "NoPriv")
    if (ap in ("MD5", "SHA") or pp in ("DES", "AES-128")) and not conf.get("username"):
        e.append("SNMPv3: UserName is required when authentication or privacy is used.")
    if ap in ("MD5", "SHA") and not conf.get("authenticationPassphrase"):
        e.append("SNMPv3: Authentication passphrase is required for MD5/SHA.")
    if pp in ("DES", "AES-128") and not conf.get("privacyPassphrase"):
        e.append("SNMPv3: Privacy passphrase is required for DES/AES-128.")
    return e


def build_device_create(*, name: str, subtype: str, sending_ips: List[str], sample_rate: Any,
                        plan_id: Any, site_id: Any = None, description: str = "",
                        snmp_ip: str = "", snmp_community: str = "",
                        snmp_v3: Optional[dict] = None, minimize_snmp: bool = False,
                        bgp_type: str = "none", bgp_neighbor_ip: str = "",
                        bgp_neighbor_ip6: str = "", bgp_neighbor_asn: str = "",
                        bgp_password: str = "", use_bgp_device_id: Any = None,
                        monitoring_template_id: Any = None, nms: Optional[dict] = None,
                        flow_snmp_credential: str = ""
                        ) -> Tuple[Optional[ApiRequest], List[str], List[str]]:
    """POST /device/v202504beta2/device  {"device": {...camelCase...}}.  Returns (request or None, errors, warnings).

    Classic SNMP (shown in the device's settings) = deviceSnmpIp + deviceSnmpCommunity | deviceSnmpV3Conf [+ minimizeSnmp].
    NMS (Network Monitoring System, SNMP via a Universal agent) = the separate `nms` block (see build_nms_config)."""
    errors: List[str] = []
    warnings: List[str] = device_name_warnings(name) if name else []
    if not name:
        errors.append("Device name is required.")
    if not subtype:
        errors.append("Device subtype is required.")
    if plan_id in (None, ""):
        errors.append("Plan is required (pick one from the Plans list).")
    try:
        sr = int(sample_rate)
        if sr < 1:
            raise ValueError
    except (TypeError, ValueError):
        errors.append("Sample rate must be a whole number >= 1.")
        sr = None
    if not sending_ips:
        errors.append("At least one sending IP is required.")
    for ip in sending_ips:
        if not is_ip(ip):
            errors.append(f"'{ip}' is not a valid IP address.")
    if description and len(description) > 128:
        errors.append("Description is max 128 characters.")
    if snmp_ip and not is_ip(snmp_ip):
        errors.append(f"SNMP IP '{snmp_ip}' is not a valid IP address.")
    if snmp_v3:
        errors += validate_snmp_v3(snmp_v3)
    if bgp_type == "device":
        if not bgp_neighbor_asn:
            errors.append("BGP: neighbor ASN is required when type is 'device'.")
        if not (bgp_neighbor_ip or bgp_neighbor_ip6):
            errors.append("BGP: a neighbor IPv4 or IPv6 address is required when type is 'device'.")
    if bgp_type == "other_device" and use_bgp_device_id in (None, ""):
        errors.append("BGP: pick the device whose BGP table to share.")
    tmpl, terr = parse_template_id(monitoring_template_id)
    if terr:
        errors.append(terr)
    has_snmp = bool(snmp_community or snmp_v3 or flow_snmp_credential)
    if has_snmp and not snmp_ip and sending_ips and is_ip(sending_ips[0]) and not errors:
        snmp_ip = sending_ips[0]
        warnings.append(f"SNMP IP was blank, so the first sending IP ({snmp_ip}) is used as the SNMP IP "
                        "(Kentik needs an SNMP IP to poll).")
    if snmp_ip and not has_snmp:
        warnings.append("An SNMP IP is set but there is no community, SNMPv3 login or credential, so Kentik has nothing "
                        "to authenticate with.")
    if not snmp_ip and not has_snmp and not nms:
        warnings.append("No SNMP settings and no NMS block: this device will be flow-only (no SNMP info in the device "
                        "settings and not listed under Network Monitoring System > Devices).")
    if nms and not nms.get("snmp"):
        warnings.append("The NMS block has no SNMP credential, so NMS will only ping this device.")
    if tmpl is not None and not nms:
        warnings.append("A monitoring template belongs to NMS monitoring; without an NMS block (agent + SNMP credential) "
                        "it probably has no effect.")
    if errors:
        return None, errors, warnings

    dev: Dict[str, Any] = {
        "deviceName": name,
        "deviceSubtype": subtype,
        "sendingIps": list(sending_ips),
        "deviceSampleRate": sr,
        "planId": int(plan_id),
        "minimizeSnmp": bool(minimize_snmp),
        "deviceBgpType": bgp_type,
    }
    if site_id not in (None, ""):
        dev["siteId"] = int(site_id)
    if description:
        dev["deviceDescription"] = description
    if snmp_ip:
        dev["deviceSnmpIp"] = snmp_ip
    if snmp_v3:
        dev["deviceSnmpV3Conf"] = snmp_v3
    elif snmp_community:
        dev["deviceSnmpCommunity"] = snmp_community
    if bgp_type == "device":
        dev["deviceBgpNeighborAsn"] = str(bgp_neighbor_asn)
        if bgp_neighbor_ip:
            dev["deviceBgpNeighborIp"] = bgp_neighbor_ip
        if bgp_neighbor_ip6:
            dev["deviceBgpNeighborIp6"] = bgp_neighbor_ip6
        if bgp_password:
            dev["deviceBgpPassword"] = bgp_password
    if bgp_type == "other_device":
        dev["useBgpDeviceId"] = str(use_bgp_device_id)
    if flow_snmp_credential:
        dev["flowSnmpCredentialName"] = flow_snmp_credential.strip()
    if nms:
        dev["nms"] = nms
    if tmpl is not None:
        dev["monitoringTemplateId"] = tmpl
    return ApiRequest("POST", DEVICES_PATH, {"device": dev}, f"Add device {name}"), [], warnings


# ---- "Add test F5 (simulator)" - a device for the f5sim fake BIG-IP ------------------------------- #
# Kentik's v6 device schema types deviceSubtype as a free string (no enum), and the KB device-type list this app
# uses (ROUTER_SUBTYPES) has no F5 / ADC / load-balancer subtype, so the closest fit is the generic "router".
# NMS identifies the device as an F5 from its SNMP sysObjectID (Kentik snmp-profiles f5.yml), not from this field.
TEST_F5_NAME = "bigip_lab_01"
TEST_F5_SUBTYPE = "router"
TEST_F5_COMMUNITY = "kentiklab"
TEST_F5_SAMPLE_RATE = 1000
TEST_F5_DESCRIPTION = "Test F5 BIG-IP i10800 (f5sim SNMP simulator) - lab only"
TEST_F5_CREDENTIAL_HELP = (
    "NMS polls with a credential from your Kentik Credentials Vault, not with the community typed here. "
    "You need an SNMP v2c credential whose community is 'kentiklab' (create it in the portal under "
    "Settings > Credentials Vault if you don't have one), or pick another v2c credential and start f5sim with "
    "the same community (--community <it>)."
)


def detect_local_ipv4() -> str:
    """Best guess at this computer's LAN IPv4 (where f5sim usually runs). UDP connect sends no packets."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        ip = s.getsockname()[0]
        return ip if is_ip(ip) and not ip.startswith("0.") else ""
    except OSError:
        return ""
    finally:
        s.close()


def build_test_f5_device(*, sim_ip: str, plan_id: Any, agent_id: Any, snmp_credential: str,
                         name: str = TEST_F5_NAME, sample_rate: Any = TEST_F5_SAMPLE_RATE,
                         community: str = TEST_F5_COMMUNITY, site_id: Any = None,
                         snmp_port: Any = "", snmp_timeout: Any = "", monitoring_template_id: Any = None,
                         ) -> Tuple[Optional[ApiRequest], List[str], List[str]]:
    """POST a device for the f5sim fake BIG-IP: classic SNMP v2c (deviceSnmpIp = sim IP, community) plus the
    NMS block (agent, ipAddress = sim IP, SNMP credential). minimizeSnmp is false. Returns (request, errors, warnings)."""
    sim_ip = (sim_ip or "").strip()
    errors: List[str] = []
    if not sim_ip:
        errors.append("Enter the simulator's IP address (the computer running f5sim).")
    elif not is_ip(sim_ip):
        errors.append(f"Simulator IP '{sim_ip}' is not a valid IP address.")
    if not str(agent_id or "").strip():
        errors.append("NMS: choose the Universal agent that will poll the simulator (it must be able to reach the sim IP).")
    if not (snmp_credential or "").strip():
        errors.append("NMS: choose an SNMP v2c credential from the Credentials Vault (community 'kentiklab'). "
                      "Without one NMS would only ping the simulator.")
    if not (community or "").strip():
        errors.append("Enter the SNMP community the simulator answers to (default kentiklab).")
    nms, nms_errs = build_nms_config(agent_id, sim_ip if is_ip(sim_ip) else "", snmp_credential, snmp_port, snmp_timeout)
    if errors:
        return None, errors, []
    if nms_errs:
        return None, nms_errs, []
    req, errs, warns = build_device_create(
        name=(name or "").strip(), subtype=TEST_F5_SUBTYPE, sending_ips=[sim_ip], sample_rate=sample_rate,
        plan_id=plan_id, site_id=site_id, description=TEST_F5_DESCRIPTION, snmp_ip=sim_ip,
        snmp_community=community.strip(), minimize_snmp=False, monitoring_template_id=monitoring_template_id,
        nms=nms)
    if req is not None:
        req.note = f"Add test F5 (simulator) {req.body['device']['deviceName']}"
        warns = list(warns) + ["f5sim does not send flow; the sending IP is only there because Kentik requires one. "
                               "Expect SNMP/NMS data, not flow, for this device."]
        port = (nms or {}).get("snmp", {}).get("port")
        if port and port != 161:
            warns.append(f"NMS will poll UDP {port}. Classic (flow) SNMP polling always uses 161, so it will only "
                         "work if the simulator also listens on 161.")
    return req, errs, warns


def build_site_create(title: str, lat: Any, lon: Any, site_type: str = "SITE_TYPE_OTHER",
                      address: str = "", city: str = "", country: str = "",
                      region: str = "", postal_code: str = "") -> Tuple[Optional[ApiRequest], List[str]]:
    """POST /site/v202509/sites  {"site": {title, lat, lon, type, postalAddress?}}.
    The swagger marks title and type as required; postalAddress (if given) needs address, city and country."""
    errors = []
    title = (title or "").strip()
    if not title:
        errors.append("Site name is required.")
    if site_type not in SITE_TYPES:
        errors.append("Pick a site type.")
    try:
        lat_f = float(lat)
        if not -90 <= lat_f <= 90:
            raise ValueError
    except (TypeError, ValueError):
        errors.append("Latitude must be a number between -90 and 90.")
    try:
        lon_f = float(lon)
        if not -180 <= lon_f <= 180:
            raise ValueError
    except (TypeError, ValueError):
        errors.append("Longitude must be a number between -180 and 180.")
    addr_parts = [address.strip(), city.strip(), country.strip()]
    if any(addr_parts) and not all(addr_parts):
        errors.append("Postal address needs street address, city and country (or leave all three blank).")
    if errors:
        return None, errors
    site: Dict[str, Any] = {"title": title, "lat": lat_f, "lon": lon_f, "type": site_type}
    if all(addr_parts):
        pa = {"address": addr_parts[0], "city": addr_parts[1], "country": addr_parts[2]}
        if region.strip():
            pa["region"] = region.strip()
        if postal_code.strip():
            pa["postalCode"] = postal_code.strip()
        site["postalAddress"] = pa
    return ApiRequest("POST", SITES_PATH, {"site": site}, f"Add site {title}"), []


def build_label_create(name: str, color: str = DEFAULT_LABEL_COLOR,
                       description: str = "") -> Tuple[Optional[ApiRequest], List[str]]:
    """POST /label/v202210/labels  {"label": {name, color, description?}}."""
    errors = []
    if not name or len(name) > 100:
        errors.append("Label name is required (max 100 characters).")
    if not re.match(r"^#[0-9a-fA-F]{6}$", color or ""):
        errors.append("Color must be a hex value like #5340A5.")
    if errors:
        return None, errors
    label: Dict[str, Any] = {"name": name, "color": color}
    if description:
        label["description"] = description
    return ApiRequest("POST", LABELS_PATH, {"label": label}, f"Create label {name}"), []


# ---- device update: read -> merge -> write the FULL object ------------------ #
def _blank(v: Any) -> bool:
    return v is None or v == "" or v == [] or v == {} or v == "0"


def detailed_to_concise(dev: dict) -> dict:
    """Convert a v6 DeviceDetailed (what GET returns) into the DeviceConcise shape that PUT/POST accept.

    GET returns nested plan/site objects and the sample rate as a string; PUT wants planId/siteId and a number.
    Empty values are dropped. Only fields that exist in DeviceConcise are kept (labels are managed separately).
    """
    out: Dict[str, Any] = {}
    for k in DEVICE_WRITE_FIELDS:
        if k in ("planId", "siteId", "deviceSampleRate"):
            continue
        v = dev.get(k)
        if k == "deviceBgpCredentialName":
            continue                         # documented as unsupported (use deviceBgpPassword)
        if k in ("minimizeSnmp", "deviceBgpFlowspec"):
            if v is not None:
                out[k] = bool(v)
            continue
        if k == "monitoringTemplateId":
            n = to_int_or_none(v)
            if n:
                out[k] = n
            continue
        if k in ("nms", "deviceSnmpV3Conf"):
            v = _prune(v)
        if not _blank(v):
            out[k] = v
    pid = to_int_or_none(dev.get("planId", (dev.get("plan") or {}).get("id")))
    if pid:
        out["planId"] = pid
    sid = to_int_or_none(dev.get("siteId", (dev.get("site") or {}).get("id")))
    if sid:
        out["siteId"] = sid
    rate = dev.get("deviceSampleRate")
    try:
        r = float(rate)
        out["deviceSampleRate"] = int(r) if r == int(r) else r
    except (TypeError, ValueError):
        pass
    if not _blank(dev.get("id")):
        out["id"] = str(dev["id"])
    return out


def build_device_update(current: dict, changes: dict) -> Tuple[Optional[ApiRequest], List[str], List[str]]:
    """PUT /device/v202504beta2/device/{id}  {"device": <full merged object>}.

    v6 UpdateDevice REPLACES the configuration, so we send the current object (converted to the write shape)
    with `changes` (camelCase fields) merged on top. Returns (request or None, errors, warnings).
    """
    errors: List[str] = []
    warnings: List[str] = []
    dev_id = current.get("id")
    if not dev_id:
        errors.append("Could not read the current device (no id).")
    if not changes:
        errors.append("Nothing to change.")
    ch = dict(changes)
    if "deviceSampleRate" in ch:
        try:
            if int(ch["deviceSampleRate"]) < 1:
                raise ValueError
            ch["deviceSampleRate"] = int(ch["deviceSampleRate"])
        except (TypeError, ValueError):
            errors.append("Sample rate must be a whole number >= 1.")
    if ch.get("deviceSnmpIp") and not is_ip(ch["deviceSnmpIp"]):
        errors.append("SNMP IP is not a valid IP address.")
    if ch.get("deviceSnmpV3Conf"):
        errors += validate_snmp_v3(ch["deviceSnmpV3Conf"])
    if ch.get("deviceDescription") and len(ch["deviceDescription"]) > 128:
        errors.append("Description is max 128 characters.")
    if ch.get("nms") is not None:
        n = ch["nms"]
        if not isinstance(n, dict) or not n.get("agentId") or not is_ip(str(n.get("ipAddress", ""))):
            errors.append("NMS: needs an agent and a valid device IP address.")
    if "monitoringTemplateId" in ch:
        t, terr = parse_template_id(ch["monitoringTemplateId"])
        if terr:
            errors.append(terr)
        elif t is None:
            ch.pop("monitoringTemplateId")
        else:
            ch["monitoringTemplateId"] = t
    if errors:
        return None, errors, warnings
    merged = detailed_to_concise(current)
    merged.update(ch)
    merged.pop("id", None)          # the id is in the URL; the v6 update body schema has no id field
    if "deviceSnmpV3Conf" in ch and "deviceSnmpCommunity" not in ch:
        merged.pop("deviceSnmpCommunity", None)         # v3 replaces the v1/v2c community
    if "monitoringTemplateId" in ch and not merged.get("nms"):
        warnings.append("A monitoring template belongs to NMS monitoring; this device has no NMS block (agent + SNMP "
                        "credential), so the template probably has no effect until you add one.")
    if (ch.get("deviceSnmpCommunity") or ch.get("deviceSnmpV3Conf")) and not merged.get("deviceSnmpIp"):
        first_ip = (merged.get("sendingIps") or [""])[0]
        if first_ip:
            merged["deviceSnmpIp"] = first_ip
            warnings.append(f"The device had no SNMP IP, so the first sending IP ({first_ip}) is used.")
    if (merged.get("deviceSnmpIp") and "deviceSnmpCommunity" not in ch and "deviceSnmpV3Conf" not in ch
            and not (merged.get("nms") or {}).get("snmp") and not merged.get("flowSnmpCredentialName")):
        warnings.append("Kentik does not return SNMP communities or SNMPv3 passphrases when a device is read, and an "
                        "update replaces the whole device. If this device uses SNMP, its stored community/passphrases "
                        "may be cleared unless you re-enter them. Try a lab device first.")
    name = current.get("deviceName", dev_id)
    return ApiRequest("PUT", f"{DEVICES_PATH}/{dev_id}", {"device": merged}, f"Update device {name} (read + merge + write full object)"), [], warnings


def execute_device_update(client: "KentikClient", device_id: Any, changes: dict,
                          expected_body: Optional[dict] = None) -> Tuple[Optional[ApiResult], ApiResult, str]:
    """Fresh GET -> merge -> PUT. Refuses to send if the merged body differs from what the user previewed.
    Returns (put_result or None, get_result, message)."""
    got = client.send(get_device_request(device_id))
    if not got.ok:
        return None, got, "Could not re-read the device before updating; nothing was changed."
    req, errs, _ = build_device_update(unwrap_one(got.data, "device"), changes)
    if errs or not req:
        return None, got, "; ".join(errs)
    if expected_body is not None and req.body != expected_body:
        return None, got, ("The device changed in Kentik since you previewed it. Nothing was sent - "
                           "re-open the preview and check the new merged body.")
    return client.send(req), got, ""


# ---- label merge ----------------------------------------------------------- #
@dataclass
class LabelPut:
    device_id: str
    device_name: str
    existing_ids: List[int]
    add_ids: List[int]            # existing labels being added (new to this device)
    add_new_names: List[str]      # labels that must be created first
    skipped_reason: str = ""

    @property
    def changed(self) -> bool:
        return not self.skipped_reason and bool(self.add_ids or self.add_new_names)

    def body(self, new_ids: Optional[Dict[str, int]] = None) -> dict:
        ids: List[Any] = list(self.existing_ids) + list(self.add_ids)
        for n in self.add_new_names:
            ids.append((new_ids or {}).get(n.lower(), f"<id of new label '{n}'>"))
        return {"labels": [{"id": i} for i in ids]}


def device_label_ids(dev: dict) -> List[int]:
    return [int(l["id"]) for l in dev.get("labels") or [] if to_int_or_none(l.get("id")) is not None]


@dataclass
class LabelPlan:
    creates: List[Tuple[str, str]] = field(default_factory=list)   # (name, color)
    puts: List[LabelPut] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)

    def requests(self, new_ids: Optional[Dict[str, int]] = None) -> List[ApiRequest]:
        reqs = []
        for n, c in self.creates:
            r, _ = build_label_create(n, c)
            reqs.append(r)
        for p in self.puts:
            if p.changed:
                reqs.append(ApiRequest("PUT", f"{DEVICES_PATH}/{p.device_id}/labels", p.body(new_ids),
                                       f"Set labels on {p.device_name} (current labels + new ones)"))
        return reqs


def plan_label_merge(devices: List[dict], labels: List[dict],
                     assignments: Dict[str, List[str]], color: str = DEFAULT_LABEL_COLOR) -> LabelPlan:
    """Merge-only label plan.

    assignments: device_name (or numeric id as str) -> label names to ADD.
    PUT /device/.../{id}/labels REPLACES a device's whole label set, so the body always contains
    the device's current label IDs plus the additions. Nothing is ever removed.
    """
    plan = LabelPlan()
    by_name = {str(d.get("deviceName", "")).lower(): d for d in devices}
    by_id = {str(d.get("id")): d for d in devices}
    label_by_name = {str(l.get("name", "")).lower(): l for l in labels}
    created: Dict[str, str] = {}
    for key, names in assignments.items():
        dev = by_id.get(str(key)) or by_name.get(str(key).lower())
        if not dev:
            plan.problems.append(f"Device not found: {key}")
            continue
        existing = device_label_ids(dev)
        add_ids, add_new = [], []
        for n in names:
            n = n.strip()
            if not n:
                continue
            if len(n) > 100:
                plan.problems.append(f"Label name too long (max 100): {n[:30]}...")
                continue
            lab = label_by_name.get(n.lower())
            if lab:
                lid = int(lab["id"])
                if lid not in existing and lid not in add_ids:
                    add_ids.append(lid)
            else:
                if n.lower() not in created:
                    created[n.lower()] = n
                    plan.creates.append((n, color))
                if n.lower() not in [x.lower() for x in add_new]:
                    add_new.append(created[n.lower()])
        plan.puts.append(LabelPut(str(dev["id"]), dev.get("deviceName", ""), existing, add_ids, add_new,
                                  "" if (add_ids or add_new) else "already has all these labels"))
    return plan


def execute_label_plan(client: KentikClient, plan: LabelPlan) -> List[dict]:
    """Create missing labels, then for each device: GET the device, merge its CURRENT label IDs with the
    additions, and PUT the merged set. Returns per-step rows."""
    rows: List[dict] = []
    new_ids: Dict[str, int] = {}
    for name, color in plan.creates:
        req, _ = build_label_create(name, color)
        res = client.send(req)
        rows.append({"step": req.note, "method": "POST", "status": res.status, "result": "ok" if res.ok else res.error})
        if res.ok:
            d = unwrap_one(res.data, "label")
            if to_int_or_none(d.get("id")) is not None:
                new_ids[name.lower()] = int(d["id"])
        if res.status in (401, 403):
            rows.append({"step": "stopped", "method": "", "status": res.status, "result": hint_for_status(res.status)})
            return rows
    for p in plan.puts:
        if not p.changed:
            rows.append({"step": f"{p.device_name}: skipped", "method": "", "status": None, "result": p.skipped_reason})
            continue
        missing = [n for n in p.add_new_names if n.lower() not in new_ids]
        if missing:
            rows.append({"step": f"{p.device_name}: skipped", "method": "", "status": None,
                         "result": f"label(s) could not be created: {', '.join(missing)}"})
            continue
        got = client.send(get_device_request(p.device_id))            # read the current labels fresh
        if not got.ok:
            rows.append({"step": f"{p.device_name}: read device", "method": "GET", "status": got.status,
                         "result": got.error})
            if got.status in (401, 403):
                return rows
            continue
        current = device_label_ids(unwrap_one(got.data, "device"))
        ids = list(current) + [i for i in p.add_ids if i not in current]
        ids += [i for i in (new_ids[n.lower()] for n in p.add_new_names) if i not in ids]
        req = ApiRequest("PUT", f"{DEVICES_PATH}/{p.device_id}/labels", {"labels": [{"id": i} for i in ids]},
                         f"Set labels on {p.device_name}")
        res = client.send(req)
        rows.append({"step": req.note, "method": "PUT", "status": res.status, "result": "ok" if res.ok else res.error})
        if res.status in (401, 403):
            rows.append({"step": "stopped", "method": "", "status": res.status, "result": hint_for_status(res.status)})
            return rows
    return rows


# ---- CSV ----------------------------------------------------------------- #
def read_csv_text(raw: bytes) -> str:
    return raw.decode("utf-8-sig", errors="replace")


def parse_label_csv(text: str) -> Tuple[Dict[str, List[str]], List[str]]:
    """CSV columns: device_name, labels (labels separated by ';')."""
    problems: List[str] = []
    out: Dict[str, List[str]] = {}
    rdr = csv.DictReader(io.StringIO(text))
    cols = [c.strip().lower() for c in (rdr.fieldnames or [])]
    if "device_name" not in cols or "labels" not in cols:
        return {}, ["CSV needs the columns: device_name, labels"]
    for i, row in enumerate(rdr, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        if not row.get("device_name"):
            continue
        names = [n.strip() for n in row.get("labels", "").split(";") if n.strip()]
        if not names:
            problems.append(f"Row {i}: no labels for {row['device_name']}")
            continue
        out.setdefault(row["device_name"], []).extend(names)
    return out, problems


def _bool(s: str) -> Optional[bool]:
    s = (s or "").strip().lower()
    if s in ("true", "yes", "1", "y"):
        return True
    if s in ("false", "no", "0", "n"):
        return False
    return None


def _resolve(value: str, items: List[dict], name_key: str) -> Optional[dict]:
    value = (value or "").strip()
    if not value:
        return None
    for it in items:
        if str(it.get("id")) == value:
            return it
    for it in items:
        if str(it.get(name_key, "")).lower() == value.lower():
            return it
    return None


def plan_bulk_devices(text: str, plans: List[dict], sites: List[dict], existing: List[dict],
                      default_plan_id: Any = None, default_sample_rate: Any = None,
                      default_subtype: str = "router", default_template_id: Any = None,
                      default_agent_id: Any = None) -> List[dict]:
    """Dry-run planner for bulk add. Pure function (no API calls).

    Returns one row per CSV line: {row, name, action ('create'|'skip'|'error'), messages, request}.
    """
    rdr = csv.DictReader(io.StringIO(text))
    cols = [c.strip().lower() for c in (rdr.fieldnames or [])]
    if "device_name" not in cols or "sending_ips" not in cols:
        return [{"row": 1, "name": "", "action": "error",
                 "messages": ["CSV needs at least the columns: device_name, sending_ips"], "request": None}]
    existing_names = {str(d.get("deviceName", "")).lower() for d in existing}
    ip_owner: Dict[str, str] = {}
    for d in existing:
        for ip in d.get("sendingIps") or []:
            ip_owner[ip] = d.get("deviceName", "?")
    seen_names: set = set()
    rows: List[dict] = []
    for i, raw in enumerate(rdr, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        name = row.get("device_name", "")
        if not any(row.values()):
            continue
        msgs: List[str] = []
        entry = {"row": i, "name": name, "action": "create", "messages": msgs, "request": None}
        rows.append(entry)
        if name.lower() in existing_names:
            entry["action"] = "skip"
            msgs.append("a device with this name already exists")
            continue
        if name.lower() in seen_names:
            entry["action"] = "error"
            msgs.append("duplicate device_name earlier in this CSV")
            continue
        seen_names.add(name.lower())
        ips = parse_ips(row.get("sending_ips", "").replace(";", " "))
        for ip in ips:
            if ip in ip_owner:
                msgs.append(f"IP {ip} already used by {ip_owner[ip]} (Kentik requires unique sending IPs)")
        plan = None
        if row.get("plan"):
            plan = _resolve(row["plan"], plans, "name")
            if not plan:
                msgs.append(f"plan '{row['plan']}' not found")
        elif default_plan_id not in (None, ""):
            plan = {"id": default_plan_id}
        else:
            msgs.append("no plan in the CSV row and no default plan chosen")
        site_id = None
        if row.get("site"):
            site = _resolve(row["site"], sites, "title")
            if not site:
                msgs.append(f"site '{row['site']}' not found")
            else:
                site_id = site["id"]
        sample = row.get("device_sample_rate") or default_sample_rate
        mini = _bool(row.get("minimize_snmp", ""))
        nms_cols = ["nms_agent_id", "nms_ip_address", "nms_snmp_credential", "nms_snmp_port", "nms_snmp_timeout",
                    "nms_st_credential", "nms_st_port", "nms_st_timeout", "nms_st_secure"]
        nms, nms_errs, nms_warns = None, [], []
        if any(row.get(c) for c in nms_cols):
            nms_ip = row.get("nms_ip_address") or row.get("device_snmp_ip") or (ips[0] if ips else "")
            if not row.get("nms_ip_address") and nms_ip:
                nms_warns.append(f"nms_ip_address blank - using {nms_ip}")
            nms, nms_errs = build_nms_config(
                row.get("nms_agent_id") or default_agent_id or "", nms_ip, row.get("nms_snmp_credential", ""),
                row.get("nms_snmp_port", ""), row.get("nms_snmp_timeout", ""), row.get("nms_st_credential", ""),
                row.get("nms_st_port", ""), row.get("nms_st_timeout", ""), bool(_bool(row.get("nms_st_secure", ""))))
        req, errs, warns = build_device_create(
            name=name, subtype=row.get("device_subtype") or default_subtype, sending_ips=ips,
            sample_rate=sample, plan_id=plan["id"] if plan else None, site_id=site_id,
            description=row.get("device_description", ""), snmp_ip=row.get("device_snmp_ip", ""),
            snmp_community=row.get("device_snmp_community", ""), minimize_snmp=bool(mini),
            monitoring_template_id=row.get("monitoring_template_id") or default_template_id,
            nms=nms, flow_snmp_credential=row.get("flow_snmp_credential_name", ""))
        msgs.extend(nms_errs)
        msgs.extend(errs)
        msgs.extend("warning: " + w for w in nms_warns + warns)
        blocking = [m for m in msgs if not m.startswith("warning: ")]
        if blocking:
            entry["action"] = "error"
        else:
            entry["request"] = req
            for ip in ips:
                ip_owner[ip] = name           # catch duplicates inside the CSV
    return rows


# --------------------------------------------------------------------------- #
# UI (Streamlit)
# --------------------------------------------------------------------------- #
def device_summary_rows(devices: List[dict]) -> List[dict]:
    rows = []
    for d in devices:
        rows.append({
            "id": d.get("id"),
            "deviceName": d.get("deviceName"),
            "subtype": d.get("deviceSubtype"),
            "plan": (d.get("plan") or {}).get("name") or (d.get("plan") or {}).get("id"),
            "site": (d.get("site") or {}).get("siteName") or (d.get("site") or {}).get("id"),
            "sampleRate": d.get("deviceSampleRate"),
            "sendingIps": ", ".join(d.get("sendingIps") or []),
            "snmpIp": d.get("deviceSnmpIp"),
            "snmpEnabled": d.get("snmpEnabled"),
            "nmsAgent": (d.get("nms") or {}).get("agentId"),
            "monitoringTemplateId": d.get("monitoringTemplateId"),
            "labels": ", ".join(l.get("name", "") for l in d.get("labels") or []),
        })
    return rows


def rows_to_csv(rows: List[dict]) -> str:
    if not rows:
        return ""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()



# --------------------------------------------------------------------------- #
# Look and feel: purple Kentik-style accent, colored banner / sidebar, method badges,
# and a Light / Dark toggle.  Presentation only - no API behaviour depends on this.
# --------------------------------------------------------------------------- #
DEFAULT_THEME = "Dark"
THEME_CHOICES = ["Dark", "Light"]

_THEME_COLORS = {
    # page background, text, card, card border, input background, code background
    "Dark": {
        "bg": "#14121C", "text": "#ECE9F5", "muted": "#C9C3E0", "card": "#1E1B2B", "border": "#3A3452",
        "input": "#262238", "code": "#1A1726", "side1": "#2B2151", "side2": "#1A1530", "side_text": "#F1EEFB",
        "accent": "#A99BF0", "accent_strong": "#7B67D9",
        "ok_bg": "#12301F", "ok_fg": "#8BE0AA", "err_bg": "#3A1A1E", "err_fg": "#FFB3B8",
        "warn_bg": "#3A2E10", "warn_fg": "#FFD98A", "info_bg": "#172A45", "info_fg": "#A9CCFF",
    },
    "Light": {
        "bg": "#F7F6FB", "text": "#1F1B2E", "muted": "#4E4869", "card": "#FFFFFF", "border": "#DDD8EC",
        "input": "#FFFFFF", "code": "#F1EFF8", "side1": "#4A3796", "side2": "#332866", "side_text": "#FFFFFF",
        "accent": "#5340A5", "accent_strong": "#5340A5",
        "ok_bg": "#E3F6EA", "ok_fg": "#12632F", "err_bg": "#FDE7E9", "err_fg": "#9B1C2A",
        "warn_bg": "#FFF4D6", "warn_fg": "#7A5200", "info_bg": "#E6F0FF", "info_fg": "#17458F",
    },
}

METHOD_COLORS = {   # (background, text) - white text on all of these passes contrast checks
    "GET": ("#1E7A3C", "#FFFFFF"),
    "POST": ("#1D5FBF", "#FFFFFF"),
    "PUT": ("#B4530A", "#FFFFFF"),
    "PATCH": ("#6D4AA8", "#FFFFFF"),
    "DELETE": ("#B3261E", "#FFFFFF"),
}


def method_badge_html(method: str, url: str) -> str:
    """The preview line: a colored method badge followed by the URL."""
    import html as _html
    bg, fg = METHOD_COLORS.get(method.upper(), ("#5340A5", "#FFFFFF"))
    return (f'<div class="kah-req"><span class="kah-badge" style="background:{bg};color:{fg}">'
            f'{_html.escape(method.upper())}</span><code class="kah-url">{_html.escape(url)}</code></div>')


def theme_css(mode: str) -> str:
    c = _THEME_COLORS.get(mode, _THEME_COLORS[DEFAULT_THEME])
    return f"""
<style>
/* ---------- base surfaces ---------- */
[data-testid="stApp"] {{ background: {c["bg"]}; color: {c["text"]}; }}
[data-testid="stMain"] {{ background: {c["bg"]}; }}
[data-testid="stHeader"] {{ background: {c["bg"]}; }}
[data-testid="stMain"] p, [data-testid="stMain"] li, [data-testid="stMain"] label,
[data-testid="stMain"] h1, [data-testid="stMain"] h2, [data-testid="stMain"] h3, [data-testid="stMain"] h4
  {{ color: {c["text"]}; }}
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p {{ color: {c["muted"]} !important; }}

/* ---------- header banner ---------- */
.kah-banner {{
  background: linear-gradient(120deg, #3B2A80 0%, #5340A5 45%, #7B67D9 100%);
  color: #FFFFFF; border-radius: 14px; padding: 18px 26px; margin: 0 0 18px 0;
  display: flex; align-items: center; justify-content: space-between; gap: 16px;
  box-shadow: 0 6px 22px rgba(40, 28, 90, 0.35);
}}
.kah-banner h1 {{ color: #FFFFFF !important; font-size: 1.9rem; margin: 0; padding: 0; line-height: 1.2; }}
.kah-banner .kah-sub {{ color: #E4DEFA; font-size: 0.95rem; margin-top: 4px; }}
.kah-banner .kah-pills {{ display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }}
.kah-pill {{ background: rgba(255,255,255,0.16); border: 1px solid rgba(255,255,255,0.35); color: #FFFFFF;
  border-radius: 999px; padding: 3px 12px; font-size: 0.8rem; white-space: nowrap; }}

/* ---------- sidebar ---------- */
[data-testid="stSidebar"] {{ background: linear-gradient(180deg, {c["side1"]} 0%, {c["side2"]} 100%); }}
[data-testid="stSidebar"] * {{ color: {c["side_text"]}; }}
[data-testid="stSidebar"] [data-testid="stCaptionContainer"],
[data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {{ color: #CFC7EE !important; }}
[data-testid="stSidebar"] input, [data-testid="stSidebar"] textarea {{ color: #1F1B2E !important; background: #FFFFFF !important; }}
[data-testid="stSidebar"] [data-testid="stTextInputRootElement"],
[data-testid="stSidebar"] [data-baseweb="select"] > div {{ background: #FFFFFF !important; border-color: #CFC7EE !important; }}
[data-testid="stSidebar"] [data-baseweb="select"] * {{ color: #1F1B2E !important; }}
[data-testid="stSidebar"] .react-aria-ComboBox [role="group"] {{ background: #FFFFFF !important; border-color: #CFC7EE !important; }}
[data-testid="stSidebar"] .react-aria-ComboBox button {{ background: transparent !important; border: none !important; }}
[data-testid="stSidebar"] .react-aria-ComboBox button svg {{ fill: #1F1B2E !important; color: #1F1B2E !important; }}
[data-testid="stSidebar"] hr {{ border-color: rgba(255,255,255,0.25); }}
[data-testid="stSidebar"] button {{ background: rgba(255,255,255,0.12) !important; border: 1px solid rgba(255,255,255,0.45) !important; }}
[data-testid="stSidebar"] button:hover {{ background: rgba(255,255,255,0.24) !important; }}
[data-testid="stSidebar"] button * {{ color: #FFFFFF !important; }}
.kah-side-title {{ font-size: 1.35rem; font-weight: 700; color: #FFFFFF; margin: 0; }}
.kah-side-sub {{ color: #CFC7EE; font-size: 0.85rem; margin-bottom: 6px; }}

/* sidebar alerts: soft translucent cards */
[data-testid="stSidebar"] [data-testid="stAlertContainer"] {{ background: rgba(255,255,255,0.10) !important; border: 1px solid rgba(255,255,255,0.25); }}
[data-testid="stSidebar"] [data-testid="stAlertContainer"] * {{ color: #FFFFFF !important; }}

/* ---------- inputs in the main area ---------- */
[data-testid="stMain"] [data-testid="stTextInputRootElement"],
[data-testid="stMain"] [data-testid="stTextAreaRootElement"],
[data-testid="stMain"] [data-testid="stNumberInputContainer"],
[data-testid="stMain"] [data-baseweb="select"] > div {{ background: {c["input"]} !important; border-color: {c["border"]} !important; }}
[data-testid="stMain"] input, [data-testid="stMain"] textarea {{ color: {c["text"]} !important; }}
[data-testid="stMain"] [data-baseweb="select"] * {{ color: {c["text"]} !important; }}
[data-testid="stMain"] input::placeholder, [data-testid="stMain"] textarea::placeholder {{ color: {c["muted"]} !important; opacity: 0.8; }}
[data-testid="stMain"] .react-aria-ComboBox [role="group"] {{ background: {c["input"]} !important; border-color: {c["border"]} !important; }}
[data-testid="stMain"] .react-aria-ComboBox input {{ color: {c["text"]} !important; }}
[data-testid="stNumberInputStepUp"], [data-testid="stNumberInputStepDown"] {{ background: {c["card"]} !important; color: {c["text"]} !important; }}

/* ---------- code blocks ---------- */
[data-testid="stCode"], [data-testid="stCode"] pre {{ background: {c["code"]} !important; border: 1px solid {c["border"]}; border-radius: 8px; }}

/* ---------- expanders ---------- */
[data-testid="stExpander"] details {{ background: {c["card"]}; border: 1px solid {c["border"]} !important; border-radius: 10px; }}
[data-testid="stExpander"] summary {{ color: {c["text"]} !important; }}
[data-testid="stExpander"] summary:hover {{ color: {c["accent"]} !important; }}

/* ---------- tables ---------- */
[data-testid="stDataFrame"], [data-testid="stTable"] {{ border: 1px solid {c["border"]}; border-radius: 10px; overflow: hidden; }}

/* ---------- tabs ---------- */
[data-testid="stTabs"] [data-baseweb="tab"] {{ color: {c["muted"]} !important; font-weight: 600; }}
[data-testid="stTabs"] [aria-selected="true"] {{ color: {c["accent"]} !important; }}

/* ---------- section headings ---------- */
[data-testid="stMain"] h3 {{ border-left: 5px solid {c["accent_strong"]}; padding-left: 12px; }}

/* ---------- method badges ---------- */
.kah-req {{ display: flex; align-items: center; gap: 10px; background: {c["code"]}; border: 1px solid {c["border"]};
  border-radius: 8px; padding: 8px 12px; margin: 4px 0 8px 0; overflow-x: auto; }}
.kah-badge {{ font-weight: 700; font-size: 0.78rem; letter-spacing: 0.06em; border-radius: 6px; padding: 3px 10px;
  font-family: "Source Code Pro", monospace; flex: 0 0 auto; }}
.kah-url {{ background: transparent !important; color: {c["text"]} !important; font-size: 0.92rem; padding: 0 !important; }}

/* ---------- buttons ---------- */
[data-testid="stMain"] button[kind="primary"], [data-testid="stMain"] button[data-testid="stBaseButton-primary"]
  {{ background: {c["accent_strong"]} !important; border-color: {c["accent_strong"]} !important; }}
[data-testid="stMain"] button[kind="primary"] *, [data-testid="stMain"] button[data-testid="stBaseButton-primary"] *
  {{ color: #FFFFFF !important; }}
[data-testid="stMain"] button[kind="secondary"], [data-testid="stMain"] button[data-testid="stBaseButton-secondary"],
[data-testid="stMain"] [data-testid="stDownloadButton"] button
  {{ background: {c["card"]} !important; border: 1px solid {c["accent_strong"]} !important; }}
[data-testid="stMain"] button[kind="secondary"] *, [data-testid="stMain"] button[data-testid="stBaseButton-secondary"] *,
[data-testid="stMain"] [data-testid="stDownloadButton"] button * {{ color: {c["accent"]} !important; }}

/* links inside alerts stay readable */
[data-testid="stSidebar"] a {{ color: #FFFFFF !important; text-decoration: underline; }}

/* ---------- alerts (main area) ---------- */
[data-testid="stMain"] [data-testid="stAlertContainer"] {{ border-radius: 10px; border-left-width: 5px; border-left-style: solid; }}
</style>
"""


def alert_css(mode: str) -> str:
    """Success / error / warning / info colors for the main area. Streamlit marks each alert's inner box with
    data-testid="stAlertContentSuccess|Error|Warning|Info"."""
    c = _THEME_COLORS.get(mode, _THEME_COLORS[DEFAULT_THEME])
    out = ""
    for testid, kind in (("Success", "ok"), ("Error", "err"), ("Warning", "warn"), ("Info", "info")):
        sel = f'[data-testid="stMain"] [data-testid="stAlertContainer"]:has([data-testid="stAlertContent{testid}"])'
        out += (f'{sel} {{ background: {c[kind + "_bg"]} !important; border-left: 5px solid {c[kind + "_fg"]} !important; }}\n'
                f'{sel} [data-testid="stMarkdownContainer"] p, {sel} [data-testid="stMarkdownContainer"] li '
                f'{{ color: {c[kind + "_fg"]} !important; }}\n')
    return "<style>\n" + out + "</style>"


def theme_script(mode: str) -> str:
    """Small script that switches Streamlit's own theme through its main-menu theme switcher, so dataframes,
    JSON viewers and dropdown popups follow the choice."""
    want = "Light" if mode == "Light" else "Dark"
    return f"""<script>
(() => {{
  const want = "{want}";
  const key = "stActiveTheme-" + location.pathname + "-v2";
  let cur = null;
  try {{ cur = JSON.parse(localStorage.getItem(key) || "null"); }} catch (e) {{}}
  if (cur !== want) {{
    let tries = 0;
    const closeMenu = () => {{
      const btn = document.querySelector('[data-testid="stMainMenuButton"]');
      if (btn && document.querySelector('[data-testid="stMainMenuPopover"]')) btn.click();
    }};
    const tick = () => {{
      const item = document.querySelector('[data-testid="stMainMenuItem-theme-' + want + '"]');
      if (item) {{ item.click(); setTimeout(closeMenu, 60); return; }}
      if (tries++ === 0) {{
        const btn = document.querySelector('[data-testid="stMainMenuButton"]');
        if (btn) btn.click();
      }}
      if (tries < 40) setTimeout(tick, 50);
    }};
    tick();
  }}

}})();
</script>"""


def banner_html(version: str) -> str:
    return (f'<div class="kah-banner"><div><h1>🛰️ Kentik API Helper</h1>'
            f'<div class="kah-sub">Preview every request before it is sent - read, add and update Kentik devices, sites and labels</div></div>'
            f'<div class="kah-pills"><span class="kah-pill">v{version}</span>'
            f'<span class="kah-pill">Kentik v6 APIs</span><span class="kah-pill">Runs locally</span></div></div>')


def main() -> None:  # pragma: no cover - UI
    import streamlit as st

    st.set_page_config(page_title="Kentik API Helper", page_icon="🛰️", layout="wide")
    ss = st.session_state
    theme_mode = ss.get("theme_mode", DEFAULT_THEME)
    if theme_mode not in THEME_CHOICES:
        theme_mode = DEFAULT_THEME
    st.html(theme_css(theme_mode) + alert_css(theme_mode))
    st.html(theme_script(theme_mode), unsafe_allow_javascript=True)

    # ---------------- sidebar: credentials (memory only) ---------------- #
    with st.sidebar:
        st.markdown('<div class="kah-side-title">🛰️ Kentik API Helper</div>'
                    f'<div class="kah-side-sub">v{APP_VERSION} - Kentik v6 APIs (latest)</div>', unsafe_allow_html=True)
        st.radio("Appearance", ["🌙 Dark", "☀️ Light"], index=THEME_CHOICES.index(theme_mode), horizontal=True,
                 key="theme_choice", on_change=_theme_changed, help="Switches the whole app between dark and light.")
        st.subheader("Connection")
        email = st.text_input("Kentik email", value=os.environ.get("KENTIK_EMAIL", ""), key="email")
        token = st.text_input("API token", value=os.environ.get("KENTIK_API_TOKEN", ""),
                              type="password", key="token")
        region = st.selectbox("Region", list(V6_HOSTS), key="region",
                              help="US = portal.kentik.com, EU = portal.kentik.eu")
        override = os.environ.get(BASE_URL_ENV)
        v6_base = override.rstrip("/") if override else V6_HOSTS[region]
        base = v6_base
        if override:
            st.warning(f"Custom base URL in use: {v6_base}")
        else:
            st.caption(v6_base)
        st.caption(f"APIs: device {DEVICE_VERSION}, site {SITE_VERSION}, label {LABEL_VERSION}, plans {PLAN_VERSION}, "
                   f"agents {AGENT_VERSION}, credentials {CREDENTIAL_VERSION}")
        show_secrets = st.checkbox("Show secrets in results", value=False,
                                   help="SNMP communities/passphrases and BGP passwords are masked by default.")
        st.info("Credentials stay in this browser session's memory. Nothing is saved to disk or logged.",
                icon="🔒")

        creds_key = (email, token, v6_base)
        if ss.get("_creds_key") != creds_key:       # credentials changed -> drop cached data
            ss["_creds_key"] = creds_key
            ss["_lists"] = {}
            ss["_dev_cur"] = {}
            ss["_conn_status"] = None
        client = KentikClient(email, token, v6_base) if (email and token) else None

        if st.button("Test connection", disabled=client is None):
            res = client.send(ApiRequest("GET", PLANS_PATH))
            ss["_conn_status"] = (res.ok, res.status, res.error, res.elapsed)
        cs = ss.get("_conn_status")
        if cs:
            ok, status, err, el = cs
            if ok:
                st.success(f"Connected (HTTP {status}, {el:.1f}s)")
            else:
                st.error(f"Failed ({status or 'no response'}): {err}\n\n{hint_for_status(status)}")

    def disp(obj: Any) -> Any:
        return obj if show_secrets else mask_secrets(obj)

    def table(rows: List[dict]) -> None:
        try:
            st.dataframe(rows, width="stretch", hide_index=True)
        except TypeError:                      # older Streamlit versions
            st.dataframe(rows, use_container_width=True, hide_index=True)

    # ---------------- live lists (cached per session) ---------------- #
    def get_list(kind: str, force: bool = False) -> List[dict]:
        lists = ss.setdefault("_lists", {})
        if kind not in lists or force:
            if kind == "credentials" and client:
                lists[kind] = fetch_credentials(client)
            elif kind == "agents" and client:
                lists[kind] = fetch_agents(client)
            else:
                res = client.send(READ_REQUESTS[kind]) if client else ApiResult(False, error="no credentials")
                lists[kind] = {"items": unwrap(res.data, LIST_KEYS[kind]) if res.ok else [],
                               "ok": res.ok, "error": res.error, "status": res.status}
        return lists[kind]["items"]

    def list_error(kind: str) -> str:
        e = ss.get("_lists", {}).get(kind)
        return "" if not e or e["ok"] else f"Could not load {kind}: {e['error']} {hint_for_status(e['status'])}"

    def refresh_button(kinds: List[str], key: str) -> None:
        if st.button("↻ Refresh lists from Kentik", key=key):
            for k in kinds:
                get_list(k, force=True)

    # ---------------- shared UI pieces ---------------- #
    def show_preview(reqs: List[ApiRequest]) -> None:
        st.markdown("#### Preview request" + ("s" if len(reqs) > 1 else ""))
        st.caption("This is exactly what will be sent. The API token is hidden here and never displayed.")
        for r in reqs:
            if r.note:
                st.markdown(f"**{r.note}**")
            p = preview_dict(r, base, email)
            st.html(method_badge_html(p["method"], p["url"]))
            with st.expander("Headers and JSON body", expanded=True):
                st.json({k: v for k, v in p.items() if k not in ("method", "url")})

    def show_result(res: ApiResult) -> None:
        if res.ok:
            st.success(f"HTTP {res.status} - OK ({res.elapsed:.1f}s"
                       + (f", {res.attempts} attempts - rate limited, retried" if res.attempts > 1 else "") + ")")
        elif res.status:
            st.error(f"HTTP {res.status} - {res.error or 'request failed'}"
                     + (f"  (gave up after {res.attempts} attempts)" if res.status == 429 else ""))
            h = hint_for_status(res.status)
            if h:
                st.info(h)
        else:
            st.error(f"No response: {res.error}")
        if res.data is not None:
            st.json(disp(res.data))
        elif res.text:
            st.code(res.text[:5000])

    def send_section(reqs: List[ApiRequest], key: str, errors: List[str], warnings: Optional[List[str]] = None,
                     label: str = "Send", refresh: Optional[List[str]] = None) -> None:
        for e in errors:
            st.error(e)
        for w in warnings or []:
            st.warning(w)
        if errors or not reqs:
            return
        show_preview(reqs)
        if st.button(f"{label}", key=f"{key}_send", type="primary", disabled=client is None):
            for r in reqs:
                st.markdown(f"**{r.method} {r.path}**")
                res = client.send(r)
                show_result(res)
                if not res.ok:
                    break
            for k in refresh or []:
                get_list(k, force=True)

    def plan_options(plans: List[dict]) -> Dict[str, Any]:
        opts = {}
        for p in plans:
            tag = "" if p.get("active", True) else " (inactive)"
            used = f", {len(p.get('devices') or [])}/{p.get('maxDevices')} devices" if p.get("maxDevices") else ""
            opts[f"{p.get('name')}{tag}  [id {p.get('id')}{used}]"] = p.get("id")
        return opts

    def site_options(sites: List[dict], allow_none: bool = True) -> Dict[str, Any]:
        opts: Dict[str, Any] = {"(no site)": None} if allow_none else {}
        for s in sites:
            opts[f"{s.get('title')}  [id {s.get('id')}]"] = s.get("id")
        return opts

    def device_options(devices: List[dict]) -> Dict[str, Any]:
        return {f"{d.get('deviceName')}  [id {d.get('id')}]": d.get("id") for d in devices}

    def need_client() -> bool:
        if client is None:
            st.warning("Enter your Kentik email and API token in the sidebar to begin.")
            return False
        return True

    # ===================== READ actions ===================== #
    def act_list(kind: str, title: str) -> None:
        st.subheader(title)
        if not need_client():
            return
        if st.button(f"Load {kind}", type="primary", key=f"load_{kind}"):
            get_list(kind, force=True)
            ss[f"_shown_{kind}"] = True
        if ss.get(f"_shown_{kind}"):
            items = get_list(kind)
            if list_error(kind):
                st.error(list_error(kind))
                return
            st.caption(f"{len(items)} {kind}")
            if kind == "devices":
                rows = device_summary_rows(items)
            elif kind == "plans":
                rows = [{"id": p.get("id"), "name": p.get("name"), "active": p.get("active"),
                         "maxDevices": p.get("maxDevices"), "devices": len(p.get("devices") or []),
                         "maxFps": p.get("maxFps"), "bgpEnabled": p.get("bgpEnabled"),
                         "fastRetention": p.get("fastRetention"), "fullRetention": p.get("fullRetention")}
                        for p in items]
            elif kind == "sites":
                rows = [{"id": s.get("id"), "title": s.get("title"),
                         "type": str(s.get("type", "")).replace("SITE_TYPE_", ""),
                         "lat": s.get("lat"), "lon": s.get("lon"),
                         "city": (s.get("postalAddress") or {}).get("city")} for s in items]
            else:
                rows = [{"id": l.get("id"), "name": l.get("name"), "color": l.get("color"),
                         "description": l.get("description")} for l in items]
            table(rows)
            st.download_button("Download CSV", rows_to_csv(rows), f"kentik_{kind}.csv", "text/csv")
            with st.expander("Raw JSON"):
                st.json(disp(items))

    def act_show_device() -> None:
        st.subheader("Show one device")
        if not need_client():
            return
        devices = get_list("devices")
        if list_error("devices"):
            st.error(list_error("devices"))
        opts = device_options(devices)
        choice = st.selectbox("Device", list(opts) or ["(no devices loaded)"], key="show_dev")
        manual = st.text_input("...or type a device ID", key="show_dev_id")
        dev_id = manual.strip() or opts.get(choice)
        if dev_id and st.button("Get device", type="primary", key="show_dev_btn"):
            req = get_device_request(dev_id)
            st.code(f"GET {req.url(base)}", language="http")
            res = client.send(req)
            if res.ok:
                facts, notes = snmp_nms_report(unwrap_one(res.data, "device"))
                st.markdown("#### SNMP / NMS status")
                for n in notes:
                    st.warning(n)
                table(facts)
            show_result(res)

    # ===================== WRITE actions ===================== #
    def snmp_v3_inputs(prefix: str, cols) -> dict:
        v1c, v2c = cols
        u = v1c.text_input("UserName", key=prefix + "v3u")
        ap = v1c.selectbox("Authentication protocol", ["NoAuth", "MD5", "SHA"], key=prefix + "v3ap")
        apw = v1c.text_input("Authentication passphrase", type="password", key=prefix + "v3apw")
        pp = v2c.selectbox("Privacy protocol", ["NoPriv", "DES", "AES-128"], key=prefix + "v3pp")
        ppw = v2c.text_input("Privacy passphrase", type="password", key=prefix + "v3ppw")
        return snmp_v3_conf(u, ap, apw, pp, ppw)

    def show_picker_status(kind: str, prefix: str) -> None:
        """Clear message (never silent) when the agents / credentials list failed or is empty, plus Refresh
        and a masked raw-response expander so the response can be checked or pasted."""
        if not client:
            return                                   # not connected yet - nothing to report
        get_list(kind)
        e = ss.get("_lists", {}).get(kind) or {}
        noun = "Universal agents" if kind == "agents" else "credentials"
        typed = "the agent ID" if kind == "agents" else "the credential name"
        status = e.get("status")
        if not e.get("ok"):
            if status == 403:
                hint = AGENT_LIST_SCOPE_HINT if kind == "agents" else (
                    "This user is not allowed to list credentials. Use an Admin-level API user, or type the credential name below.")
            elif status == 404:
                hint = f"The {kind} endpoint was not found for this tenant/region. Check the region (US/EU); type {typed} below."
            elif status == 401:
                hint = "Authentication failed - check the email, API token and region."
            elif status and status >= 500:
                hint = "Kentik server error - try Refresh in a minute."
            elif status is None:
                hint = "No response from Kentik - check the network / proxy."
            else:
                hint = ""
            st.warning(f"Could not list {noun} (HTTP {status if status is not None else 'no response'}"
                       f"{': ' + e['error'] if e.get('error') else ''}). {hint} You can type {typed} below.")
        elif not e.get("items"):
            st.info(f"Kentik returned 0 {noun} (HTTP {status}). If you expect some, check the region and that this API "
                    f"user can see them; otherwise type {typed} below.")
        elif kind == "agents":
            n = len(e["items"])
            down = sum(1 for a in e["items"] if agent_status(a) == "Down")
            msg = f"{n} Universal agent{'s' if n != 1 else ''} listed (none filtered out" + (f"; {down} Down" if down else "") + ")."
            if e.get("caps_status"):
                msg += f" Capabilities could not be read (HTTP {e['caps_status']})."
            st.caption(msg)
        c1, c2 = st.columns([1, 3])
        if c1.button(f"↻ Refresh {kind}", key=f"{prefix}{kind}_refresh"):
            get_list(kind, force=True)
            st.rerun()
        if "raw" in e:
            with c2.expander(f"Show raw {kind} response (secrets masked)"):
                raw = e.get("raw")
                if isinstance(raw, (dict, list)):
                    st.json(mask_secrets(raw))
                else:
                    st.code(str(raw)[:5000] or "(empty)")

    def nms_inputs(prefix: str, cur: Optional[dict], default_ip: str) -> Tuple[Optional[dict], List[str]]:
        """Widgets for the `nms` block. Agent and credential are dropdowns when Kentik lets us list them
        (kagent agents API / credential vault API), with a text box to type the value otherwise."""
        cur = cur or {}
        cur_snmp, cur_st = cur.get("snmp") or {}, cur.get("st") or {}
        agents = get_list("agents")
        creds = get_list("credentials")
        show_picker_status("agents", prefix)
        show_picker_status("credentials", prefix)
        aopts = agent_options(agents)
        n1, n2 = st.columns(2)
        pick = n1.selectbox("NMS agent (Universal agent)", ["(choose)"] + list(aopts), key=prefix + "agent",
                            index=(1 + list(aopts.values()).index(str(cur.get("agentId")))
                                   if str(cur.get("agentId")) in aopts.values() else 0))
        agent_txt = n2.text_input("Agent ID (only if not in the list)", value="" if pick != "(choose)" else str(cur.get("agentId") or ""),
                                  key=prefix + "agent_txt", help="Leave blank when you picked the agent in the dropdown. To find an agent ID in the portal: "
                                  "Settings > Universal Agents > click the agent's row - the Agent Details drawer lists 'Agent ID'.")
        agent_id = agent_txt.strip() or aopts.get(pick, "")
        # once the widget exists its state wins anyway; not passing value= then avoids Streamlit's
        # "default value + Session State" warning when a caller (Add test F5) syncs the IP via session state
        ip_value = {} if (prefix + "ip") in ss else {"value": str(cur.get("ipAddress") or default_ip)}
        ip = n1.text_input("Device IP the agent should poll", key=prefix + "ip", **ip_value,
                           help="NMS `ipAddress` - the device's address as the agent can reach it.")
        copts = credential_options(creds)
        cpick = n2.selectbox("SNMP credential (from the Credentials Vault)", ["(none - ping only)"] + copts, key=prefix + "cred",
                             index=(1 + copts.index(cur_snmp["credentialName"]) if cur_snmp.get("credentialName") in copts else 0))
        ctxt = n2.text_input("Credential name (only if not in the list)", value="" if cpick != "(none - ping only)" else str(cur_snmp.get("credentialName") or ""),
                             key=prefix + "cred_txt")
        cred = ctxt.strip() or ("" if cpick.startswith("(none") else cpick)
        o1, o2 = st.columns(2)
        port = o1.text_input("SNMP port (optional, default 161)", value=str(cur_snmp.get("port") or ""), key=prefix + "port")
        timeout = o2.text_input("SNMP timeout (optional, default 2s)", value=str(cur_snmp.get("timeout") or ""), key=prefix + "timeout",
                                placeholder="2s")
        with st.expander("Streaming telemetry (optional)"):
            t1, t2, t3 = st.columns(3)
            st_cred = t1.text_input("ST credential name", value=str(cur_st.get("credentialName") or ""), key=prefix + "st_cred")
            st_port = t2.text_input("ST port (default 6030)", value=str(cur_st.get("port") or ""), key=prefix + "st_port")
            st_timeout = t3.text_input("ST timeout (default 2s)", value=str(cur_st.get("timeout") or ""), key=prefix + "st_to")
            st_secure = st.checkbox("Use SSL for streaming telemetry", value=bool(cur_st.get("secure")), key=prefix + "st_sec")
        return build_nms_config(agent_id, ip, cred, port, timeout, st_cred, st_port, st_timeout, st_secure)

    def act_add_device() -> None:
        st.subheader("Add a device")
        st.caption(f"Registers a router/switch/firewall that sends flow to Kentik "
                   f"(POST {DEVICES_PATH}, Kentik v6 Device API).")
        if not need_client():
            return
        plans, sites, devices = get_list("plans"), get_list("sites"), get_list("devices")
        for k in ("plans", "sites"):
            if list_error(k):
                st.warning(list_error(k))
        refresh_button(["plans", "sites", "devices"], "ad_refresh")

        c1, c2 = st.columns(2)
        name = c1.text_input("Device name *", key="ad_name", placeholder="edge_rtr_01",
                             help="Docs: 4-60 chars; letters, numbers, underscores.")
        sub_choice = c2.selectbox("Device subtype *", ROUTER_SUBTYPES + ["(other - type below)"], key="ad_sub")
        subtype = sub_choice
        if sub_choice.startswith("(other"):
            subtype = c2.text_input("Custom subtype", key="ad_sub_custom")
        desc = st.text_input("Description (optional, max 128)", key="ad_desc")

        c3, c4 = st.columns(2)
        popts = plan_options(plans)
        if popts:
            plan_label = c3.selectbox("Plan *", list(popts), key="ad_plan")
            plan_id = popts[plan_label]
        else:
            plan_id = c3.number_input("Plan ID * (could not load plans)", min_value=0, step=1, key="ad_plan_manual") or None
        sopts = site_options(sites)
        site_label = c4.selectbox("Site (optional)", list(sopts), key="ad_site")
        site_id = sopts[site_label]

        c5, c6 = st.columns(2)
        ips_text = c5.text_area("Sending IP(s) *", key="ad_ips", height=90, placeholder="192.0.2.11",
                                help="The address(es) the device sends flow from. One per line or comma-separated. "
                                     "An IP can only belong to one Kentik device.")
        sample = c6.number_input("Flow sample rate *  (1 in N packets)", min_value=1, value=1000, step=1, key="ad_rate",
                                 help="Must match what is configured on the device.")
        template = c6.text_input("Monitoring template ID (optional)", key="ad_tmpl", placeholder="e.g. 12345",
                                 help=MONITORING_TEMPLATE_HELP)
        c6.caption("IDs: portal > Network Monitoring System > Devices > Manage > Monitoring Templates. "
                   "Blank = default ('Everything').")

        st.markdown("**SNMP** - what shows up in the device's settings (*classic* SNMP polling)")
        mode = st.radio("SNMP polling", ["SNMP v1/v2c", "SNMP v3", "Flow only (no SNMP)"], horizontal=True, key="ad_snmp_mode",
                        help="'Flow only' sends no SNMP settings at all, so Kentik shows no SNMP info for the device.")
        snmp_ip, community, v3, minimize = "", "", None, False
        if mode != "Flow only (no SNMP)":
            s1, s2 = st.columns(2)
            snmp_ip = s1.text_input("SNMP IP (blank = first sending IP)", key="ad_snmp_ip", placeholder="192.0.2.11")
            minimize = s2.checkbox("Minimize SNMP polling", key="ad_min",
                                   help="Unchecked: standard polling of interface counters. Checked: counters not polled.")
            if mode == "SNMP v1/v2c":
                community = st.text_input("SNMP community *", type="password", key="ad_comm")
            else:
                v3 = snmp_v3_inputs("ad_", st.columns(2))
        flow_cred = st.text_input("Flow SNMP credential name (optional)", key="ad_flowcred",
                                  help="flowSnmpCredentialName: a Credentials Vault name for flow-device SNMP, as an alternative "
                                       "to typing a community. Leave blank unless you use it.")
        use_nms = st.checkbox("Also monitor with Kentik NMS (Network Monitoring System)", key="ad_nms_on",
                              help="Adds the `nms` block: an agent + SNMP credential. Required for the device to appear under "
                                   "Network Monitoring System > Devices and for a monitoring template to apply.")
        nms, nms_errs = None, []
        if use_nms:
            first_ip = (parse_ips(ips_text) or [""])[0]
            nms, nms_errs = nms_inputs("ad_n_", None, snmp_ip.strip() or first_ip)
            if not nms and not nms_errs:
                nms_errs = ["NMS: choose an agent and enter the device IP."]

        bgp_type, bgp_ip, bgp_ip6, bgp_asn, bgp_pw, bgp_dev = "none", "", "", "", "", None
        with st.expander("BGP (optional)"):
            bgp_type = st.selectbox("BGP type", ["none", "device", "other_device"], key="ad_bgp",
                                    help="none = generic IP/ASN mapping; device = peer with the device; "
                                         "other_device = share another device's routing table")
            if bgp_type == "device":
                b1, b2 = st.columns(2)
                bgp_ip = b1.text_input("Neighbor IPv4", key="ad_bgp_ip")
                bgp_ip6 = b2.text_input("Neighbor IPv6", key="ad_bgp_ip6")
                bgp_asn = b1.text_input("Neighbor ASN", key="ad_bgp_asn")
                bgp_pw = b2.text_input("BGP MD5 password (optional)", type="password", key="ad_bgp_pw")
            elif bgp_type == "other_device":
                dopts = device_options(devices)
                dl = st.selectbox("Share BGP table of device", list(dopts) or ["(none loaded)"], key="ad_bgp_dev")
                bgp_dev = dopts.get(dl)

        if not name:
            st.info("Fill in the form; the request preview appears here.")
            return
        req, errors, warnings = build_device_create(
            name=name.strip(), subtype=(subtype or "").strip(), sending_ips=parse_ips(ips_text), sample_rate=sample,
            plan_id=plan_id, site_id=site_id, description=desc, snmp_ip=snmp_ip.strip(), snmp_community=community,
            snmp_v3=v3, minimize_snmp=minimize, bgp_type=bgp_type, bgp_neighbor_ip=bgp_ip.strip(),
            bgp_neighbor_ip6=bgp_ip6.strip(), bgp_neighbor_asn=bgp_asn.strip(), bgp_password=bgp_pw,
            use_bgp_device_id=bgp_dev, monitoring_template_id=template, nms=nms, flow_snmp_credential=flow_cred)
        if mode == "SNMP v1/v2c" and not community and not flow_cred:
            errors = list(errors) + ["Enter the SNMP community (or pick 'Flow only' if this device should not be polled)."]
            req = None
        errors = list(nms_errs) + list(errors or [])
        if nms_errs:
            req = None
        if name and name.strip().lower() in {str(d.get("deviceName", "")).lower() for d in devices}:
            warnings.append("A device with this name already exists in your tenant.")
        owners = {ip: d.get("deviceName") for d in devices for ip in d.get("sendingIps") or []}
        for ip in parse_ips(ips_text):
            if ip in owners:
                warnings.append(f"IP {ip} is already sending flow to device '{owners[ip]}' - Kentik will likely reject this.")
        send_section([req] if req else [], "ad", errors, warnings, "Send: add device", refresh=["devices"])

    def act_add_test_f5() -> None:
        st.subheader("Add test F5 (simulator)")
        st.caption(f"Adds a device for the f5sim fake F5 BIG-IP i10800 (POST {DEVICES_PATH}, Kentik v6 Device API): "
                   "classic SNMP v2c plus Kentik NMS polling by a Universal agent. Start f5sim first "
                   "(start-f5sim.bat on Windows, or python3 f5sim.py --community kentiklab).")
        if not need_client():
            return
        plans, sites, devices = get_list("plans"), get_list("sites"), get_list("devices")
        for k in ("plans", "sites"):
            if list_error(k):
                st.warning(list_error(k))
        refresh_button(["plans", "sites", "devices", "agents", "credentials"], "tf_refresh")
        if "tf_ip" not in ss:
            ss["tf_ip"] = detect_local_ipv4()
        c1, c2 = st.columns(2)
        sim_ip = c1.text_input("Simulator IP *", key="tf_ip",
                               help="The IPv4 of the computer running f5sim (prefilled with this computer's address). "
                                    "Used as the sending IP, the classic SNMP IP and the NMS poll address.")
        name = c2.text_input("Device name *", value=TEST_F5_NAME, key="tf_name",
                             help="Letters, numbers and underscores only. Use bigip_lab_02 for a second sim.")
        c3, c4 = st.columns(2)
        popts = plan_options(plans)
        if popts:
            plan_label = c3.selectbox("Plan *", list(popts), key="tf_plan")
            plan_id = popts[plan_label]
        else:
            plan_id = c3.number_input("Plan ID * (could not load plans)", min_value=0, step=1, key="tf_plan_manual") or None
        sopts = site_options(sites)
        site_id = sopts[c4.selectbox("Site (optional)", list(sopts), key="tf_site")]
        c5, c6 = st.columns(2)
        sample = c5.number_input("Flow sample rate", min_value=1, value=TEST_F5_SAMPLE_RATE, step=1, key="tf_rate",
                                 help="Required by Kentik for every device; f5sim sends no flow.")
        community = c6.text_input("Classic SNMP v2c community", value=TEST_F5_COMMUNITY, type="password", key="tf_comm",
                                  help="Must match f5sim's --community (default in start-f5sim.bat: kentiklab).")
        st.markdown("**Kentik NMS** - the agent that polls the simulator, and the SNMP credential it uses")
        st.info(TEST_F5_CREDENTIAL_HELP)
        # keep the NMS poll address in step with the simulator IP unless the user changed it on purpose
        last_ip = ss.get("_tf_last_ip")
        if "tf_n_ip" in ss and ss["tf_n_ip"] in ("", last_ip) and (sim_ip or "").strip() != last_ip:
            ss["tf_n_ip"] = (sim_ip or "").strip()
        ss["_tf_last_ip"] = (sim_ip or "").strip()
        nms, nms_errs = nms_inputs("tf_n_", None, (sim_ip or "").strip())
        creds = ss.get("_lists", {}).get("credentials", {}).get("items", [])
        if creds and not any("V2C" in str(c.get("type", "")).upper() for c in creds):
            st.warning("No SNMP v2c credential was found in your Credentials Vault. Create one with community "
                       "'kentiklab' first, then click Refresh lists.")
        snmp = (nms or {}).get("snmp") or {}
        nms_ip = (nms or {}).get("ipAddress") or ""
        if not (sim_ip or "").strip():
            st.info("Enter the simulator IP; the request preview appears here.")
            return
        req, errors, warnings = build_test_f5_device(
            sim_ip=sim_ip, plan_id=plan_id, agent_id=(nms or {}).get("agentId", ""),
            snmp_credential=snmp.get("credentialName", ""), name=name, sample_rate=sample, community=community,
            site_id=site_id, snmp_port=snmp.get("port", ""), snmp_timeout=snmp.get("timeout", ""))
        if nms_errs:
            errors, req = list(nms_errs) + [e for e in errors if not e.startswith("NMS:")], None
        if req is not None and nms_ip and nms_ip != sim_ip.strip():
            req.body["device"]["nms"]["ipAddress"] = nms_ip
            warnings.append(f"The NMS poll address ({nms_ip}) differs from the simulator IP ({sim_ip.strip()}).")
        if name and name.strip().lower() in {str(d.get("deviceName", "")).lower() for d in devices}:
            warnings.append("A device with this name already exists in your tenant - use another name (e.g. bigip_lab_02).")
        owners = {ip: d.get("deviceName") for d in devices for ip in d.get("sendingIps") or []}
        if sim_ip.strip() in owners:
            warnings.append(f"IP {sim_ip.strip()} already belongs to device '{owners[sim_ip.strip()]}' - Kentik will likely reject this.")
        send_section([req] if req else [], "tf", errors, warnings, "Send: add test F5", refresh=["devices"])

    def act_add_site() -> None:
        st.subheader("Add a site")
        st.caption(f"POST {SITES_PATH} (Kentik v6 Site API) - a site is a named location that devices can be grouped under.")
        if not need_client():
            return
        sites = get_list("sites")
        c1, c2, c3, c4 = st.columns([2, 2, 1, 1])
        name = c1.text_input("Site name *", key="as_name", placeholder="Austin DC")
        stype = c2.selectbox("Site type *", SITE_TYPES, index=len(SITE_TYPES) - 1, key="as_type",
                             format_func=lambda s: s.replace("SITE_TYPE_", "").replace("_", " ").title())
        lat = c3.number_input("Latitude *", min_value=-90.0, max_value=90.0, value=0.0, format="%.6f", key="as_lat")
        lon = c4.number_input("Longitude *", min_value=-180.0, max_value=180.0, value=0.0, format="%.6f", key="as_lon")
        with st.expander("Postal address (optional - street, city and country are all needed if you fill it in)"):
            a1, a2, a3 = st.columns(3)
            addr = a1.text_input("Street address", key="as_addr")
            city = a2.text_input("City", key="as_city")
            country = a3.text_input("Country (name or code)", key="as_country")
            a4, a5 = st.columns(2)
            region_t = a4.text_input("Region / state (optional)", key="as_region")
            postal = a5.text_input("Postal code (optional)", key="as_postal")
        if not name:
            st.info("Enter a site name to see the preview.")
            return
        req, errors = build_site_create(name.strip(), lat, lon, stype, addr, city, country, region_t, postal)
        warnings = []
        if name.strip().lower() in {str(s.get("title", "")).lower() for s in sites}:
            warnings.append("A site with this name already exists.")
        send_section([req] if req else [], "as", errors, warnings, "Send: add site", refresh=["sites"])

    def act_create_label() -> None:
        st.subheader("Create a label")
        st.caption(f"POST {LABELS_PATH} (Kentik v6 Label API) - creates a label you can then apply to devices.")
        if not need_client():
            return
        labels = get_list("labels")
        c1, c2 = st.columns([3, 1])
        name = c1.text_input("Label name *", key="cl_name", help="Max 100 characters.")
        color = c2.color_picker("Color", DEFAULT_LABEL_COLOR, key="cl_color")
        desc = st.text_input("Description (optional)", key="cl_desc")
        if not name:
            st.info("Enter a label name to see the preview.")
            return
        req, errors = build_label_create(name.strip(), color, desc.strip())
        if name.strip().lower() in {str(l.get("name", "")).lower() for l in labels}:
            errors.append("A label with this name already exists - use 'Add labels to devices' instead.")
        send_section([req] if (req and not errors) else [], "cl", errors, [], "Send: create label", refresh=["labels"])

    def label_plan_ui(plan: LabelPlan, key: str) -> None:
        for p in plan.problems:
            st.error(p)
        if not plan.puts and not plan.creates:
            return
        st.markdown("#### Plan (dry run - nothing sent yet)")
        if plan.creates:
            st.write("New labels to create: " + ", ".join(f"`{n}`" for n, _ in plan.creates))
        table([{
            "device": p.device_name, "id": p.device_id,
            "current labels": len(p.existing_ids),
            "adding": len(p.add_ids) + len(p.add_new_names),
            "result": "will change" if p.changed else p.skipped_reason or "no change",
        } for p in plan.puts])
        reqs = plan.requests()
        if not reqs:
            st.info("Nothing to change.")
            return
        st.caption("Kentik's label call replaces a device's whole label set, so each body below contains the device's "
                   "current label IDs plus the new ones (the app re-reads each device right before sending). "
                   "Nothing is removed.")
        show_preview(reqs)
        if st.button(f"Send {len(reqs)} request(s)", key=f"{key}_send", type="primary"):
            rows = execute_label_plan(client, plan)
            table(rows)
            good = sum(1 for r in rows if r["result"] == "ok")
            bad = sum(1 for r in rows if r["status"] and r["result"] != "ok")
            (st.success if not bad else st.warning)(f"{good} succeeded, {bad} failed.")
            get_list("devices", force=True)
            get_list("labels", force=True)

    def act_add_labels() -> None:
        st.subheader("Add labels to devices (merge)")
        st.caption("Adds labels while keeping each device's existing labels. Missing labels are created first.")
        if not need_client():
            return
        devices, labels = get_list("devices"), get_list("labels")
        for k in ("devices", "labels"):
            if list_error(k):
                st.error(list_error(k))
        refresh_button(["devices", "labels"], "al_refresh")
        color = st.color_picker("Color for any NEW labels", DEFAULT_LABEL_COLOR, key="al_color")
        mode = st.radio("How do you want to choose?", ["Pick devices and labels", "Upload a CSV"], horizontal=True, key="al_mode")
        if mode == "Pick devices and labels":
            dopts = device_options(devices)
            chosen = st.multiselect("Devices", list(dopts), key="al_devs")
            lopts = [l.get("name") for l in labels]
            have = st.multiselect("Existing labels to add", lopts, key="al_labs")
            new = st.text_input("New labels to create and add (comma-separated)", key="al_new")
            names = have + [n.strip() for n in new.split(",") if n.strip()]
            if not chosen or not names:
                st.info("Choose at least one device and one label.")
                return
            assignments = {str(dopts[c]): names for c in chosen}
            label_plan_ui(plan_label_merge(devices, labels, assignments, color), "al")
        else:
            st.download_button("Download CSV template", LABELS_CSV_TEMPLATE, "labels_template.csv", "text/csv")
            st.caption("Columns: device_name, labels (separate several labels with ;).")
            up = st.file_uploader("CSV file", type=["csv"], key="al_csv")
            if not up:
                return
            assignments, problems = parse_label_csv(read_csv_text(up.getvalue()))
            for p in problems:
                st.warning(p)
            if assignments:
                label_plan_ui(plan_label_merge(devices, labels, assignments, color), "alcsv")

    def act_bulk_devices() -> None:
        st.subheader("Bulk add devices from CSV")
        st.caption("Step 1: upload and run a dry run (validates and checks your tenant; sends nothing). "
                   "Step 2: apply. Each device is created with its own POST so errors are reported per device.")
        if not need_client():
            return
        plans, sites, devices = get_list("plans"), get_list("sites"), get_list("devices")
        st.download_button("Download CSV template", DEVICE_CSV_TEMPLATE, "devices_template.csv", "text/csv")
        st.caption("Required columns: device_name, sending_ips. Optional: device_subtype, device_sample_rate, plan "
                   "(name or id), site (name or id), device_description, device_snmp_ip, device_snmp_community, "
                   "minimize_snmp, monitoring_template_id, flow_snmp_credential_name. NMS (leave blank for a classic flow device): "
                   "nms_agent_id, nms_ip_address, nms_snmp_credential, nms_snmp_port, nms_snmp_timeout, nms_st_credential, "
                   "nms_st_port, nms_st_timeout, nms_st_secure. Separate several IPs with ;")
        c1, c2, c3, c4, c5 = st.columns(5)
        popts = plan_options(plans)
        dp_label = c1.selectbox("Default plan (rows with no plan)", ["(none)"] + list(popts), key="bd_plan")
        default_plan = popts.get(dp_label)
        default_rate = c2.number_input("Default sample rate", min_value=1, value=1000, key="bd_rate")
        default_sub = c3.selectbox("Default subtype", ROUTER_SUBTYPES, key="bd_sub")
        default_tmpl = c4.text_input("Default monitoring template ID", key="bd_tmpl", help=MONITORING_TEMPLATE_HELP)
        show_picker_status("agents", "bd_")
        aopts = agent_options(get_list("agents"))
        da_label = c5.selectbox("Default NMS agent", ["(none)"] + list(aopts), key="bd_agent",
                                help="Used for rows that fill any nms_* column but leave nms_agent_id blank.")
        default_agent = aopts.get(da_label)
        up = st.file_uploader("Devices CSV", type=["csv"], key="bd_csv")
        if not up:
            return
        text = read_csv_text(up.getvalue())
        sig = (up.name, hash(text), default_plan, default_rate, default_sub, default_tmpl, default_agent, len(devices))
        if st.button("Run dry run", key="bd_dry"):
            ss["_bd_ok"] = sig
        if ss.get("_bd_ok") != sig:
            st.info("Click 'Run dry run' to validate this file.")
            return
        rows = plan_bulk_devices(text, plans, sites, devices, default_plan, default_rate, default_sub, default_tmpl,
                                 default_agent)
        st.markdown("#### Dry run result")
        table([{"row": r["row"], "device": r["name"], "action": r["action"],
                "notes": "; ".join(r["messages"])} for r in rows])
        todo = [r for r in rows if r["action"] == "create"]
        n_err = sum(1 for r in rows if r["action"] == "error")
        n_skip = sum(1 for r in rows if r["action"] == "skip")
        st.write(f"**{len(todo)}** to create, **{n_skip}** skipped (already exist), **{n_err}** with errors.")
        if not todo:
            return
        with st.expander(f"Preview all {len(todo)} request(s)"):
            show_preview([r["request"] for r in todo])
        if n_err:
            st.warning("Rows with errors will NOT be sent. Fix the CSV and re-upload, or continue with the valid rows.")
        if st.button(f"Apply: create {len(todo)} device(s)", key="bd_apply", type="primary"):
            results = []
            bar = st.progress(0.0)
            for i, r in enumerate(todo, start=1):
                res = client.send(r["request"])
                results.append({"row": r["row"], "device": r["name"], "status": res.status,
                                "result": "created" if res.ok else res.error})
                bar.progress(i / len(todo))
                if res.status in (401, 403):
                    results.append({"row": "", "device": "stopped", "status": res.status,
                                    "result": hint_for_status(res.status)})
                    break
            table(results)
            ok = sum(1 for x in results if x["result"] == "created")
            (st.success if ok == len(todo) else st.warning)(f"{ok} of {len(todo)} created.")
            ss.pop("_bd_ok", None)
            get_list("devices", force=True)

    def act_update_device() -> None:
        st.subheader("Update a device (sample rate / SNMP / monitoring template)")
        st.caption(f"PUT {DEVICES_PATH}/{{id}} (Kentik v6 Device API). v6 replaces the whole device, so the app reads the "
                   "device first, merges your changes into it, and sends the FULL merged object - see the preview.")
        if not need_client():
            return
        devices = get_list("devices")
        if list_error("devices"):
            st.error(list_error("devices"))
        refresh_button(["devices"], "ud_refresh")
        dopts = device_options(devices)
        if not dopts:
            st.info("No devices loaded.")
            return
        choice = st.selectbox("Device", list(dopts), key="ud_dev")
        dev_id = dopts[choice]
        cache = ss.setdefault("_dev_cur", {})
        if st.button("↻ Re-read this device from Kentik", key="ud_reread") or dev_id not in cache:
            got = client.send(get_device_request(dev_id))
            cache[dev_id] = (got.ok, unwrap_one(got.data, "device") if got.ok else {}, got.error)
        ok, cur, err = cache[dev_id]
        if not ok:
            st.error(f"Could not read the device: {err}")
            return
        k = f"ud_{dev_id}_"
        try:
            cur_rate = int(float(cur.get("deviceSampleRate") or 1))
        except (TypeError, ValueError):
            cur_rate = 1
        c1, c2, c3 = st.columns(3)
        rate = c1.number_input("Sample rate", min_value=1, value=max(cur_rate, 1), key=k + "rate")
        desc = c2.text_input("Description", value=cur.get("deviceDescription") or "", key=k + "desc")
        cur_tmpl = str(cur.get("monitoringTemplateId") or "")
        tmpl = c3.text_input("Monitoring template ID", value=cur_tmpl, key=k + "tmpl", help=MONITORING_TEMPLATE_HELP)
        s1, s2, s3 = st.columns(3)
        snmp_ip = s1.text_input("SNMP IP", value=cur.get("deviceSnmpIp") or "", key=k + "ip")
        comm = s2.text_input("SNMP community (re-enter to set/keep)", type="password", key=k + "comm",
                             help="Kentik does not return the stored community, and a v6 update replaces the whole "
                                  "device. Re-enter it if this device uses SNMP v1/v2c.")
        mini = s3.selectbox("Minimize SNMP", ["(no change)", "true", "false"], key=k + "mini")
        use_v3 = st.checkbox("Switch to / change SNMP v3", key=k + "v3")
        v3 = snmp_v3_inputs(k, st.columns(2)) if use_v3 else None
        cur_nms = cur.get("nms") or {}
        set_nms = st.checkbox("Set / change NMS monitoring (agent + SNMP credential)" + (" - currently configured" if cur_nms else
                                                                                      " - currently NOT an NMS device"),
                              key=k + "nms_on", help="Adds or replaces the `nms` block. Needed for the device to appear under "
                              "Network Monitoring System > Devices and for a monitoring template to apply.")
        nms_new, nms_errs = None, []
        if set_nms:
            nms_new, nms_errs = nms_inputs(k + "n_", cur_nms, snmp_ip.strip() or (cur.get("sendingIps") or [""])[0])
            if not nms_new and not nms_errs:
                nms_errs = ["NMS: choose an agent and enter the device IP."]
        flow_cred = st.text_input("Flow SNMP credential name", value=cur.get("flowSnmpCredentialName") or "", key=k + "fcred")
        changes: Dict[str, Any] = {}
        if rate != cur_rate:
            changes["deviceSampleRate"] = int(rate)
        if desc != (cur.get("deviceDescription") or ""):
            changes["deviceDescription"] = desc
        if snmp_ip.strip() != (cur.get("deviceSnmpIp") or ""):
            changes["deviceSnmpIp"] = snmp_ip.strip()
        if comm:
            changes["deviceSnmpCommunity"] = comm
        if mini != "(no change)":
            changes["minimizeSnmp"] = mini == "true"
        if v3:
            changes["deviceSnmpV3Conf"] = v3
        if nms_new:
            changes["nms"] = nms_new
        if flow_cred.strip() != (cur.get("flowSnmpCredentialName") or ""):
            changes["flowSnmpCredentialName"] = flow_cred.strip()
        if tmpl.strip() != cur_tmpl and tmpl.strip():
            changes["monitoringTemplateId"] = tmpl.strip()
        elif not tmpl.strip() and cur_tmpl:
            st.caption("The template can be changed here but not cleared; enter a different ID or change it in the portal.")
        for e in nms_errs:
            st.error(e)
        if nms_errs:
            return
        if not changes:
            st.info("Change a field to see the preview.")
            return
        req, errors, warnings = build_device_update(cur, changes)
        for e in errors:
            st.error(e)
        for w in warnings:
            st.warning(w)
        if errors or not req:
            return
        facts, notes = snmp_nms_report(cur)
        with st.expander("Current SNMP / NMS state of this device (from Kentik)"):
            for n in notes:
                st.warning(n)
            table(facts)
        show_preview([req])
        if st.button("Send: update device", key="ud_send", type="primary"):
            put, got, msg = execute_device_update(client, dev_id, changes, expected_body=req.body)
            if put is None:
                st.error(msg)
                if got.ok is False:
                    show_result(got)
            else:
                show_result(put)
                if put.ok:
                    cache.pop(dev_id, None)
                    get_list("devices", force=True)

    # ===================== Advanced / raw ===================== #
    def raw_tab() -> None:
        st.subheader("Advanced / raw request")
        st.caption(f"Postman-style: any method and path on Kentik's v6 APIs ({base}). "
                   "Specs: github.com/kentik/api-schema-public.")
        c1, c2 = st.columns([1, 5])
        method = c1.selectbox("Method", ["GET", "POST", "PUT", "PATCH", "DELETE"], key="raw_method")
        path = c2.text_input("Path (relative to the API base)", value=PLANS_PATH, key="raw_path",
                             help="e.g. /device/v202504beta2/device, /site/v202509/sites, /label/v202210/labels, "
                                  "/kagent/v202401/agents")
        body_text = st.text_area("JSON body", height=180, key="raw_body", placeholder='{"labels": [{"id": 1}]}',
                                 disabled=method in ("GET", "DELETE"))
        p = path.strip()
        if p and not p.startswith("/"):
            p = "/" + p
        errors: List[str] = []
        body = None
        if "://" in p or p.startswith("//"):
            errors.append("Use a path only (like /devices). Full URLs are not allowed so your token can only go to Kentik.")
        if body_text.strip() and method not in ("GET", "DELETE"):
            try:
                body = json.loads(body_text)
            except ValueError as e:
                errors.append(f"Body is not valid JSON: {e}")
        if not need_client():
            return
        confirm = True
        if method == "DELETE":
            confirm = st.checkbox("I understand DELETE removes data in my Kentik tenant", key="raw_del_ok")
        if method in ("PUT", "POST"):
            st.caption("Reminder: v6 PUT replaces the whole object - GET it first and send the complete body.")
        if errors:
            for e in errors:
                st.error(e)
            return
        req = ApiRequest(method, p, body)
        show_preview([req])
        if st.button("Send", key="raw_send", type="primary", disabled=not confirm):
            show_result(client.send(req))

    # ===================== layout ===================== #
    ACTIONS: Dict[str, Callable[[], None]] = {
        "Read - List devices": lambda: act_list("devices", "List devices"),
        "Read - List plans": lambda: act_list("plans", "List plans"),
        "Read - List sites": lambda: act_list("sites", "List sites"),
        "Read - List labels": lambda: act_list("labels", "List labels"),
        "Read - Show one device": act_show_device,
        "Write - Add a device": act_add_device,
        "Write - Add test F5 (simulator)": act_add_test_f5,
        "Write - Add a site": act_add_site,
        "Write - Create a label": act_create_label,
        "Write - Add labels to devices (merge)": act_add_labels,
        "Write - Bulk add devices (CSV)": act_bulk_devices,
        "Write - Update a device (sample rate / SNMP / template)": act_update_device,
    }
    st.html(banner_html(APP_VERSION))
    tab_actions, tab_raw = st.tabs(["Actions", "Advanced / raw"])
    with tab_actions:
        choice = st.selectbox("Action", list(ACTIONS), key="action")
        if choice.startswith("Write"):
            st.caption("Write action: you will see a preview first, and nothing is sent until you click Send.")
        ACTIONS[choice]()
    with tab_raw:
        raw_tab()


def _theme_changed() -> None:  # pragma: no cover - UI callback
    import streamlit as st
    choice = st.session_state.get("theme_choice", "")
    st.session_state["theme_mode"] = "Light" if "Light" in choice else "Dark"


def _in_streamlit() -> bool:
    try:
        from streamlit.runtime import exists
        return bool(exists())
    except Exception:
        return False


def launch() -> None:  # pragma: no cover - convenience launcher
    """`py kentik_api_helper.py` -> starts the app on a free local port and opens the browser."""
    import socket
    import sys
    import threading
    import webbrowser

    here = os.path.dirname(os.path.abspath(__file__))
    os.chdir(here)                                   # so .streamlit/config.toml is found
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    os.environ["STREAMLIT_SERVER_HEADLESS"] = "true"          # no first-run email prompt
    os.environ["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
    url = f"http://localhost:{port}"
    threading.Timer(3.0, lambda: webbrowser.open(url)).start()
    print(f"Kentik API Helper is starting at {url}  (press Ctrl+C or close this window to stop)")
    from streamlit.web import cli as stcli
    sys.argv = ["streamlit", "run", os.path.join(here, "kentik_api_helper.py"), "--server.port", str(port)]
    sys.exit(stcli.main())


if __name__ == "__main__":
    if _in_streamlit():
        main()
    else:
        launch()
