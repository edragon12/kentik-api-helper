# Kentik API Helper

A small, local, Postman-style web app for the **Kentik REST APIs (latest v6 versions)**. Pick an action from a dropdown,
fill in a form, review the exact request, then click **Send**. It runs only on your computer.

> **Version 2.5** improves the **NMS agent picker**: every Universal agent is listed (none filtered out, Down ones
> included), each entry shows the agent's name as the portal shows it (falling back to its host name), Up/Down status,
> ID and capabilities, and Up + NMS/SNMP-capable agents come first. The typed-ID box is now clearly secondary
> (**Agent ID (only if not in the list)**). If the agent or credential list fails or is empty, a clear message shows the
> HTTP status and a hint, with **Refresh** buttons and a masked **Show raw ... response** expander.
>
> **Version 2.4** adds **Write - Add test F5 (simulator)**. It prefills a device for the `f5sim` fake F5 BIG-IP
> SNMP agent, so you can try Kentik NMS without a real F5. See *Add test F5 (simulator)* below. No existing action changed.
>
> **Version 2.3** makes sure every call uses the **newest published version** of its Kentik v6 API (re-checked against a
> fresh copy of github.com/kentik/api-schema-public) and removes the old options: the **Advanced / raw** tab no longer has an
> API-version selector (it only talks to the v6 host), and the credential dropdown no longer falls back to an older credential API (it uses the newest one,
> or you type the credential name). No request that the app builds has changed shape.
>
> **Version 2.2** adds color and a **Dark / Light** switch in the sidebar (dark by default): a purple header banner,
> a colored sidebar, colored method badges in the preview (GET green, POST blue, PUT orange, DELETE red) and clearly
> colored success / error / warning messages. Looks only - no API behaviour changed.
> **Version 2.1** fixes "added the device but no SNMP info": SNMP is now on by default in *Add device*, a blank SNMP IP
> falls back to the first sending IP, there is an optional **NMS** section (agent + SNMP credential), and *Show one device*
> explains what is missing. See *SNMP and NMS* below. **Version 2.0** moved every action to the current v6 APIs and added the optional **Monitoring template ID**. See *API versions used* (section 6) and *Upgrading from 1.x* (section 8).

**What you can do**

| Read | Write (always preview first) | Other |
|---|---|---|
| List devices, plans, sites, labels | Add a device (flow-only, SNMP v1/v2c or v3, optional BGP, optional NMS agent + credential, optional monitoring template) | **Advanced / raw** tab: any method, path and JSON body on Kentik's v6 APIs |
| Show one device | Add a site (with type and optional address) | |
| | Create a label | |
| | Add labels to devices (merges - never removes existing labels) | |
| | Bulk add devices from a CSV (dry run first) | |
| | Update a device's sample rate, SNMP settings, NMS monitoring, description or monitoring template | |

Dropdowns (plans, sites, devices, labels) are filled live from *your* Kentik tenant.

---

## Screenshots

The **Add a device** screen in both themes. Dark mode is the default. Both images use example data (a sample device and a masked token), not a live tenant.

| Dark mode (default) | Light mode |
|:---:|:---:|
| ![Kentik API Helper in dark mode (the default): the Add a device form filled with example data for device aux_edge_rtr01, and a preview of the POST that would be sent, with the API token masked.](screenshot-dark.png) | ![Kentik API Helper in light mode: the same Add a device form with example data for device aux_edge_rtr01, and a preview of the POST that would be sent, with the API token masked.](screenshot-light.png) |
| *Dark mode (default). Example data.* | *Light mode. Example data.* |

---

## 1. Set up

You need Python 3.9 or newer and an internet connection. Nothing else.

### Windows

Easiest: **double-click `run.bat`**. The first run creates a private environment inside this folder and installs two
packages (Streamlit and Requests); after that it starts in a few seconds and opens your browser.

Or from PowerShell / Command Prompt in this folder:

