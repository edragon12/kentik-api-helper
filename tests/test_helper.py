import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import kentik_api_helper as h          # noqa: E402
from fake_kentik import FakeKentik, GOOD_EMAIL, GOOD_TOKEN   # noqa: E402

DEV = "/device/v202504beta2/device"


class Base(unittest.TestCase):
    def setUp(self):
        self.fake = FakeKentik()
        self.base = self.fake.start()
        self.client = h.KentikClient(GOOD_EMAIL, GOOD_TOKEN, self.base, sleep=lambda s: None)

    def tearDown(self):
        self.fake.stop()

    def last(self):
        return self.fake.log[-1]

    def writes(self):
        return [x for x in self.fake.log if x["method"] != "GET"]

    def rec(self, dev_id):
        return next(d for d in self.fake.devices if d["id"] == dev_id)


class TestVersions(unittest.TestCase):
    def test_paths_use_latest_versions(self):
        self.assertEqual(h.DEVICES_PATH, "/device/v202504beta2/device")
        self.assertEqual(h.SITES_PATH, "/site/v202509/sites")
        self.assertEqual(h.LABELS_PATH, "/label/v202210/labels")
        self.assertEqual(h.PLANS_PATH, "/plans/v202501alpha1")
        self.assertEqual(h.V6_HOSTS["US"], "https://grpc.api.kentik.com")
        self.assertEqual(h.V6_HOSTS["EU"], "https://grpc.api.kentik.eu")

    def test_every_endpoint_uses_the_newest_schema_version(self):
        """Compare every /service/version/ path in the app with the newest version published in the schema repo copy
        (override its location with KENTIK_SCHEMA_REPO)."""
        import re
        repo = os.environ.get("KENTIK_SCHEMA_REPO", "/tmp/schema-fresh")
        root = os.path.join(repo, "gen", "openapiv3", "kentik")
        if not os.path.isdir(root):
            self.skipTest("schema repo not present")
        src = open(os.path.join(os.path.dirname(__file__), "..", "kentik_api_helper.py"), encoding="utf-8").read()
        used = set(re.findall(r'"/(device|site|label|plans|kagent|credential)/(v\d\w*)/', src))
        used = {("plan" if svc == "plans" else svc, ver) for svc, ver in used}
        for const, svc in (("DEVICE", "device"), ("SITE", "site"), ("LABEL", "label"), ("PLAN", "plan"),
                           ("AGENT", "kagent"), ("CREDENTIAL", "credential")):
            used.add((svc, getattr(h, const + "_VERSION")))
        self.assertEqual({s_ for s_, _ in used}, {"device", "site", "label", "plan", "kagent", "credential"})
        for svc, ver in sorted(used):
            newest = max(os.listdir(os.path.join(root, svc)), key=lambda v: re.sub(r"\D", "", v)[:8].ljust(8, "0"))
            self.assertEqual(ver, newest, f"{svc}: app uses {ver}, newest published is {newest}")

    def test_read_requests_are_v6(self):
        for r in h.READ_REQUESTS.values():
            self.assertIn(r.path.split("/")[2], ("v202504beta2", "v202509", "v202210", "v202501alpha1", "v202401",
                                                 "v20261020alpha1"))


class TestClient(Base):
    def test_auth_headers_and_get(self):
        r = self.client.send(h.READ_REQUESTS["devices"])
        self.assertTrue(r.ok)
        self.assertEqual(self.last()["path"], DEV)
        self.assertEqual(self.last()["headers"]["X-CH-Auth-Email"], GOOD_EMAIL)
        self.assertEqual(self.last()["headers"]["X-CH-Auth-API-Token"], GOOD_TOKEN)
        self.assertEqual(len(h.unwrap(r.data, "devices")), 2)

    def test_401_message_and_hint(self):
        bad = h.KentikClient(GOOD_EMAIL, "wrong", self.base)
        r = bad.send(h.READ_REQUESTS["plans"])
        self.assertFalse(r.ok)
        self.assertEqual(r.status, 401)
        self.assertIn("Access Denied", r.error)          # v6 error body: {"code":16,"message":...}
        self.assertIn("region", h.hint_for_status(401))

    def test_429_retry_then_success(self):
        self.fake.fail_429_next = 2
        r = self.client.send(h.READ_REQUESTS["plans"])
        self.assertTrue(r.ok)
        self.assertEqual(r.attempts, 3)

    def test_429_gives_up(self):
        self.fake.fail_429_next = 99
        r = self.client.send(h.READ_REQUESTS["plans"])
        self.assertFalse(r.ok)
        self.assertEqual(r.status, 429)
        self.assertEqual(r.attempts, 5)

    def test_connection_error_never_leaks_token(self):
        c = h.KentikClient(GOOD_EMAIL, GOOD_TOKEN, "http://127.0.0.1:9", timeout=2)
        r = c.send(h.READ_REQUESTS["devices"])
        self.assertFalse(r.ok)
        self.assertNotIn(GOOD_TOKEN, r.error)

    def test_refuses_absolute_urls(self):
        r = self.client.send(h.ApiRequest("GET", "http://evil.example/steal"))
        self.assertFalse(r.ok)
        self.assertEqual(self.fake.log, [])

    def test_raw_request_goes_to_the_v6_host(self):
        r = self.client.send(h.ApiRequest("GET", "/plans/v202501alpha1"))
        self.assertTrue(r.ok)
        self.assertEqual(self.last()["path"], "/plans/v202501alpha1")
        self.assertEqual(self.client.base_url, self.base)

    def test_preview_hides_token_and_secrets(self):
        req = h.ApiRequest("POST", DEV, {"device": {"deviceSnmpCommunity": "abc", "deviceName": "x",
                                                    "deviceSnmpV3Conf": {"username": "u", "authenticationPassphrase": "p"}}})
        p = h.preview_dict(req, self.client.base_url, GOOD_EMAIL)
        s = str(p)
        self.assertNotIn(GOOD_TOKEN, s)
        self.assertNotIn("'abc'", s)
        self.assertNotIn("'p'", s)
        self.assertEqual(p["headers"]["X-CH-Auth-API-Token"], h.MASK)
        self.assertEqual(p["body"]["device"]["deviceName"], "x")
        self.assertEqual(p["url"], self.base + DEV)


