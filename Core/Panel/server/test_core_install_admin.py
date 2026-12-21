"""Install UI's HTTP contract. Local dummy helper only; never runs a core."""
import contextlib
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

import panel


class InstallHttpTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.server = panel.create_server(("127.0.0.1", 0), Path(tmp.name) / "db", tmp.name, "fixture-admin")
        self.addCleanup(self.server.server_close)
        self.server.host.admin = True
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)
        self.endpoint = "http://127.0.0.1:%d/api/host/install" % self.server.server_port
        self.opener = build_opener(ProxyHandler({}))

    def http(self, body=None, admin=True):
        headers = {"Content-Type": "application/json"}
        if admin:
            headers["Authorization"] = "Bearer fixture-admin"
        req = Request(self.endpoint, headers=headers,
                      data=None if body is None else json.dumps(body).encode())
        try:
            response = self.opener.open(req, timeout=2)
        except HTTPError as error:
            response = error
        with contextlib.closing(response):
            return response.status, json.load(response)

    def complete(self):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            status, state = self.http()
            self.assertEqual(status, 200)
            if state["state"] != "running":
                return state
            time.sleep(.005)
        self.fail("Install queue did not terminate")

    def test_denied_invalid_and_manual_only(self):
        with patch.object(self.server.host, "action") as action:
            for body in (None, {"protocol":"all", "host":"192.0.2.1"}):
                self.assertEqual(self.http(body, admin=False)[0], 401)
            for proto, addr in (("bad","192.0.2.1"), ("Jorey","192.0.2.1"),
                                ("CSQTTR","192.0.2.1"), ("all",True), ("all",123),
                                ("all",None), ("all",[]), ("all","bad")):
                with self.subTest(protocol=proto, address=addr):
                    self.assertEqual(self.http({"protocol":proto, "host":addr})[0],400)
            self.server.host.admin = False
            self.assertNotEqual(self.http({"protocol":"all","host":"192.0.2.1"})[0],202)
            action.assert_not_called()

    def test_mixed_and_wrong_response_then_new_successful_request(self):
        records = [{"ok":True,"management":{"token":"not-for-status"}}, [], {"ok":False}]
        with patch.object(self.server.host, "action", side_effect=records) as action, \
             patch.object(panel, "configure_installed_core") as configure:
            self.assertEqual(self.http({"protocol":"all","host":" 192.0.2.1 "})[0],202)
            state = self.complete()
            self.assertEqual(state["state"],"partial")
            self.assertEqual([x["state"] for x in state["items"]],["done","error","error"])
            self.assertNotIn("not-for-status",json.dumps(state))
            self.assertEqual([c.args[1] for c in action.call_args_list], [p.lower() for p in panel.INSTALLABLE_CORES])
            self.assertTrue(all(c.args[2] == "192.0.2.1" for c in action.call_args_list))
            configure.assert_called_once()
        with patch.object(self.server.host, "action", return_value={"ok":True}), \
             patch.object(panel, "configure_installed_core"):
            self.assertEqual(self.http({"protocol":"MRTT","host":"192.0.2.1"})[0],202)
            self.assertEqual(self.complete()["state"],"done")

    def test_unverified_management_not_success(self):
        with patch.object(self.server.host,"action",return_value={"ok":True,"management":{"token":"fake"}}), \
             patch.object(panel,"configure_installed_core",side_effect=ValueError("private-failure")):
            self.assertEqual(self.http({"protocol":"MRTT","host":"192.0.2.1"})[0],202)
            state = self.complete()
            self.assertEqual((state["state"],state["items"][0]["state"]),("partial","unconfigured"))
            self.assertNotIn("private-failure", json.dumps(state))
            self.assertNotIn("fake", json.dumps(state))

    def test_timeout_unexpected_error_and_foreign_reply(self):
        replies=[subprocess.TimeoutExpired("private-helper",1),RuntimeError("private-error"),{"ok":True,"protocol":"wrong"}]
        with patch.object(self.server.host,"action",side_effect=replies), \
             patch.object(panel,"configure_installed_core") as configure:
            self.assertEqual(self.http({"protocol":"all","host":"192.0.2.1"})[0],202)
            state=self.complete()
            self.assertEqual(state["state"],"error")
            self.assertTrue(all(i["state"]=="error" for i in state["items"]))
            self.assertNotIn("private",json.dumps(state))
            configure.assert_not_called()

    def test_known_helper_message_stays_actionable(self):
        message = "Другое ядро уже устанавливается"
        with patch.object(self.server.host, "action", side_effect=ValueError(message)):
            self.assertEqual(self.http({"protocol": "MRTT", "host": "192.0.2.1"})[0], 202)
            self.assertEqual(self.complete()["items"][0]["error"], message)

    def test_conflicting_second_request_never_replaces_running_job(self):
        entered, release = threading.Event(), threading.Event()
        def hold(*_):
            entered.set()
            release.wait(2)
            return {"ok":True}
        with patch.object(self.server.host,"action",side_effect=hold) as action, \
             patch.object(panel,"configure_installed_core"):
            try:
                self.assertEqual(self.http({"protocol":"MRTT","host":"192.0.2.1"})[0],202)
                self.assertTrue(entered.wait(2))
                self.assertNotEqual(self.http({"protocol":"all","host":"192.0.2.1"})[0],202)
            finally:
                release.set()
            self.assertEqual(self.complete()["state"],"done")
            self.assertEqual(action.call_count,1)


class BundlePreflightTests(unittest.TestCase):
    def test_bundle_intact_modified_missing_and_symlink(self):
        folder=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            package=Path(tmp)
            script=package/"install-host.sh"
            shutil.copyfile(folder/"install-host.sh",script)
            source=folder/"cores" if (folder/"cores").is_dir() else folder.parents[1]/"Frontend/updater"
            cores=package/"cores"
            cores.mkdir()
            for proto in panel.INSTALLABLE_CORES:
                name=proto.lower()+"-server.sh"
                shutil.copyfile(source/name,cores/name)
            def verify():
                return subprocess.run(["bash",str(script),"--verify-core-bundle"],capture_output=True,timeout=3).returncode
            self.assertEqual(verify(),0)
            changed=cores/"tots-server.sh"
            changed.write_bytes(changed.read_bytes()+b"\n")
            self.assertNotEqual(verify(),0)
            changed.unlink()
            self.assertNotEqual(verify(),0)
            changed.symlink_to(source/changed.name)
            self.assertNotEqual(verify(),0)
