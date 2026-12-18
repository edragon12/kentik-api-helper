"""Drive the real Streamlit UI headlessly (streamlit.testing AppTest) against the fake API."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from fake_kentik import FakeKentik, GOOD_EMAIL, GOOD_TOKEN   # noqa: E402

try:
    from streamlit.testing.v1 import AppTest
except Exception:        # pragma: no cover
    AppTest = None

APP = os.path.join(os.path.dirname(__file__), "..", "kentik_api_helper.py")


@unittest.skipIf(AppTest is None, "streamlit not installed")
class TestUI(unittest.TestCase):
    def setUp(self):
        self.fake = FakeKentik()
        os.environ["KENTIK_API_BASE_URL"] = self.fake.start()
        self.at = AppTest.from_file(APP, default_timeout=30)
        self.at.run()
        self.at.sidebar.text_input(key="email").set_value(GOOD_EMAIL)
        self.at.sidebar.text_input(key="token").set_value(GOOD_TOKEN)
        self.at.run()

    def tearDown(self):
        self.fake.stop()
        os.environ.pop("KENTIK_API_BASE_URL", None)

    def choose(self, action):
        self.at.selectbox(key="action").set_value(action)
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])

    def button(self, label_part):
        return next(b for b in self.at.button if label_part in b.label)

    def writes(self):
        return [x for x in self.fake.log if x["method"] != "GET"]

    def test_loads_without_errors_and_hides_token(self):
        self.assertFalse(self.at.exception)
        self.assertEqual(self.at.sidebar.text_input(key="token").proto.type, 1)   # 1 = PASSWORD (masked)

    def test_connection_test(self):
        self.button("Test connection").click()
        self.at.run()
        self.assertTrue(any("Connected" in s.value for s in self.at.sidebar.success))

    def test_bad_token_shows_hint(self):
        self.at.sidebar.text_input(key="token").set_value("nope")
        self.at.run()
        self.button("Test connection").click()
        self.at.run()
        self.assertTrue(any("401" in e.value or "Failed" in e.value for e in self.at.sidebar.error))

    def test_list_devices_masks_nothing_sensitive_in_table(self):
        self.choose("Read - List devices")
        self.button("Load devices").click()
        self.at.run()
        self.assertFalse(self.at.exception)
        self.assertEqual(len(self.at.dataframe), 1)
        raw = str([j.value for j in self.at.json])
        self.assertNotIn("secret-community", raw)      # masked by default

    def test_add_device_preview_then_send(self):
        self.choose("Write - Add a device")
        self.at.text_input(key="ad_name").set_value("ui_test_rtr_01")
        self.at.text_area(key="ad_ips").set_value("203.0.113.5")
        self.at.text_input(key="ad_tmpl").set_value("12345")
        self.at.text_input(key="ad_comm").set_value("ui-community")
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])
        self.assertEqual(self.writes(), [])             # preview only - nothing sent yet
        codes = [c.value for c in self.at.code]
        badges = [h.proto.body for h in self.at.get("html")]          # v2.2: colored method badge + URL
        self.assertTrue(any('kah-badge" style="background:#1D5FBF' in b and ">POST</span>" in b
                            and "/device/v202504beta2/device</code>" in b for b in badges), badges)
        shown = str([j.value for j in self.at.json]) + str(codes) + str(badges)
        self.assertNotIn(GOOD_TOKEN, shown)
        self.assertIn("monitoringTemplateId", shown)
        self.button("Send: add device").click()
        self.at.run()
        w = self.writes()
        self.assertEqual(len(w), 1)
        d = w[0]["body"]["device"]
        self.assertEqual((d["deviceName"], d["planId"], d["deviceSampleRate"], d["monitoringTemplateId"]),
                         ("ui_test_rtr_01", 11, 1000, 12345))
        self.assertEqual(d["sendingIps"], ["203.0.113.5"])
        self.assertEqual(w[0]["path"], "/device/v202504beta2/device")
        self.assertEqual((d["deviceSnmpIp"], d["deviceSnmpCommunity"]), ("203.0.113.5", "ui-community"))   # IP defaulted
        self.assertNotIn("ui-community", str([j.value for j in self.at.json]))                             # masked in preview

    def test_add_device_snmp_default_requires_community(self):
        self.choose("Write - Add a device")
        self.at.text_input(key="ad_name").set_value("ui_test_rtr_03")
        self.at.text_area(key="ad_ips").set_value("203.0.113.7")
        self.at.run()
        self.assertTrue(any("SNMP community" in e.value for e in self.at.error))
        self.assertFalse([b for b in self.at.button if "Send: add device" in b.label])

    def test_add_device_flow_only_warns(self):
        self.choose("Write - Add a device")
        self.at.text_input(key="ad_name").set_value("ui_test_rtr_04")
        self.at.text_area(key="ad_ips").set_value("203.0.113.8")
        self.at.radio(key="ad_snmp_mode").set_value("Flow only (no SNMP)")
        self.at.run()
        self.assertTrue(any("flow-only" in w.value for w in self.at.warning), [w.value for w in self.at.warning])

    def test_add_device_with_nms_via_ui(self):
        self.choose("Write - Add a device")
        self.at.text_input(key="ad_name").set_value("ui_nms_rtr_01")
        self.at.text_area(key="ad_ips").set_value("203.0.113.9")
        self.at.text_input(key="ad_comm").set_value("c")
        self.at.checkbox(key="ad_nms_on").check()
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])
        self.assertTrue(any("NMS" in e.value for e in self.at.error))           # agent not chosen yet
        self.assertFalse([b for b in self.at.button if "Send: add device" in b.label])
        agent_sel = self.at.selectbox(key="ad_n_agent")
        agent_sel.set_value([o for o in agent_sel.options if "dc-agent-1" in o][0])
        self.at.selectbox(key="ad_n_cred").set_value("snmp_v2c_cred")
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])
        self.button("Send: add device").click()
        self.at.run()
        w = self.writes()
        self.assertEqual(len(w), 1)
        d = w[0]["body"]["device"]
        self.assertEqual(d["nms"], {"agentId": "agent-1", "ipAddress": "203.0.113.9",
                                    "snmp": {"credentialName": "snmp_v2c_cred"}})
        self.assertEqual(d["deviceSnmpIp"], "203.0.113.9")

    def test_show_device_explains_missing_snmp(self):
        self.choose("Read - Show one device")
        self.at.selectbox(key="show_dev").set_value("demo_rtr_two  [id 102]")
        self.at.run()
        self.button("Get device").click()
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])
        self.assertTrue(any("flow-only" in w.value for w in self.at.warning), [w.value for w in self.at.warning])

    def test_update_device_adds_snmp_to_flow_only_device(self):
        self.choose("Write - Update a device (sample rate / SNMP / template)")
        self.at.selectbox(key="ud_dev").set_value("demo_rtr_two  [id 102]")
        self.at.run()
        self.at.text_input(key="ud_102_comm").set_value("fixcomm")
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])
        self.button("Send: update device").click()
        self.at.run()
        w = self.writes()
        self.assertEqual(len(w), 1)
        d = w[0]["body"]["device"]
        self.assertEqual((d["deviceSnmpIp"], d["deviceSnmpCommunity"]), ("192.0.2.2", "fixcomm"))
        self.assertEqual(self.fake.devices[1]["deviceSnmpCommunity"], "fixcomm")

    def test_add_device_bad_template_blocks_send(self):
        self.choose("Write - Add a device")
        self.at.text_input(key="ad_name").set_value("ui_test_rtr_02")
        self.at.text_area(key="ad_ips").set_value("203.0.113.6")
        self.at.text_input(key="ad_tmpl").set_value("abc")
        self.at.run()
        self.assertTrue(any("template" in e.value.lower() for e in self.at.error))
        self.assertFalse([b for b in self.at.button if "Send: add device" in b.label])
        self.assertEqual(self.writes(), [])

    def test_update_device_read_merge_write_via_ui(self):
        self.choose("Write - Update a device (sample rate / SNMP / template)")
        self.at.text_input(key="ud_101_tmpl").set_value("777")
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])
        self.assertEqual(self.writes(), [])
        self.button("Send: update device").click()
        self.at.run()
        w = self.writes()
        self.assertEqual(len(w), 1)
        self.assertEqual((w[0]["method"], w[0]["path"]), ("PUT", "/device/v202504beta2/device/101"))
        d = w[0]["body"]["device"]
        self.assertEqual(d["monitoringTemplateId"], 777)
        self.assertEqual((d["deviceName"], d["planId"], d["siteId"], d["deviceDescription"], d["sendingIps"]),
                         ("demo_rtr_one", 11, 5, "lab router one", ["192.0.2.1"]))     # full object, not a patch
        self.assertEqual(self.fake.devices[0]["labels"], [1, 2])

    def test_add_labels_merge_via_ui(self):
        self.choose("Write - Add labels to devices (merge)")
        self.at.multiselect(key="al_devs").set_value(["demo_rtr_one  [id 101]"])
        self.at.multiselect(key="al_labs").set_value(["backup"])
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])
        self.assertEqual(self.writes(), [])
        self.button("Send 1 request").click()
        self.at.run()
        w = self.writes()
        self.assertEqual(len(w), 1)
        self.assertEqual(w[0]["method"], "PUT")
        self.assertEqual(w[0]["path"], "/device/v202504beta2/device/101/labels")
        self.assertEqual(w[0]["body"], {"labels": [{"id": 1}, {"id": 2}, {"id": 3}]})

    def _css(self):
        return "\n".join(h.proto.body for h in self.at.get("html"))

    def test_theme_toggle_defaults_to_dark_and_switches_to_light(self):
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])
        radio = self.at.sidebar.radio(key="theme_choice")
        self.assertIn("Dark", radio.value)
        css = self._css()
        self.assertIn("background: #14121C", css)              # dark page background
        self.assertNotIn("background: #F7F6FB", css)
        self.assertIn('const want = "Dark"', css)        # script switches Streamlit's own theme
        self.assertIn("kah-banner", css)                       # colored header banner
        radio.set_value([o for o in radio.options if "Light" in o][0])
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])
        css = self._css()
        self.assertIn("background: #F7F6FB", css)              # light page background
        self.assertNotIn("background: #14121C", css)
        self.assertIn('const want = "Light"', css)
        # back to dark
        radio = self.at.sidebar.radio(key="theme_choice")
        radio.set_value([o for o in radio.options if "Dark" in o][0])
        self.at.run()
        self.assertIn("background: #14121C", self._css())
        self.assertEqual(self.writes(), [])                    # theme changes never call the API

    def test_method_badges_have_distinct_colors(self):
        import kentik_api_helper as h
        colors = {m: h.method_badge_html(m, "/x").split("background:")[1].split(";")[0] for m in ("GET", "POST", "PUT", "DELETE")}
        self.assertEqual(len(set(colors.values())), 4)
        self.assertIn("&lt;id&gt;", h.method_badge_html("GET", "/x/<id>"))     # URL is HTML-escaped

    def test_raw_tab_selector_and_blocks_full_urls(self):
        self.at.text_input(key="raw_path").set_value("https://evil.example/x")
        self.at.run()
        self.assertTrue(any("Full URLs" in e.value for e in self.at.error))
        self.assertEqual(self.fake.log, [])
        self.at.text_input(key="raw_path").set_value("/plans/v202501alpha1")
        self.at.run()
        self.button("Send").click() if any(b.label == "Send" for b in self.at.button) else self.fail("no Send button")
        self.at.run()
        self.assertTrue(any(x["path"] == "/plans/v202501alpha1" for x in self.fake.log))
        self.assertEqual([s for s in self.at.selectbox if s.key == "raw_api"], [])      # no API-version selector any more

    def test_add_test_f5_via_ui(self):
        self.choose("Write - Add test F5 (simulator)")
        self.at.text_input(key="tf_ip").set_value("198.51.100.77")
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])
        self.assertFalse([b for b in self.at.button if "Send: add test F5" in b.label])   # agent/cred not chosen
        self.assertEqual(self.writes(), [])
        agent_sel = self.at.selectbox(key="tf_n_agent")
        agent_sel.set_value([o for o in agent_sel.options if "dc-agent-1" in o][0])
        self.at.selectbox(key="tf_n_cred").set_value("snmp_v2c_cred")
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])
        self.assertEqual(self.at.text_input(key="tf_n_ip").value, "198.51.100.77")   # follows the sim IP
        self.assertFalse([w.value for w in self.at.warning if "differs" in w.value or "Session State" in w.value])
        self.assertEqual(self.writes(), [])                      # preview only until Send
        self.button("Send: add test F5").click()
        self.at.run()
        w = self.writes()
        self.assertEqual(len(w), 1)
        d = w[0]["body"]["device"]
        self.assertEqual((d["deviceName"], d["deviceSubtype"], d["sendingIps"], d["deviceSnmpIp"], d["deviceSnmpCommunity"],
                          d["minimizeSnmp"]),
                         ("bigip_lab_01", "router", ["198.51.100.77"], "198.51.100.77", "kentiklab", False))
        self.assertEqual(d["nms"], {"agentId": "agent-1", "ipAddress": "198.51.100.77",
                                    "snmp": {"credentialName": "snmp_v2c_cred"}})


    def test_other_actions_render(self):
        for a in ["Read - List plans", "Read - List sites", "Read - List labels", "Read - Show one device",
                  "Write - Add test F5 (simulator)", "Write - Add a site", "Write - Create a label", "Write - Bulk add devices (CSV)",
                  "Write - Update a device (sample rate / SNMP / template)"]:
            self.choose(a)


if __name__ == "__main__":
    unittest.main(verbosity=2)


@unittest.skipIf(AppTest is None, "streamlit not installed")
class TestAgentPickerUIV250(unittest.TestCase):
    setUp = TestUI.setUp
    tearDown = TestUI.tearDown
    choose = TestUI.choose
    button = TestUI.button

    def open_nms(self):
        self.choose("Write - Add a device")
        self.at.checkbox(key="ad_nms_on").check()
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])

    def texts(self):
        out = []
        for kind in ("warning", "info", "caption", "error"):
            out += [str(e.value) for e in getattr(self.at, kind)]
        return "\n".join(out)

    def test_dropdown_shows_hostname_status_and_typed_field_is_secondary(self):
        self.fake.agents = [
            {"id": "6094", "running": True, "config": {"name": ""},
             "install": {"hostMetadata": {"hostname": "edragon-VMware-Virtual-Platform"}}},
            {"id": "7001", "running": False, "config": {"name": "uanonsudo"}},
        ]
        self.open_nms()
        opts = self.at.selectbox(key="ad_n_agent").options
        self.assertTrue(any("edragon-VMware-Virtual-Platform  [Up]  ID 6094" in o for o in opts), opts)
        self.assertTrue(any("uanonsudo  [Down]  ID 7001" in o for o in opts), opts)
        labels = [t.label for t in self.at.text_input]
        self.assertIn("Agent ID (only if not in the list)", labels)
        self.assertIn("Credential name (only if not in the list)", labels)
        exp = [e.label for e in self.at.expander]
        self.assertIn("Show raw agents response (secrets masked)", exp)
        self.assertIn("Show raw credentials response (secrets masked)", exp)
        self.assertTrue(any("2 Universal agents listed" in t for t in self.texts().split("\n")), self.texts())

    def test_agents_403_shows_status_and_scope_hint(self):
        self.fake.agents_forbidden = True
        self.open_nms()
        t = self.texts()
        self.assertIn("Could not list Universal agents (HTTP 403", t)
        self.assertIn("ua-admin:read", t)

    def test_agents_404_and_empty_are_not_silent(self):
        self.fake.agents_status = 404
        self.open_nms()
        self.assertIn("Could not list Universal agents (HTTP 404", self.texts())
        self.fake.agents_status = None
        self.fake.agents = []
        self.button("Refresh agents").click()
        self.at.run()
        self.assertFalse(self.at.exception, [e.value for e in self.at.exception])
        self.assertIn("Kentik returned 0 Universal agents", self.texts())