class TestAddDevice(Base):
    def test_build_and_send_v6_shape(self):
        req, errs, warns = h.build_device_create(
            name="aus_edge_rtr01", subtype="router", sending_ips=["10.1.1.1"], sample_rate=1000, plan_id="11",
            site_id="5", snmp_ip="10.1.1.1", snmp_community="public", minimize_snmp=False)
        self.assertEqual(errs, [])
        self.assertEqual((req.method, req.path), ("POST", DEV))
        self.assertEqual(req.body, {"device": {
            "deviceName": "aus_edge_rtr01", "deviceSubtype": "router", "sendingIps": ["10.1.1.1"],
            "deviceSampleRate": 1000, "planId": 11, "minimizeSnmp": False, "deviceBgpType": "none",
            "siteId": 5, "deviceSnmpIp": "10.1.1.1", "deviceSnmpCommunity": "public"}})
        r = self.client.send(req)
        self.assertEqual(r.status, 200, r.error)         # the strict fake rejects snake_case/unknown fields
        self.assertEqual(self.last()["method"], "POST")
        self.assertEqual(self.last()["path"], DEV)
        self.assertEqual(self.last()["body"], req.body)
        self.assertEqual(self.rec(h.unwrap_one(r.data, "device")["id"])["planId"], 11)

    def test_monitoring_template_id_on_create(self):
        req, errs, _ = h.build_device_create(name="tmpl_rtr_01", subtype="router", sending_ips=["10.4.4.4"],
                                             sample_rate=1000, plan_id=11, monitoring_template_id="12345")
        self.assertEqual(errs, [])
        self.assertEqual(req.body["device"]["monitoringTemplateId"], 12345)
        self.assertIsInstance(req.body["device"]["monitoringTemplateId"], int)
        r = self.client.send(req)
        self.assertTrue(r.ok, r.error)
        self.assertEqual(h.unwrap_one(r.data, "device")["monitoringTemplateId"], 12345)
        # blank -> field omitted entirely (Kentik then defaults to the "Everything" template)
        req2, _, _ = h.build_device_create(name="tmpl_rtr_02", subtype="router", sending_ips=["10.4.4.5"],
                                           sample_rate=1000, plan_id=11, monitoring_template_id="  ")
        self.assertNotIn("monitoringTemplateId", req2.body["device"])
        for bad in ("abc", "0", "-3", "1.5"):
            r3, errs3, _ = h.build_device_create(name="tmpl_rtr_03", subtype="router", sending_ips=["10.4.4.6"],
                                                 sample_rate=1000, plan_id=11, monitoring_template_id=bad)
            self.assertIsNone(r3, bad)
            self.assertTrue(any("template" in e.lower() for e in errs3))

    def test_flow_only_has_no_snmp_fields(self):
        req, _, _ = h.build_device_create(name="flow_only_rtr", subtype="router", sending_ips=["10.2.2.2"],
                                          sample_rate="512", plan_id="11")
        d = req.body["device"]
        self.assertNotIn("deviceSnmpIp", d)
        self.assertNotIn("deviceSnmpCommunity", d)
        self.assertEqual(d["deviceSampleRate"], 512)
        self.assertIsInstance(d["planId"], int)

    def test_v3_and_bgp(self):
        v3 = h.snmp_v3_conf("user", "SHA", "authpass", "AES-128", "privpass")
        req, errs, _ = h.build_device_create(name="v3_bgp_rtr", subtype="router", sending_ips=["10.3.3.3"], sample_rate=1,
                                             plan_id=11, snmp_ip="10.3.3.3", snmp_v3=v3, bgp_type="device",
                                             bgp_neighbor_ip="10.3.3.3", bgp_neighbor_asn="65001")
        self.assertEqual(errs, [])
        d = req.body["device"]
        self.assertEqual(d["deviceSnmpV3Conf"], {"username": "user", "authenticationProtocol": "SHA",
                                                 "authenticationPassphrase": "authpass", "privacyProtocol": "AES-128",
                                                 "privacyPassphrase": "privpass"})
        self.assertEqual(d["deviceBgpNeighborAsn"], "65001")
        self.assertEqual(d["deviceBgpNeighborIp"], "10.3.3.3")
        self.assertNotIn("deviceSnmpCommunity", d)
        self.assertTrue(self.client.send(req).ok)

    def test_validation_errors(self):
        req, errs, warns = h.build_device_create(name="a-b", subtype="router", sending_ips=["nope"], sample_rate=0,
                                                 plan_id=None)
        self.assertIsNone(req)
        self.assertTrue(any("valid IP" in e for e in errs))
        self.assertTrue(any("Sample rate" in e for e in errs))
        self.assertTrue(any("Plan" in e for e in errs))
        self.assertTrue(warns)

    def test_hyphen_name_is_warning_not_error(self):
        req, errs, warns = h.build_device_create(name="aus-edge-rtr01", subtype="router", sending_ips=["10.1.1.1"],
                                                 sample_rate=1000, plan_id=11)
        self.assertEqual(errs, [])
        self.assertIsNotNone(req)
        self.assertTrue(warns)

    def test_api_error_surfaces(self):
        req, _, _ = h.build_device_create(name="demo_rtr_one", subtype="router", sending_ips=["10.9.9.9"],
                                          sample_rate=1, plan_id=11)
        r = self.client.send(req)
        self.assertFalse(r.ok)
        self.assertEqual(r.status, 409)
        self.assertIn("already exists", r.error)