```
py -m pip install -r requirements.txt
py kentik_api_helper.py
```

> Use `py`, not `python`. On many Windows PCs `python` opens the Microsoft Store instead (the "Store alias").
> No Python yet? `winget install Python.Python.3.12`, then open a **new** terminal.

If you prefer Streamlit's own command, `py -m streamlit run kentik_api_helper.py` also works (run it from this folder).
The first time, Streamlit may ask for an email address for its newsletter - just press Enter. `py kentik_api_helper.py`
and `run.bat` skip that question.

### Mac / Linux

```
chmod +x run.sh     # first time only
./run.sh
```

or `python3 -m pip install -r requirements.txt && python3 kentik_api_helper.py`.

The app opens at a local address such as `http://localhost:51234`. Close the terminal window (or press Ctrl+C) to stop it.

---

## 2. Get a Kentik API token

1. Log in to the Kentik portal (US: portal.kentik.com, EU: portal.kentik.eu).
2. Open the **User Profile** menu (top right) and go to the **Authentication** tab.
3. Copy your **API Token**.

In the app's sidebar enter: your Kentik **email**, the **API token** (masked), and the **region** (US or EU - it must match
the portal you log in to). Click **Test connection**. You can also pre-fill them with the environment variables
`KENTIK_EMAIL` and `KENTIK_API_TOKEN` before starting the app.

**Roles:** reading works for any user. Changing things (adding devices, sites, labels) needs an Admin-level Kentik user -
Member users get a 403.

---

## 3. Using the actions

Choose an action from the **Action** dropdown on the **Actions** tab.

* **Read actions** show a table (with CSV download) and the raw JSON. Click *Load*.
* **Write actions** show a live **Preview request** (method, URL, JSON body; your token is always hidden, and SNMP
  communities / passphrases / BGP passwords are masked). Nothing is sent until you click the **Send** button.
  Responses show the HTTP status and the returned JSON. A `429 Too Many Requests` is retried automatically.

### Add a device
Fill in the name, subtype (usually `router`), plan, optional site, the **sending IP(s)** the device exports flow from,
and the **flow sample rate** (must match the device configuration). Choose *Flow only*, *SNMP v1/v2c* or *SNMP v3*.
Notes from the Kentik documentation: a sending IP can belong to only one Kentik device; device names are 4-60 characters
of letters, numbers and underscores (the app warns about other characters but lets the API decide).

