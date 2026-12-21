"""Bootstrap contract on a synthetic host. No real unit queries, secrets, or installs."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

import host_info
import panel


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.tmp = tmp
        self.db = tmp / "test.sqlite"
        self.token = "local-testing-token-exactly-for-fixture"
        self.server = panel.create_server(("127.0.0.1", 0), self.db, tmp, self.token)
        stack.callback(self.server.server_close)
        self.server.host.admin = True
        thread = threading.Thread(target=self.server.serve_forever,
                                  kwargs={"poll_interval": .025}, daemon=True)
        thread.start()
        stack.callback(thread.join, 2)
        stack.callback(self.server.shutdown)
        self.endpoint = "http://127.0.0.1:%d/api/host/install" % self.server.server_port
        self.opener = build_opener(ProxyHandler({}))
        self.units = {}
        self.unit = stack.enter_context(patch.object(host_info, "local_unit_state",
                                                     side_effect=lambda u: self.units.get(u, "absent")))
        self.markers = {}
        self.marker = stack.enter_context(patch.object(host_info, "local_marker_state",
                                                       side_effect=lambda p: self.markers.get(p, "absent")))
        self.port_capacity = stack.enter_context(patch.object(host_info, "core_port_capacity", return_value="available"))
        self.helper = stack.enter_context(patch.object(self.server.host, "action"))
        self.configure = stack.enter_context(patch.object(panel, "configure_installed_core"))
        self.stack = stack

    def http(self, body=None, auth=True):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + self.token
        req = Request(self.endpoint, headers=headers,
                      data=None if body is None else json.dumps(body).encode())
        try:
            resp = self.opener.open(req, timeout=2)
        except HTTPError as exc:
            resp = exc
        with contextlib.closing(resp):
            return resp.status, json.load(resp)

    def done(self):
        until = time.monotonic() + 2
        while time.monotonic() < until:
            code, reply = self.http()
            self.assertEqual(code, 200)
            if reply["state"] != "running":
                self.assertEqual(reply["mode"], "bootstrap")
                return {item["protocol"]: item for item in reply["items"]}
            time.sleep(.005)
        self.fail("queue timed out")

    def bootstrap(self, **kw):
        req = {"mode": "bootstrap", "protocol": "all", "host": "192.0.2.1", **kw}
        self.assertEqual(self.http(req)[0], 202)
        return self.done()

    def save(self, proto, data):
        with contextlib.closing(panel.connect(self.db)) as db, db:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (proto, json.dumps(data)))

    def test_initial_pass_then_second_without_changes(self):
        def existing_helper(_, name, host):
            proto = next(p for p in panel.INSTALLABLE_CORES if p.lower() == name)
            self.units[host_info.LOCAL_UNITS[proto][0]] = "active"
            return {"ok": True, "login": "fixture-user-private", "password": "fixture-password-private",
                    "connection_password": "fixture-peer-private",
                    "management": {"url": "http://127.0.0.1:1234", "token": "private-fixture"}}
        self.helper.side_effect = existing_helper
        self.configure.side_effect = lambda _, p, data, **kw: self.save(
            p, {**data, **({"host": "192.0.2.1", "port": "31000"} if p == "RoVS" else
                           {"provider": "jazz"} if p == "ToTS" else {})})
        first = self.bootstrap()
        self.assertEqual({p for p, r in first.items() if r["state"] == "done"}, set(panel.INSTALLABLE_CORES))
        self.assertEqual([x.args[1] for x in self.helper.call_args_list], [p.lower() for p in panel.INSTALLABLE_CORES])
        self.assertTrue(all(first[p]["state"] != "done" for p in host_info.MANUAL_CORES))
        self.assertNotIn("private", json.dumps(first))
        self.assertNotIn("private", self.server.host.logs() if not self.server.host.admin else
                         "\n".join(self.server.host.messages))
        # Simulate the volatile job state being lost on a panel process restart.
        self.server.host.core_job = None
        second = self.bootstrap()
        self.assertTrue(all(second[p]["state"] == "retained" for p in panel.INSTALLABLE_CORES))
        self.assertTrue(all(second[p]["management"] == "not_probed" for p in panel.INSTALLABLE_CORES))
        self.assertNotIn("private-fixture", json.dumps(second))
        self.assertEqual(self.helper.call_count, 3)
        self.assertEqual(self.configure.call_count, 3)

    def admin(self, suffix, method="GET", data=None, auth=True):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + self.token
        req = Request(self.endpoint.replace("/host/install", suffix), method=method, headers=headers,
                      data=None if data is None else json.dumps(data).encode())
        try:
            resp = self.opener.open(req, timeout=2)
        except HTTPError as exc:
            resp = exc
        with contextlib.closing(resp):
            return resp.status, json.load(resp)

    def test_mobile_status_has_only_schema_enums_never_any_helper_payload(self):
        self.assertEqual(self.admin("/host/bootstrap-status")[1]["state"], "idle")
        self.assertEqual(self.admin("/host/bootstrap-status", auth=False)[0], 401)
        self.server.host.core_job = {"mode": "bootstrap", "state": "partial", "items": [
            {"protocol": "MRTT", "state": "done",
             "result": {"configured": True, "token": "fake-secret", "address": "fake-private", "password": "fake-password"}},
            {"protocol": "Soar", "state": "needs_setup", "service": "active", "note": "fake-note", "error": "fake-err"},
            {"protocol": "rogue-test", "state": "done"},
        ]}
        code, result = self.admin("/host/bootstrap-status")
        self.assertEqual(code, 200)
        self.assertEqual(set(result), {"schema", "mode", "state", "items"})
        self.assertEqual([x["protocol"] for x in result["items"]], ["MRTT", "Soar"])
        self.assertEqual(result["items"][0]["management"], "confirmed")
        self.assertEqual(result["items"][1]["management"], "not_probed")
        self.assertNotIn("fake", json.dumps(result))
        self.assertNotIn("rogue", json.dumps(result))

    def test_owner_form_stores_only_management_inputs_and_makes_no_call(self):
        endpoint = "/host/bootstrap-settings/ToTS"
        data = {"url": "https://api.example.invalid", "token": "private-fixture", "provider": "jazz"}
        with patch.object(panel, "upstream", side_effect=AssertionError("network not allowed")) as outbound:
            self.assertEqual(self.admin(endpoint, "PUT", data, auth=False)[0], 401)
            self.assertEqual(self.admin("/host/bootstrap-settings/Soar", "PUT", data)[0], 400)
            for extras in ({"providerData": {}}, {"hashes": "unused"}, {"wbSession": "unused"},
                           {"url": "http://remote.example.invalid"}, {"provider": "invalid"}):
                self.assertEqual(self.admin(endpoint, "PUT", {**data, **extras})[0], 400)
            self.save("ToTS", {**data, "providerData": {"owner-fixture": {"x": "keep-private"}}})
            code, result = self.admin(endpoint, "PUT", {**data, "token": ""})
            self.assertEqual((code, result), (200, {"saved": True, "management": "not_probed"}))
            self.assertEqual(self.admin(endpoint, "PUT", {**data, "url": "https://other.invalid"})[0], 400)
            with contextlib.closing(panel.connect(self.db)) as db:
                saved = panel.setting(db, "ToTS")
                self.assertEqual(saved["providerData"], {"owner-fixture": {"x": "keep-private"}})
                self.assertEqual(saved["token"], "private-fixture")
            outbound.assert_not_called()
        self.helper.assert_not_called()

    def test_partial_existing_and_nonlocal_rows_are_never_changed(self):
        self.units.update({"rovs.service": "active", "rovs25.service": "present",
                           "tots-server.service": "present"})
        self.save("MRTT", {"token": "private-old", "url": "https://previous.example.invalid"})
        self.save("Jorey", {"url": "https://manual.example.invalid", "token": "private-j"})
        rows = self.bootstrap()
        self.assertEqual(rows["RoVS"]["service"], "unknown")
        self.assertEqual(rows["ToTS"]["service"], "present")
        self.assertEqual(rows["MRTT"]["state"], "needs_setup")
        self.assertEqual(rows["Jorey"]["state"], "needs_setup")
        self.assertNotIn("private-", json.dumps(rows))
        self.helper.assert_not_called()
        self.configure.assert_not_called()
        with contextlib.closing(panel.connect(self.db)) as db:
            self.assertEqual(panel.setting(db, "MRTT")["token"], "private-old")

    def test_unknown_systemd_config_files_and_permission_failure_fail_closed(self):
        self.units["tots-server.service"] = "unknown"
        self.markers.update({"RoVS": "present", "MRTT": "unknown"})
        rows = self.bootstrap()
        self.assertTrue(all(rows[p]["state"] == "needs_setup" for p in panel.INSTALLABLE_CORES))
        self.helper.assert_not_called()
        self.configure.assert_not_called()

    def test_missing_host_does_not_hide_manual_entries(self):
        rows = self.bootstrap(host="")
        self.assertTrue(all(rows[p]["state"] == "needs_setup" for p in panel.INSTALLABLE_CORES))
        self.assertIn("Soar", rows)
        self.helper.assert_not_called()

    def test_no_remote_lookup_or_action_for_manual_soar(self):
        self.units["qa-existing.service"] = "active"
        self.markers.update({p: "present" for p in panel.INSTALLABLE_CORES})
        with patch.dict(os.environ, {"PANEL_SOAR_SYSTEMD_UNIT": "qa-existing.service",
                                     "PANEL_SOAR_ZONE": "example.invalid"}), \
             patch.object(panel.socket, "gethostbyname", side_effect=AssertionError("unexpected network lookup")):
            item = self.bootstrap()["Soar"]
        self.assertEqual((item["service"], item["state"]), ("active", "needs_setup"))
        self.assertEqual(item["management"], "not_probed")
        self.assertIn("Зона заявлена", item["note"])
        self.assertNotIn("example.invalid", item["note"])
        self.assertIn(("qa-existing.service",), [call.args for call in self.unit.call_args_list])
        self.helper.assert_not_called()
        self.configure.assert_not_called()

    def test_retry_after_failure_does_not_repeat_other_installs(self):
        self.markers.update({"RoVS": "present", "ToTS": "present"})
        self.helper.side_effect = [ValueError("test-failure"), {"ok": True, "management": {"token": "test"}}]
        self.assertEqual(self.bootstrap()["MRTT"]["state"], "error")
        self.assertEqual(self.bootstrap(protocol="MRTT")["MRTT"]["state"], "done")
        self.assertEqual([call.args[1] for call in self.helper.call_args_list], ["mrtt", "mrtt"])

    def test_exhausted_or_unreadable_port_range_never_launches_tool(self):
        for state in ("conflict", "unknown"):
            self.port_capacity.return_value = state
            rows = self.bootstrap()
            self.assertTrue(all(rows[p]["state"] == "needs_setup" for p in panel.INSTALLABLE_CORES))
        self.helper.assert_not_called()
        self.configure.assert_not_called()

    def test_auth_unknown_mode_protocol_and_host(self):
        req = {"mode": "bootstrap", "protocol": "all", "host": "192.0.2.1"}
        self.assertEqual(self.http(req, auth=False)[0], 401)
        for kwargs in ({"mode": "invalid"}, {"protocol": "unknown"},
                       {"protocol": "Soar"}, {"host": "not-an-address"}):
            self.assertEqual(self.http({**req, **kwargs})[0], 400)
        self.unit.assert_not_called()
        self.helper.assert_not_called()

    def test_actual_cli_loopback_handoff_with_synthetic_settings(self):
        # Same install-cores.sh payload/body/status as release. Replace only the
        # path to credentials and make the UID check succeed in a private fixture.
        path = Path(__file__).resolve().parents[1] / "install-cores.sh"
        script = self.tmp / "install-cores.sh"
        private = self.tmp / "fixture.env"
        private.write_text(f"PANEL_TOKEN={self.token}\nPANEL_PORT={self.server.server_port}\n")
        original = path.read_text()
        self.assertEqual(original.count("settings=/etc/lalune-panel/server.env"), 1)
        script.write_text(original.replace("settings=/etc/lalune-panel/server.env", f"settings='{private}'"))
        id_stub = self.tmp / "id"
        id_stub.write_text("#!/bin/sh\n[ \"$1\" = '-u' ] || exit 1\nprintf '0\\n'\n")
        id_stub.chmod(0o700)
        self.markers.update({p: "present" for p in panel.INSTALLABLE_CORES})
        env = {**os.environ, "PATH": f"{self.tmp}:/usr/bin:/bin"}
        completed = subprocess.run(["bash", str(script), "192.0.2.1"], env=env,
                                   capture_output=True, text=True, timeout=8)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("приняла очередь", completed.stdout)
        self.assertNotIn(self.token, completed.stdout + completed.stderr)
        self.assertTrue(self.done())
        self.helper.assert_not_called()


class BootstrapPrimitiveTests(unittest.TestCase):
    def test_exact_systemd_queries_and_failure_semantics(self):
        with patch.object(host_info.subprocess, "run") as run:
            self.assertEqual(host_info.local_unit_state("bad/name"), "unknown")
            run.assert_not_called()
            for rc, data, expected in (
                (0, "LoadState=loaded\nActiveState=active", "active"),
                (0, "LoadState=loaded\nActiveState=inactive", "present"),
                (0, "LoadState=masked\nActiveState=inactive", "unknown"),
                (4, "LoadState=not-found\nActiveState=inactive", "absent"),
                (1, "", "unknown"),
            ):
                run.return_value = subprocess.CompletedProcess([], rc, stdout=data)
                self.assertEqual(host_info.local_unit_state("test.service"), expected)
            self.assertEqual(run.call_args.args[0],
                             ["/usr/bin/systemctl", "show", "--no-pager", "--property=LoadState,ActiveState",
                              "--", "test.service"])

    def test_marker_detection_never_reads_or_follows_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            marker = directory / "old-config"
            marker.symlink_to(directory / "missing-target")
            with patch.dict(host_info.LOCAL_MARKERS, {"ToTS": (marker,)}):
                self.assertEqual(host_info.local_marker_state("ToTS"), "present")
                marker.unlink()
                self.assertEqual(host_info.local_marker_state("ToTS"), "absent")
                with patch.object(host_info.os, "lstat", side_effect=PermissionError()):
                    self.assertEqual(host_info.local_marker_state("ToTS"), "unknown")

    def test_concurrent_operator_settings_win_without_any_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            dbfile = Path(tmp) / "db"
            panel.initialize(dbfile)
            existing = {"url": "https://operator.example.invalid", "token": "keep-fixture"}
            def simultaneous_edit(*_, **kw):
                with contextlib.closing(panel.connect(dbfile)) as db, db:
                    db.execute("INSERT INTO settings VALUES (?,?)", ("MRTT", json.dumps(existing)))
                return {"passwords": []}
            with patch.object(panel, "upstream", side_effect=simultaneous_edit):
                with self.assertRaises(ValueError):
                    panel.configure_installed_core(dbfile, "MRTT", {"url": "https://localhost",
                                                 "token": "fresh-fixture"}, preserve_existing=True)
            with contextlib.closing(panel.connect(dbfile)) as db:
                self.assertEqual(panel.setting(db, "MRTT"), existing)