class TestSiteLabel(Base):
    def test_site_v6_shape(self):
        req, errs = h.build_site_create("Test Site 1", "30.2672", "-97.7431", "SITE_TYPE_DATA_CENTER",
                                        "1 Main St", "Austin", "US", region="TX", postal_code="78701")
        self.assertEqual(errs, [])
        self.assertEqual((req.method, req.path), ("POST", "/site/v202509/sites"))
        self.assertEqual(req.body, {"site": {"title": "Test Site 1", "lat": 30.2672, "lon": -97.7431,
                                            "type": "SITE_TYPE_DATA_CENTER",
                                            "postalAddress": {"address": "1 Main St", "city": "Austin", "country": "US",
                                                              "region": "TX", "postalCode": "78701"}}})
        self.assertEqual(self.client.send(req).status, 200)
        minimal, e2 = h.build_site_create("Minimal", 0, 0)
        self.assertNotIn("postalAddress", minimal.body["site"])
        self.assertEqual(minimal.body["site"]["type"], "SITE_TYPE_OTHER")
        self.assertTrue(self.client.send(minimal).ok)

    def test_site_validation(self):
        _, errs = h.build_site_create("", 100, 0, "bogus")
        self.assertEqual(len(errs), 3)
        _, errs = h.build_site_create("X site", 1, 1, "SITE_TYPE_CLOUD", address="only street")
        self.assertTrue(any("Postal address" in e for e in errs))

    def test_label_create_v6_shape(self):
        req, errs = h.build_label_create("new-one", "#AABBCC", "my label")
        self.assertEqual((req.method, req.path, req.body),
                         ("POST", "/label/v202210/labels", {"label": {"name": "new-one", "color": "#AABBCC",
                                                                    "description": "my label"}}))
        r = self.client.send(req)
        self.assertEqual(r.status, 200, r.error)
        self.assertEqual(h.unwrap_one(r.data, "label")["name"], "new-one")
        self.assertTrue(h.build_label_create("x", "red")[1])

    def test_list_endpoints_unwrap(self):
        plans = h.unwrap(self.client.send(h.READ_REQUESTS["plans"]).data, "plans")
        sites = h.unwrap(self.client.send(h.READ_REQUESTS["sites"]).data, "sites")
        labels = h.unwrap(self.client.send(h.READ_REQUESTS["labels"]).data, "labels")
        self.assertEqual([p["name"] for p in plans], ["Default", "Old plan"])
        self.assertEqual(sites[0]["title"], "Example DC")
        self.assertEqual(len(labels), 3)
        self.assertEqual([x["path"] for x in self.fake.log],
                         ["/plans/v202501alpha1", "/site/v202509/sites", "/label/v202210/labels"])


class TestUpdateReadMergeWrite(Base):
    def _current(self, dev_id="101"):
        return h.unwrap_one(self.client.send(h.get_device_request(dev_id)).data, "device")

    def test_detailed_to_concise_roundtrip(self):
        c = h.detailed_to_concise(self._current())
        self.assertEqual(c["planId"], 11)                      # from nested plan.id (string)
        self.assertEqual(c["siteId"], 5)                       # from nested site.id
        self.assertEqual(c["deviceSampleRate"], 1000)          # string -> number
        self.assertEqual(c["monitoringTemplateId"], 3)
        self.assertEqual(c["sendingIps"], ["192.0.2.1"])
        self.assertNotIn("labels", c)
        self.assertNotIn("plan", c)
        self.assertNotIn("deviceSnmpCommunity", c)             # GET never returns it
        self.assertFalse(set(c) - set(h.DEVICE_WRITE_FIELDS))

    def test_update_sends_full_merged_object(self):
        cur = self._current()
        req, errs, warns = h.build_device_update(cur, {"deviceSampleRate": 2048})
        self.assertEqual(errs, [])
        self.assertEqual((req.method, req.path), ("PUT", f"{DEV}/101"))
        self.assertEqual(req.body["device"], {
            "deviceName": "demo_rtr_one", "deviceSubtype": "router", "deviceDescription": "lab router one",
            "sendingIps": ["192.0.2.1"], "deviceSampleRate": 2048, "planId": 11, "siteId": 5, "minimizeSnmp": False,
            "deviceSnmpIp": "192.0.2.1", "deviceBgpType": "none", "monitoringTemplateId": 3})
        self.assertTrue(warns)                                 # SNMP secret warning (community not returned by GET)
        put, got, msg = h.execute_device_update(self.client, "101", {"deviceSampleRate": 2048}, req.body)
        self.assertTrue(put.ok, put.error)
        # server state: everything else survived because we sent the full object
        r = self.rec("101")
        self.assertEqual((r["deviceSampleRate"], r["planId"], r["siteId"], r["monitoringTemplateId"],
                          r["deviceDescription"], r["sendingIps"], r["labels"]),
                         (2048, 11, 5, 3, "lab router one", ["192.0.2.1"], [1, 2]))
        methods = [(x["method"], x["path"]) for x in self.fake.log]
        self.assertEqual(methods[-2:], [("GET", f"{DEV}/101"), ("PUT", f"{DEV}/101")])   # read, then write

    def test_partial_put_would_wipe_fields_proving_merge_is_needed(self):
        r = self.client.send(h.ApiRequest("PUT", f"{DEV}/101", {"device": {"deviceName": "demo_rtr_one",
                                                                          "deviceSampleRate": 5}}))
        self.assertTrue(r.ok)
        self.assertNotIn("monitoringTemplateId", self.rec("101"))   # the fake replaces like the real v6 API

    def test_monitoring_template_on_update(self):
        cur = self._current("102")
        req, errs, warns = h.build_device_update(cur, {"monitoringTemplateId": "777"})
        self.assertEqual(errs, [])
        self.assertEqual(req.body["device"]["monitoringTemplateId"], 777)
        self.assertEqual(req.body["device"]["deviceName"], "demo_rtr_two")
        self.assertTrue(any("NMS" in w for w in warns))        # template without an nms block probably does nothing
        put, _, msg = h.execute_device_update(self.client, "102", {"monitoringTemplateId": "777"}, req.body)
        self.assertTrue(put.ok, put.error)
        self.assertEqual(self.rec("102")["monitoringTemplateId"], 777)
        self.assertEqual(self.rec("102")["sendingIps"], ["192.0.2.2"])
        self.assertTrue(h.build_device_update(cur, {"monitoringTemplateId": "abc"})[1])

    def test_reentered_community_is_kept_and_no_warning(self):
        cur = self._current()
        req, errs, warns = h.build_device_update(cur, {"deviceSnmpCommunity": "newcomm", "deviceSampleRate": 1000})
        self.assertEqual(warns, [])
        self.assertEqual(req.body["device"]["deviceSnmpCommunity"], "newcomm")
        p = h.preview_dict(req, self.client.base_url, GOOD_EMAIL)
        self.assertEqual(p["body"]["device"]["deviceSnmpCommunity"], h.MASK)    # preview masks it
        self.assertTrue(self.client.send(req).ok)
        self.assertEqual(self.rec("101")["deviceSnmpCommunity"], "newcomm")

    def test_v3_replaces_community(self):
        cur = self._current()
        v3 = h.snmp_v3_conf("u", "SHA", "ap", "NoPriv", "")
        req, errs, _ = h.build_device_update(cur, {"deviceSnmpV3Conf": v3})
        self.assertEqual(errs, [])
        self.assertNotIn("deviceSnmpCommunity", req.body["device"])
        self.assertEqual(req.body["device"]["deviceSnmpV3Conf"]["username"], "u")
        self.assertTrue(h.build_device_update(cur, {"deviceSnmpV3Conf": h.snmp_v3_conf("", "SHA", "", "NoPriv", "")})[1])

    def test_refuses_to_send_if_device_changed_since_preview(self):
        cur = self._current()
        req, _, _ = h.build_device_update(cur, {"deviceSampleRate": 4096})
        self.rec("101")["deviceDescription"] = "someone else edited this"
        n = len(self.writes())
        put, got, msg = h.execute_device_update(self.client, "101", {"deviceSampleRate": 4096}, req.body)
        self.assertIsNone(put)
        self.assertIn("changed in Kentik", msg)
        self.assertEqual(len(self.writes()), n)

    def test_validation(self):
        cur = self._current()
        self.assertTrue(h.build_device_update(cur, {})[1])
        self.assertTrue(h.build_device_update(cur, {"deviceSampleRate": 0})[1])
        self.assertTrue(h.build_device_update(cur, {"deviceSnmpIp": "nope"})[1])
        self.assertTrue(h.build_device_update({}, {"deviceSampleRate": 5})[1])