**Monitoring template ID (optional).** In the Kentik portal this is the *Monitoring Template* (Network Monitoring System >
Devices > Manage > Monitoring Templates) that decides what SNMP data is collected from the device. Enter its **numeric ID**
and the app sends it as `monitoringTemplateId`. Leave it blank and Kentik assigns the default (**"Everything"**). Two things
to know: (1) Kentik's API has **no call that lists templates**, so there can be no name dropdown - copy the ID from the
portal (it is in the template's URL / details); (2) the field exists only in the v6 device API, which is why v6 is required
for it.

### Add test F5 (simulator)
This action adds a device for **f5sim**, a fake F5 BIG-IP i10800 that answers SNMP. Start the simulator first
(`start-f5sim.bat` on Windows, or `python3 f5sim.py --community kentiklab`), then pick this action. It prefills:

| Field | Value |
|---|---|
| Device name | `bigip_lab_01` (letters, numbers and underscores; use `bigip_lab_02` for a second sim) |
| Subtype | `router`. Kentik's v6 schema accepts any string, and the device-type list in this app has no F5 or load-balancer subtype. NMS recognizes the F5 from its SNMP sysObjectID, not from this field. |
| Sending IP, classic SNMP IP, NMS poll IP | the **simulator IP** you enter (prefilled with this computer's IPv4) |
| Sample rate | 1000 (Kentik needs one; f5sim sends no flow) |
| Plan / site | pickers from your tenant |
| Classic SNMP | v2c, community `kentiklab`, `minimizeSnmp: false` |
| NMS | the **agent** picker (a Universal agent that can reach the simulator IP) and the **SNMP credential** picker |

**The NMS credential:** NMS polls with a credential from your **Credentials Vault**, not with the community typed in the
form. You need an SNMP v2c credential whose community is `kentiklab` (create it in the portal if you don't have one), or pick
another v2c credential and start f5sim with that community. The action refuses to build a request until an agent and a
credential are chosen. As with every write action, you see the full preview and nothing is sent until you click
**Send: add test F5**. If the simulator runs on a port other than 161, set the NMS SNMP port. Classic SNMP always polls 161.

### SNMP and NMS - what actually makes "SNMP info" appear
Kentik has **two separate SNMP settings** on a device, and the portal shows them in different places:

| | Where it shows in the portal | API fields (all under `device`) | What you must provide |
|---|---|---|---|
| **Classic SNMP** (flow devices) | Settings > Network > Devices > the device > SNMP polling | `deviceSnmpIp` + `deviceSnmpCommunity` (v1/v2c) **or** `deviceSnmpV3Conf` (v3), `minimizeSnmp` | an SNMP IP and a community (or v3 login). *Add device* defaults to this; the SNMP IP defaults to the first sending IP. |
| **NMS** (Network Monitoring System) | Network Monitoring System > Devices (and the monitoring template) | the `nms` block: `agentId`, `ipAddress`, `snmp {credentialName, port, timeout}`, optional `st {...}` | a **Universal agent** (dropdown, from the agent list API), the device IP the agent polls, and an **SNMP credential name** from the Credentials Vault (dropdown, or type it). No SNMP credential = ping-only. |

A device with neither (the old "Flow only" choice) shows **no SNMP info anywhere** - that is not an error, the request simply
carried no SNMP settings. Kentik never returns the stored community or SNMPv3 passphrases when you read a device, so an empty
community in a response is normal. The monitoring template only applies to NMS devices.

**Fixing a device you already added:** *Update a device* > pick it > type the **SNMP community** (the SNMP IP is filled in from
the sending IP if it is blank) and/or tick *Set / change NMS monitoring* and pick the agent and credential > check the preview > Send.
*Show one device* lists the SNMP/NMS fields and says in plain words what is missing.

The agent list uses `GET /kagent/v202401/agents` and the credential dropdown `GET /credential/v20261020alpha1/overviews` (names and
types only; if it fails, there is no fallback to an older API - the dropdown is empty and you type the credential name). Both are
read-only; if your user may not list them (403) just type the agent ID / credential name.

**Agent picker (v2.5).** `GET /kagent/v202401/agents` returns `{"agents": [...]}` with no pagination and no filters are sent,
so every agent in the tenant is listed, including Down ones. Each dropdown entry looks like
`edragon-VMware-Virtual-Platform  [Up]  ID 6094  -  Device Configuration Sync, DNS OTT Tap, NMS, +3 more`.
* **Name:** the public kagent v202401 `Agent` schema has no *alias* field. The picker checks `alias` first (in case a response carries one), then `config.name`
  (the portal's user-friendly name), then `install.hostMetadata.hostname` (the host name - used when no name was set),
  then `agent <id>`.
* **Status:** `running` = the agent is sending heartbeats -> **Up**, otherwise **Down**.
* **Capabilities:** not part of the agent list response; they are read per agent with
  `GET /kagent/v202401/agents/{id}/capabilities` (best effort - if that fails the agents are still listed).
* **Order:** Up first, then agents with an NMS/SNMP capability, then by name.
* **If the list fails or is empty:** a message shows the HTTP status and a hint (listing agents needs the `ua-admin:read`
  permission). **Refresh agents** / **Refresh credentials** reload the list, and **Show raw agents response (secrets masked)**
  shows exactly what Kentik returned (public keys and tokens masked).
* **Agent ID (only if not in the list):** leave it blank when you picked from the dropdown. To find an ID in the portal:
  Settings > Universal Agents > click the agent's row; the Agent Details drawer lists *Agent ID*.

### Add a site
Name, **site type** (data center, cloud, branch, connectivity, customer or other - the v6 API requires one), latitude
and longitude, and optionally a postal address (street, city and country together).

### Create a label
Name, a color and an optional description.

### Add labels to devices (merge)
Pick devices and labels (or upload a CSV with columns `device_name,labels`, labels separated by `;`). Labels that don't
exist yet are created first. Kentik's "apply labels" call *replaces* a device's whole label set, so at Send time the app reads the
device's current labels again and sends them **plus** the new ones (anything labelled in the meantime is kept). The plan table shows exactly what will change before you send.

### Bulk add devices from CSV
1. Download the CSV template, fill it in. Required columns: `device_name`, `sending_ips` (several IPs separated by `;`).
   Optional: `device_subtype`, `device_sample_rate`, `plan` (name or ID), `site` (name or ID), `device_description`,
   `device_snmp_ip`, `device_snmp_community`, `minimize_snmp`, `monitoring_template_id`, `flow_snmp_credential_name`.
   NMS columns (leave all blank for a classic flow device): `nms_agent_id`, `nms_ip_address`, `nms_snmp_credential`,
   `nms_snmp_port`, `nms_snmp_timeout`, `nms_st_credential`, `nms_st_port`, `nms_st_timeout`, `nms_st_secure`. Rows that fill any
   `nms_*` column but no `nms_agent_id` use the *Default NMS agent*; a blank `nms_ip_address` falls back to `device_snmp_ip` or the
   first sending IP. A row with a community but no `device_snmp_ip` uses the first sending IP as the SNMP IP.
2. Upload it, choose a default plan / sample rate / monitoring template ID for rows that leave them blank, and click **Run dry run**.
   The dry run sends **nothing**: it validates every row, flags duplicate names/IPs, unknown plans or sites, and skips
   devices that already exist.
3. Review the table and the preview, then click **Apply**. Rows with errors are never sent.

### Update a device
Pick a device; change the sample rate, description, monitoring template ID, SNMP IP, SNMP community, *Minimize SNMP*,
switch to SNMP v3, or add/change the **NMS** agent and credential.

**How updates work in v6:** the v6 update call *replaces the whole device*, it is not a partial patch. So the app first
**reads the device from Kentik**, applies your changes to that copy, and the preview shows the **complete merged body** that
will be sent (`PUT /device/v202504beta2/device/{id}`). At Send time it reads the device once more and refuses to send if it
changed in Kentik since the preview. Labels are not part of this call and are untouched.

**SNMP secrets:** Kentik does not appear to return a device's SNMP community / SNMPv3 passphrases when it is read, so a full
replace might clear them. If the device uses SNMP, **re-enter the community (or the v3 details)** when you update it; the app
warns you when you haven't. Test on a lab device first.

### Advanced / raw
Choose a method and a path such as `/device/v202504beta2/device`, optionally a JSON body, preview, and Send. v6 bodies use camelCase and are wrapped (`{"device": {...}}`).
Only paths under the Kentik API base URL are allowed (full URLs are refused so your token can only go to Kentik).
`DELETE` needs an extra confirmation tick. API specs: https://github.com/kentik/api-schema-public

---

## Appearance: dark and light mode

* The sidebar has an **Appearance** switch (**🌙 Dark** / **☀️ Light**). **Dark is the default.** It switches the whole app,
  including tables, JSON viewers and dropdown lists, not just a hint to use the Streamlit menu.
* Your choice lasts for the open browser tab. If you reload the page, the app goes back to dark.
* The colors use a purple accent like Kentik's (#5340A5). The preview shows the HTTP method as a colored badge:
  **GET** green, **POST** blue, **PUT** orange, **DELETE** red.
* `.streamlit/config.toml` sets the dark theme as the base, so the app starts dark before the switch is touched.

---

## 4. Security notes

* Your email and token live **in memory only**, for the open browser tab. They are not saved to a file, not logged and
  not cached. Closing the tab/terminal discards them. If you use the `KENTIK_*` environment variables, those are managed
  by your shell, not by this app.
* The app listens on `127.0.0.1` only (this computer), sends no analytics (`gatherUsageStats = false`), and talks only to
  `grpc.api.kentik.com` / `grpc.api.kentik.eu`.
* **Use a least-privilege user.** For read-only exploration use a Member user; use an Admin user only when you need to make
  changes. Consider a dedicated API user and rotate its token when you are finished.
* Tokens are shown masked in the sidebar and as `********` in every preview. API responses can contain SNMP communities
  and passwords; they are masked unless you tick *Show secrets in results*. Be careful when screen-sharing.
* Treat exported CSVs and any screenshots as sensitive: they describe your network.
* Every write is previewed, and bulk changes are dry-run first. Still, writes are real - test on a non-production tenant
  or a **lab device** first. The v6 device and plan APIs are still labelled beta / alpha by Kentik.

---

## 5. Troubleshooting

| Symptom | Fix |
|---|---|
| `Python was not found; run without arguments to install from the Microsoft Store...` | That's the Store alias. Use **`py`** instead of `python`, or install Python with `winget install Python.Python.3.12` and open a new terminal. |
| `'py' is not recognized` | Install Python from python.org (tick *Add python.exe to PATH* / keep the *py launcher* option) or use winget as above. |
| `No module named streamlit` / `requests` | Run `py -m pip install -r requirements.txt` (or just use `run.bat`). |
| **401** Access Denied | Wrong email or token, or the wrong region. Re-copy the token from User Profile > Authentication, confirm the email is the login email, and match US/EU to your portal. |
| **403** | The user is not allowed to make that change. Use an Admin-level user for writes. |
| **404** | Wrong ID or path (raw tab: paths are relative, e.g. `/device/v202504beta2/device`). |
| **400 / 422** | A field value was rejected - the error text names it. Common: device name characters, a sending IP already used by another device, a plan that doesn't allow that device type. |
| **429** | Rate limited. The app retries automatically (up to 4 times). If it still fails, wait a minute. |
| "Added the device but no SNMP info" | The device has no SNMP settings. *Show one device* tells you which; fix it with *Update a device* (SNMP community, and/or the NMS section). See *SNMP and NMS*. |
| Page won't load / port in use | Close old terminal windows running the app and start it again. |
| Browser didn't open | Copy the `http://localhost:...` address printed in the terminal into your browser. |
| Corporate proxy / SSL errors | Set `HTTPS_PROXY` (and, if needed, `REQUESTS_CA_BUNDLE`) before starting the app; the underlying Requests library honors them. |

---

## 6. API versions used

Every call uses the **newest published version** of its Kentik v6 API (the REST gateway of Kentik's gRPC APIs), including the
raw tab. Hosts: US `https://grpc.api.kentik.com`,
EU `https://grpc.api.kentik.eu`. Every call sends: `X-CH-Auth-Email`, `X-CH-Auth-API-Token`,
`Content-Type: application/json`. Bodies use camelCase and are wrapped in an object (`{"device": {...}}`, `{"site": {...}}`,
`{"label": {...}}`); lists come back as `{"devices": [...]}` etc.

| Action | Call (version) |
|---|---|
| List / show devices | `GET /device/v202504beta2/device`, `GET /device/v202504beta2/device/{id}` |
| List plans | `GET /plans/v202501alpha1` |
| List / add sites | `GET /site/v202509/sites`, `POST /site/v202509/sites` body `{"site": {title, lat, lon, type, postalAddress?}}` |
| List / create labels | `GET /label/v202210/labels`, `POST /label/v202210/labels` body `{"label": {name, color, description?}}` |
| Apply labels to a device | `PUT /device/v202504beta2/device/{id}/labels` body `{"labels": [{"id": N}, ...]}` (replaces the set; the app merges first) |
| Add device | `POST /device/v202504beta2/device` body `{"device": {deviceName, deviceSubtype, sendingIps[], deviceSampleRate, planId, minimizeSnmp, deviceBgpType, siteId?, deviceDescription?, deviceSnmpIp?, deviceSnmpCommunity? or deviceSnmpV3Conf?, monitoringTemplateId?, BGP fields?}}` |
| Update device | `GET` the device, merge your changes, then `PUT /device/v202504beta2/device/{id}` with the **full** device |
| Bulk add devices | one `POST /device/v202504beta2/device` per CSV row (not the batch call, so each row reports its own result) |
| NMS agent list (dropdown) | `GET /kagent/v202401/agents` (read-only) |
| Credential names (dropdown) | `GET /credential/v20261020alpha1/overviews` (names + types only; if it fails, type the name) |
| Raw tab | any path on the same v6 host |

**Checked against the schema repository** (fresh clone of github.com/kentik/api-schema-public, commit `1c70a06`, Dec 8, 2026):

| API | Version the app uses | Newest published | Kentik stability label |
|---|---|---|---|
| Device (incl. device labels) | `v202504beta2` | `v202504beta2` | beta |
| Site | `v202509` | `v202509` | stable |
| Label | `v202210` | `v202210` | stable |
| Plans | `v202501alpha1` | `v202501alpha1` | alpha |
| Universal agents (kagent) | `v202401` | `v202401` | stable |
| Credentials | `v20261020alpha1` | `v20261020alpha1` | alpha |

Specs: https://github.com/kentik/api-schema-public ,
docs: https://kb.kentik.com/docs/network-assets-apis , https://kb.kentik.com/docs/site-and-plan-apis , https://kb.kentik.com/docs/apis-overview

---

## 7. For developers

* One file: `kentik_api_helper.py` (request builders and HTTP client at the top, Streamlit UI below).
* Tests (no real Kentik account needed - they use a local fake API): `py -m unittest discover -s tests`
  * `tests/fake_kentik.py` - tiny fake Kentik API.  `tests/run_fake_server.py` runs it on port 8765 so you can try the app
    without credentials: set `KENTIK_API_BASE_URL=http://127.0.0.1:8765`, then use email `tester@example.com`,
    token `test-token-1234567890`.
* `KENTIK_API_BASE_URL` (optional) overrides the **host root** (proxy or testing).
* The fake API validates every request body against Kentik's **real OpenAPI schemas** (`tests/api_schemas.json`, generated from
  github.com/kentik/api-schema-public with `py tests/extract_schemas.py <path to that repo>`): unknown fields, wrong types and bad
  enum values are rejected (the real API silently ignores unknown fields, which would hide a typo). Its device PUT replaces the
  object like the real v6 API, so the tests prove the app does read-merge-write.

---

## 8. Upgrading

**From 2.x or 1.x to 2.5:** nothing to reinstall: `requirements.txt` is unchanged. Close the running app, **replace the files** in this folder
(`kentik_api_helper.py`, `README.md`, `run.bat`, `run.sh`, `.streamlit/`, `tests/` - now including `api_schemas.json`, `schema_check.py` and `extract_schemas.py` - and the screenshots `screenshot.png`, `screenshot-dark.png`, `screenshot-light.png`), keep your existing
`.venv`, and start it as before (`py kentik_api_helper.py` or `run.bat`). Your token is never stored, so there is nothing to migrate.
`KENTIK_API_BASE_URL`, if you set it, is the host root (e.g. `https://grpc.api.kentik.com`).

Provided as-is, with no warranty. Not an official Kentik product.