class TestLabelMerge(Base):
    def _data(self):
        return (h.unwrap(self.client.send(h.READ_REQUESTS["devices"]).data, "devices"),
                h.unwrap(self.client.send(h.READ_REQUESTS["labels"]).data, "labels"))

    def test_merge_keeps_existing_and_creates_new(self):
        devices, labels = self._data()
        plan = h.plan_label_merge(devices, labels, {"demo_rtr_one": ["backup", "Edge", "brand new"],
                                                    "DEMO_RTR_TWO": ["backup"]})
        self.assertEqual(plan.creates, [("brand new", h.DEFAULT_LABEL_COLOR)])
        p1 = plan.puts[0]
        self.assertEqual(p1.existing_ids, [1, 2])
        self.assertEqual(p1.add_ids, [3])                    # 'Edge' already present (case-insensitive)
        self.assertEqual(p1.add_new_names, ["brand new"])
        preview = plan.requests()
        self.assertEqual(preview[0].path, "/label/v202210/labels")
        self.assertEqual(preview[0].body, {"label": {"name": "brand new", "color": h.DEFAULT_LABEL_COLOR}})
        self.assertEqual(preview[1].path, f"{DEV}/101/labels")
        self.assertEqual(preview[1].body, {"labels": [{"id": 1}, {"id": 2}, {"id": 3}, {"id": "<id of new label 'brand new'>"}]})
        rows = h.execute_label_plan(self.client, plan)
        self.assertTrue(all(r["result"] == "ok" for r in rows), rows)
        puts = [x for x in self.fake.log if x["method"] == "PUT"]
        self.assertEqual(puts[0]["path"], f"{DEV}/101/labels")
        self.assertEqual(puts[0]["body"], {"labels": [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 51}]})
        self.assertEqual(puts[1]["body"], {"labels": [{"id": 3}]})
        self.assertEqual(sorted(self.rec("101")["labels"]), [1, 2, 3, 51])

    def test_read_merge_write_uses_fresh_labels(self):
        devices, labels = self._data()
        plan = h.plan_label_merge(devices, labels, {"demo_rtr_two": ["edge"]})
        self.rec("102")["labels"] = [3]                       # someone labelled the device after the plan was made
        rows = h.execute_label_plan(self.client, plan)
        self.assertTrue(all(r["result"] == "ok" for r in rows), rows)
        self.assertEqual(sorted(self.rec("102")["labels"]), [1, 3])       # 'backup'(3) was NOT removed
        seq = [(x["method"], x["path"]) for x in self.fake.log if "102" in x["path"]]
        self.assertEqual(seq, [("GET", f"{DEV}/102"), ("PUT", f"{DEV}/102/labels")])

    def test_already_has_labels_is_skipped_and_unknown_device_reported(self):
        devices, labels = self._data()
        plan = h.plan_label_merge(devices, labels, {"demo_rtr_one": ["edge"], "ghost": ["x"]})
        self.assertFalse(plan.puts[0].changed)
        self.assertEqual(plan.requests(), [])
        self.assertIn("Device not found: ghost", plan.problems)

    def test_label_csv(self):
        a, problems = h.parse_label_csv("device_name,labels\ndemo_rtr_one,edge;backup\ndemo_rtr_two,\n")
        self.assertEqual(a, {"demo_rtr_one": ["edge", "backup"]})
        self.assertEqual(len(problems), 1)
        self.assertTrue(h.parse_label_csv("a,b\n1,2")[1])


class TestBulk(Base):
    CSV = ("device_name,device_subtype,sending_ips,device_sample_rate,plan,site,device_description,device_snmp_ip,"
           "device_snmp_community,minimize_snmp,monitoring_template_id\n"
           "bulk_rtr_01,router,198.51.100.1,1000,Default,Example DC,first,198.51.100.1,public,false,4242\n"
           "bulk_rtr_02,,198.51.100.2;198.51.100.3,,,,,,,,\n"
           "demo_rtr_one,router,198.51.100.4,1000,,,,,,,\n"
           "bulk_rtr_04,router,192.0.2.2,1000,,,,,,,\n"
           "bulk_rtr_05,router,not-an-ip,1000,Nope,,,,,,\n"
           "bulk_rtr_06,router,198.51.100.1,1000,,,,,,,\n"
           "bulk_rtr_07,router,198.51.100.7,1000,,,,,,,abc\n")

    def test_dry_run_and_apply(self):
        devices = h.unwrap(self.client.send(h.READ_REQUESTS["devices"]).data, "devices")
        plans = h.unwrap(self.client.send(h.READ_REQUESTS["plans"]).data, "plans")
        sites = h.unwrap(self.client.send(h.READ_REQUESTS["sites"]).data, "sites")
        n_before = len(self.fake.log)
        rows = h.plan_bulk_devices(self.CSV, plans, sites, devices, default_plan_id="11", default_sample_rate=500,
                                   default_template_id="99")
        self.assertEqual(len(self.fake.log), n_before)            # dry run made no API calls
        self.assertEqual([r["action"] for r in rows], ["create", "create", "skip", "error", "error", "error", "error"])
        self.assertIn("already used by demo_rtr_two", " ".join(rows[3]["messages"]))
        self.assertIn("plan 'Nope' not found", " ".join(rows[4]["messages"]))
        self.assertIn("already used by bulk_rtr_01", " ".join(rows[5]["messages"]))
        self.assertIn("template", " ".join(rows[6]["messages"]).lower())
        b1 = rows[0]["request"].body["device"]
        self.assertEqual(b1, {"deviceName": "bulk_rtr_01", "deviceSubtype": "router", "sendingIps": ["198.51.100.1"],
                              "deviceSampleRate": 1000, "planId": 11, "minimizeSnmp": False, "deviceBgpType": "none",
                              "siteId": 5, "deviceDescription": "first", "deviceSnmpIp": "198.51.100.1",
                              "deviceSnmpCommunity": "public", "monitoringTemplateId": 4242})
        b2 = rows[1]["request"].body["device"]
        self.assertEqual(b2["sendingIps"], ["198.51.100.2", "198.51.100.3"])
        self.assertEqual(b2["deviceSampleRate"], 500)             # default applied
        self.assertEqual(b2["monitoringTemplateId"], 99)          # default template applied
        for r in rows:
            if r["action"] == "create":
                res = self.client.send(r["request"])
                self.assertEqual(res.status, 200, res.error)
        posts = [x for x in self.fake.log if x["method"] == "POST"]
        self.assertEqual(len(posts), 2)
        self.assertTrue(all(p["path"] == DEV for p in posts))
        created = {d["deviceName"]: d for d in self.fake.devices}
        self.assertEqual(created["bulk_rtr_01"]["monitoringTemplateId"], 4242)

    def test_missing_columns_and_no_plan(self):
        rows = h.plan_bulk_devices("foo,bar\n1,2\n", [], [], [])
        self.assertEqual(rows[0]["action"], "error")
        rows = h.plan_bulk_devices("device_name,sending_ips\nsome_router,10.0.0.1\n", [], [], [], default_sample_rate=1)
        self.assertEqual(rows[0]["action"], "error")
        self.assertIn("no default plan", " ".join(rows[0]["messages"]))

    def test_templates_parse(self):
        self.assertIn("monitoring_template_id", h.DEVICE_CSV_TEMPLATE.splitlines()[0])
        rows = h.plan_bulk_devices(h.DEVICE_CSV_TEMPLATE, [], [], [], default_plan_id=11, default_sample_rate=1000)
        self.assertEqual([r["action"] for r in rows], ["create", "create"])
        self.assertNotIn("monitoringTemplateId", rows[0]["request"].body["device"])
        self.assertEqual(rows[1]["request"].body["device"]["monitoringTemplateId"], 12345)
        a, p = h.parse_label_csv(h.LABELS_CSV_TEMPLATE)
        self.assertEqual(len(a), 2)


class TestSnmpFieldsMatchRealSchema(Base):
    """The bug class behind 'it added the device but no SNMP info': a field name Kentik silently ignores."""

    def test_every_field_the_builders_use_exists_in_the_real_swagger(self):
        import schema_check
        concise = schema_check.known_fields("device", "v202504beta2DeviceConcise")
        for f in ("deviceSnmpIp", "deviceSnmpCommunity", "deviceSnmpV3Conf", "minimizeSnmp", "flowSnmpCredentialName",
                  "nms", "monitoringTemplateId", "sendingIps", "deviceSampleRate", "planId", "siteId"):
            self.assertIn(f, concise, f)
        self.assertEqual(set(h.DEVICE_WRITE_FIELDS), concise)          # our list == the real schema, exactly
        self.assertEqual(schema_check.known_fields("device", "v202504beta2DeviceNmsConfig"),
                         {"agentId", "ipAddress", "snmp", "st"})
        self.assertEqual(schema_check.known_fields("device", "v202504beta2DeviceNmsSnmpConfig"),
                         {"credentialName", "port", "timeout"})

    def test_strict_fake_would_have_caught_a_wrong_field_name(self):
        for bad in ({"device_snmp_community": "x"}, {"snmpCommunity": "x"}, {"snmp": {"community": "x"}},
                    {"deviceSnmpConfig": {"community": "x"}}, {"nms": {"agent": "a"}}):
            body = {"device": dict({"deviceName": "typo_rtr", "deviceSubtype": "router", "sendingIps": ["10.0.0.9"],
                                    "deviceSampleRate": 1, "planId": 11}, **bad)}
            r = self.client.send(h.ApiRequest("POST", DEV, body))
            self.assertEqual(r.status, 400, bad)
            self.assertIn("unknown field", r.error)

    def test_classic_snmp_community_create_and_readback(self):
        req, errs, warns = h.build_device_create(name="snmp_rtr_01", subtype="router", sending_ips=["10.7.7.7"],
                                                 sample_rate=1000, plan_id=11, snmp_ip="10.7.7.8", snmp_community="s3cret")
        self.assertEqual(errs, [])
        d = req.body["device"]
        self.assertEqual((d["deviceSnmpIp"], d["deviceSnmpCommunity"], d["minimizeSnmp"]), ("10.7.7.8", "s3cret", False))
        r = self.client.send(req)
        self.assertTrue(r.ok, r.error)
        dev = h.unwrap_one(r.data, "device")
        self.assertEqual(dev["deviceSnmpIp"], "10.7.7.8")
        self.assertEqual(dev["snmpEnabled"], "true")
        self.assertNotIn("s3cret", json.dumps(r.data))                     # Kentik never returns the community

    def test_blank_snmp_ip_defaults_to_first_sending_ip(self):
        req, errs, warns = h.build_device_create(name="snmp_rtr_02", subtype="router", sending_ips=["10.7.7.9", "10.7.7.10"],
                                                 sample_rate=1000, plan_id=11, snmp_community="s3cret")
        self.assertEqual(req.body["device"]["deviceSnmpIp"], "10.7.7.9")
        self.assertTrue(any("first sending IP" in w for w in warns))

    def test_warnings_explain_missing_snmp(self):
        _, _, w1 = h.build_device_create(name="flow_only_x", subtype="router", sending_ips=["10.7.7.1"], sample_rate=1, plan_id=11)
        self.assertTrue(any("flow-only" in w for w in w1))
        _, _, w2 = h.build_device_create(name="ip_only_xx", subtype="router", sending_ips=["10.7.7.1"], sample_rate=1, plan_id=11,
                                         snmp_ip="10.7.7.1")
        self.assertTrue(any("nothing to authenticate" in w for w in w2))
        _, _, w3 = h.build_device_create(name="tmpl_only_x", subtype="router", sending_ips=["10.7.7.1"], sample_rate=1, plan_id=11,
                                         snmp_community="c", monitoring_template_id="5")
        self.assertTrue(any("NMS" in w for w in w3))

    def test_v3_secrets_not_returned(self):
        v3 = h.snmp_v3_conf("user", "SHA", "authpass", "AES-128", "privpass")
        req, _, _ = h.build_device_create(name="snmp_v3_rtr", subtype="router", sending_ips=["10.7.7.2"], sample_rate=1,
                                          plan_id=11, snmp_ip="10.7.7.2", snmp_v3=v3)
        r = self.client.send(req)
        self.assertTrue(r.ok, r.error)
        self.assertNotIn("authpass", json.dumps(r.data))
        self.assertTrue(h.unwrap_one(r.data, "device")["deviceSnmpV3ConfEnabled"])


class TestNms(Base):
    def test_build_nms_config_shapes(self):
        nms, errs = h.build_nms_config("agent-1", "10.8.8.8", "snmp_v2c_cred", "161", "5", "st_cred", "6030", "10s", True)
        self.assertEqual(errs, [])
        self.assertEqual(nms, {"agentId": "agent-1", "ipAddress": "10.8.8.8",
                               "snmp": {"credentialName": "snmp_v2c_cred", "port": 161, "timeout": "5s"},
                               "st": {"credentialName": "st_cred", "port": 6030, "timeout": "10s", "secure": True}})
        ping, _ = h.build_nms_config("agent-1", "10.8.8.8")
        self.assertEqual(ping, {"agentId": "agent-1", "ipAddress": "10.8.8.8"})           # no snmp = ping-only
        self.assertEqual(h.build_nms_config("", "", "")[0], None)                          # nothing entered -> no block
        for kw, frag in (({"agent_id": "", "ip_address": "10.8.8.8"}, "agent is required"),
                         ({"agent_id": "a", "ip_address": ""}, "IP address"),
                         ({"agent_id": "a", "ip_address": "nope"}, "valid IP"),
                         ({"agent_id": "a", "ip_address": "10.0.0.1", "snmp_port": "70000", "snmp_credential": "c"}, "port"),
                         ({"agent_id": "a", "ip_address": "10.0.0.1", "snmp_credential": "c", "snmp_timeout": "soon"}, "Timeout"),
                         ({"agent_id": "a", "ip_address": "10.0.0.1", "snmp_port": "161"}, "credential name is required")):
            n, e = h.build_nms_config(**kw)
            self.assertIsNone(n)
            self.assertTrue(any(frag in x for x in e), (kw, e))

    def test_create_with_nms_and_template(self):
        nms, _ = h.build_nms_config("agent-1", "10.8.8.9", "snmp_v2c_cred")
        req, errs, warns = h.build_device_create(name="nms_rtr_01", subtype="router", sending_ips=["10.8.8.9"], sample_rate=1000,
                                                 plan_id=11, snmp_ip="10.8.8.9", snmp_community="c",
                                                 monitoring_template_id="321", nms=nms)
        self.assertEqual(errs, [])
        self.assertFalse(any("NMS" in w for w in warns))                    # template + nms: no warning
        self.assertEqual(req.body["device"]["nms"], nms)
        self.assertEqual(req.body["device"]["monitoringTemplateId"], 321)
        r = self.client.send(req)                                           # validated against the real schema by the fake
        self.assertEqual(r.status, 200, r.error)
        dev = h.unwrap_one(r.data, "device")
        self.assertEqual(dev["nms"]["snmp"]["credentialName"], "snmp_v2c_cred")
        facts, notes = h.snmp_nms_report(dev)
        self.assertEqual(notes, [])
        self.assertIn(("nms.agentId", "agent-1"), [(f["field"], f["value"]) for f in facts])

    def test_update_adds_nms_and_keeps_everything_else(self):
        cur = h.unwrap_one(self.client.send(h.get_device_request("101")).data, "device")
        nms, _ = h.build_nms_config("agent-2", "192.0.2.1", "snmp_v3_cred", "1161", "3s")
        req, errs, warns = h.build_device_update(cur, {"nms": nms, "deviceSnmpCommunity": "again"})
        self.assertEqual(errs, [])
        self.assertNotIn("id", req.body["device"])                           # id is in the URL, not the body
        self.assertEqual(req.body["device"]["nms"], nms)
        self.assertEqual(req.body["device"]["monitoringTemplateId"], 3)
        self.assertEqual(req.body["device"]["deviceDescription"], "lab router one")
        put, _, msg = h.execute_device_update(self.client, "101", {"nms": nms, "deviceSnmpCommunity": "again"}, req.body)
        self.assertTrue(put.ok, put.error)
        self.assertEqual(self.rec("101")["nms"]["agentId"], "agent-2")
        self.assertEqual(self.rec("101")["deviceSnmpCommunity"], "again")
        # a later unrelated update must carry the nms block along (GET returns it, the merge keeps it)
        cur2 = h.unwrap_one(self.client.send(h.get_device_request("101")).data, "device")
        req2, _, _ = h.build_device_update(cur2, {"deviceSampleRate": 77})
        self.assertEqual(req2.body["device"]["nms"], nms)

    def test_update_gives_snmp_to_a_flow_only_device(self):
        """The fix for a device that was added with no SNMP info."""
        cur = h.unwrap_one(self.client.send(h.get_device_request("102")).data, "device")
        facts, notes = h.snmp_nms_report(cur)
        self.assertTrue(any("flow-only" in n for n in notes))
        ch = {"deviceSnmpCommunity": "newcomm"}
        req, errs, warns = h.build_device_update(cur, ch)
        self.assertEqual(errs, [])
        self.assertEqual(req.body["device"]["deviceSnmpIp"], "192.0.2.2")     # defaulted from the sending IP
        put, _, _ = h.execute_device_update(self.client, "102", ch, req.body)
        self.assertTrue(put.ok, put.error)
        after = h.unwrap_one(self.client.send(h.get_device_request("102")).data, "device")
        self.assertEqual(after["snmpEnabled"], "true")
        self.assertEqual(after["deviceSnmpIp"], "192.0.2.2")

    def test_bulk_csv_nms_columns(self):
        csv_text = ("device_name,sending_ips,device_sample_rate,device_snmp_ip,device_snmp_community,nms_agent_id,"
                    "nms_ip_address,nms_snmp_credential,nms_snmp_port,nms_snmp_timeout,monitoring_template_id,flow_snmp_credential_name\n"
                    "nms_bulk_01,198.51.100.21,1000,198.51.100.21,public,agent-1,198.51.100.21,snmp_v2c_cred,161,2s,55,\n"
                    "nms_bulk_02,198.51.100.22,1000,,,,,snmp_v2c_cred,,,,\n"            # agent from default, ip from sending ip
                    "nms_bulk_03,198.51.100.23,1000,,,agent-1,,,,,,\n"                  # ping-only
                    "nms_bulk_04,198.51.100.24,1000,,,,,snmp_v2c_cred,,,,\n"            # no agent at all -> error
                    "nms_bulk_05,198.51.100.25,1000,,,,,,,,,vault_flow_cred\n")
        rows = h.plan_bulk_devices(csv_text, [], [], [], default_plan_id=11, default_agent_id=None)
        self.assertEqual([r["action"] for r in rows], ["create", "error", "create", "error", "create"])
        self.assertIn("agent is required", " ".join(rows[1]["messages"]))
        rows = h.plan_bulk_devices(csv_text, [], [], [], default_plan_id=11, default_agent_id="agent-2")
        self.assertEqual([r["action"] for r in rows], ["create"] * 5)
        b1 = rows[0]["request"].body["device"]
        self.assertEqual(b1["nms"], {"agentId": "agent-1", "ipAddress": "198.51.100.21",
                                     "snmp": {"credentialName": "snmp_v2c_cred", "port": 161, "timeout": "2s"}})
        self.assertEqual(b1["monitoringTemplateId"], 55)
        self.assertEqual(rows[1]["request"].body["device"]["nms"]["agentId"], "agent-2")
        self.assertEqual(rows[1]["request"].body["device"]["nms"]["ipAddress"], "198.51.100.22")
        self.assertNotIn("snmp", rows[2]["request"].body["device"]["nms"])
        self.assertEqual(rows[4]["request"].body["device"]["flowSnmpCredentialName"], "vault_flow_cred")
        for r in rows:
            res = self.client.send(r["request"])
            self.assertEqual(res.status, 200, (r["name"], res.error))        # strict schema check by the fake
        t = h.plan_bulk_devices(h.DEVICE_CSV_TEMPLATE, [], [], [], default_plan_id=11, default_sample_rate=1,
                                default_agent_id="AGENT-ID-FROM-PORTAL")
        self.assertEqual([r["action"] for r in t], ["create", "create"])
        self.assertEqual(t[1]["request"].body["device"]["nms"]["snmp"]["credentialName"], "my_snmp_credential")

    def test_pickers_agents_and_credentials(self):
        agents = h.unwrap(self.client.send(h.READ_REQUESTS["agents"]).data, "agents")
        opts = h.agent_options(agents)
        self.assertEqual(sorted(opts.values()), ["agent-1", "agent-2"])
        self.assertTrue(any("dc-agent-1" in k and "[Up]" in k for k in opts))
        c = h.fetch_credentials(self.client)
        self.assertTrue(c["ok"])
        self.assertEqual(h.credential_options(c["items"]), ["snmp_v2c_cred", "snmp_v3_cred"])      # SNMP types only
        self.assertEqual(h.credential_options(c["items"], snmp_only=False)[0], "bgp_md5")

    def test_credentials_failure_falls_back_to_text_box_only(self):
        self.fake.credentials_new_api = False
        c = h.fetch_credentials(self.client)
        self.assertFalse(c["ok"])
        self.assertEqual(c["items"], [])
        # only the newest credential endpoint was called - no older API is tried
        cred_calls = [x["path"] for x in self.fake.log if x["path"].startswith("/credential/")]
        self.assertEqual(cred_calls, ["/credential/v20261020alpha1/overviews"])

    def test_agents_forbidden_reports_error(self):
        self.fake.agents_forbidden = True
        r = self.client.send(h.READ_REQUESTS["agents"])
        self.assertEqual(r.status, 403)


class TestAddTestF5(Base):
    """'Add test F5 (simulator)': a device for the f5sim fake BIG-IP, validated against the real v6 schema."""

    def build(self, **kw):
        args = dict(sim_ip="192.168.1.50", plan_id=11, agent_id="agent-1", snmp_credential="snmp_v2c_cred")
        args.update(kw)
        return h.build_test_f5_device(**args)

    def test_body_matches_schema_and_prefills(self):
        req, errs, warns = self.build()
        self.assertEqual(errs, [])
        self.assertEqual((req.method, req.path), ("POST", DEV))
        import schema_check
        self.assertEqual(schema_check.validate("device.create", req.body), [])
        d = req.body["device"]
        self.assertEqual(d["deviceName"], "bigip_lab_01")
        self.assertRegex(d["deviceName"], r"^[A-Za-z0-9_]+$")
        self.assertEqual(d["deviceSubtype"], "router")
        self.assertIn(d["deviceSubtype"], h.ROUTER_SUBTYPES)
        self.assertEqual(d["sendingIps"], ["192.168.1.50"])
        self.assertEqual((d["deviceSnmpIp"], d["deviceSnmpCommunity"]), ("192.168.1.50", "kentiklab"))
        self.assertIs(d["minimizeSnmp"], False)
        self.assertEqual(d["deviceSampleRate"], 1000)
        self.assertEqual(d["planId"], 11)
        self.assertEqual(d["nms"], {"agentId": "agent-1", "ipAddress": "192.168.1.50",
                                    "snmp": {"credentialName": "snmp_v2c_cred"}})
        self.assertTrue(any("does not send flow" in w for w in warns))

    def test_send_to_strict_fake(self):
        req, errs, _ = self.build(name="bigip_lab_02", sim_ip="10.0.0.12", site_id=5, snmp_port="1161", snmp_timeout="3")
        self.assertEqual(errs, [])
        self.assertEqual(req.body["device"]["nms"]["snmp"], {"credentialName": "snmp_v2c_cred", "port": 1161, "timeout": "3s"})
        r = self.client.send(req)
        self.assertTrue(r.ok, r.error)
        dev = h.unwrap_one(r.data, "device")
        self.assertEqual(dev["deviceName"], "bigip_lab_02")
        self.assertNotIn("kentiklab", json.dumps(r.data))     # community never comes back

    def test_errors(self):
        for kw, frag in [({"sim_ip": ""}, "simulator's IP"), ({"sim_ip": "nope"}, "not a valid IP"),
                         ({"agent_id": ""}, "Universal agent"), ({"snmp_credential": ""}, "v2c credential"),
                         ({"community": ""}, "community"), ({"plan_id": None}, "Plan is required"),
                         ({"snmp_port": "70000"}, "port")]:
            req, errs, _ = self.build(**kw)
            self.assertIsNone(req, kw)
            self.assertTrue(any(frag in e for e in errs), (kw, errs))

    def test_port_warning(self):
        _, _, warns = self.build(snmp_port="1161")
        self.assertTrue(any("161" in w and "Classic" in w for w in warns))

    def test_detect_local_ipv4(self):
        ip = h.detect_local_ipv4()
        self.assertTrue(ip == "" or h.is_ip(ip))

    def test_version_bumped(self):
        self.assertEqual(h.APP_VERSION, "2.5.0")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestAgentPickerV250(Base):
    """v2.5.0: agent display name fallback, all agents listed, capabilities, clear errors."""

    ELLIS_SHAPE = {"agents": [
        # name empty, no alias; the portal shows the host name (install.hostMetadata.hostname)
        {"id": "6094", "running": True, "publicKey": "-----BEGIN PUBLIC KEY-----AAAA-----END PUBLIC KEY-----",
         "provisioningToken": "prov-secret-token",
         "config": {"name": "", "siteId": "5"},
         "install": {"id": "inst-1", "hostMetadata": {"hostname": "edragon-VMware-Virtual-Platform",
                                                      "os": "linux", "arch": "amd64"}}},
        {"id": "7001", "running": False, "config": {"name": "uanonsudo"}},
    ]}

    def test_display_name_falls_back_to_hostname(self):
        a = self.ELLIS_SHAPE["agents"][0]
        self.assertEqual(h.agent_display_name(a), ("edragon-VMware-Virtual-Platform", "host name"))

    def test_display_name_chain(self):
        self.assertEqual(h.agent_display_name({"id": "1", "alias": "al", "config": {"name": "nm"}})[0], "al")
        self.assertEqual(h.agent_display_name({"id": "1", "config": {"name": "nm"},
                                               "install": {"hostMetadata": {"hostname": "host"}}})[0], "nm")
        self.assertEqual(h.agent_display_name({"id": "42"}), ("agent 42", "id"))

    def test_options_list_every_agent_including_down_and_sorted(self):
        agents = h.parse_agents_response(self.ELLIS_SHAPE)
        opts = h.agent_options(agents)
        self.assertEqual(list(opts.values()), ["6094", "7001"])          # Up first, Down still listed
        labels = list(opts)
        self.assertIn("edragon-VMware-Virtual-Platform  [Up]  ID 6094", labels[0])
        self.assertIn("uanonsudo  [Down]  ID 7001", labels[1])
        self.assertFalse(any("(unnamed)" in l for l in labels))

    def test_parsing_variants(self):
        self.assertEqual(len(h.parse_agents_response({"agents": [{"id": "1"}, {"id": "2"}]})), 2)
        self.assertEqual(len(h.parse_agents_response([{"id": "1"}])), 1)
        self.assertEqual(h.parse_agents_response({"agents": []}), [])
        self.assertEqual(h.parse_agents_response(None), [])
        self.assertEqual(h.parse_agents_response({"unexpected": {}}), [])

    def test_duplicate_labels_do_not_hide_an_agent(self):
        opts = h.agent_options([{"id": "1", "running": True, "config": {"name": "same"}},
                                {"id": "2", "running": True, "config": {"name": "same"}}])
        self.assertEqual(sorted(opts.values()), ["1", "2"])

    def test_fetch_agents_adds_capabilities(self):
        self.fake.agents = self.ELLIS_SHAPE["agents"]
        self.fake.agent_caps = {"6094": [{"name": "Device Configuration Sync", "enabled": True},
                                         {"name": "DNS OTT Tap", "enabled": True},
                                         {"name": "NMS", "enabled": True},
                                         {"name": "Flow Proxy", "enabled": True},
                                         {"name": "Synthetics", "enabled": False},
                                         {"name": "Host Agent", "enabled": True}]}
        e = h.fetch_agents(self.client)
        self.assertTrue(e["ok"])
        opts = h.agent_options(e["items"])
        first = list(opts)[0]
        self.assertEqual(opts[first], "6094")
        self.assertIn("Device Configuration Sync, DNS OTT Tap, NMS, +3 more", first)
        self.assertEqual(list(opts.values()), ["6094", "7001"])

    def test_capabilities_failure_keeps_agents(self):
        self.fake.caps_status = 403
        e = h.fetch_agents(self.client)
        self.assertTrue(e["ok"])
        self.assertEqual(len(e["items"]), 2)
        self.assertEqual(e["caps_status"], 403)

    def test_agents_403_and_404_keep_status_and_raw(self):
        self.fake.agents_forbidden = True
        e = h.fetch_agents(self.client)
        self.assertFalse(e["ok"])
        self.assertEqual(e["status"], 403)
        self.assertEqual(e["items"], [])
        self.assertIn("permission denied", json.dumps(e["raw"]))
        self.fake.agents_forbidden = False
        self.fake.agents_status = 404
        e = h.fetch_agents(self.client)
        self.assertFalse(e["ok"])
        self.assertEqual(e["status"], 404)

    def test_agents_empty_list(self):
        self.fake.agents = []
        e = h.fetch_agents(self.client)
        self.assertTrue(e["ok"])
        self.assertEqual(e["items"], [])
        self.assertEqual(h.agent_options(e["items"]), {})

    def test_raw_agents_response_masks_keys_and_tokens(self):
        masked = json.dumps(h.mask_secrets(self.ELLIS_SHAPE))
        self.assertNotIn("prov-secret-token", masked)
        self.assertNotIn("BEGIN PUBLIC KEY", masked)
        self.assertIn("edragon-VMware-Virtual-Platform", masked)
