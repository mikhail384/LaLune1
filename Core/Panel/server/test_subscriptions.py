"""Functional checks through the public HTTP panel interface; synthetic profiles only."""
import contextlib
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import panel


class FeedFlow(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "panel.db"
        self.server = panel.create_server(("127.0.0.1", 0), self.database, self.temp.name, "test-admin")
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": .03}, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)
        self.root = "http://127.0.0.1:%s" % self.server.server_port
        self.keys = ["x"*32, "y"*32, "z"*32]
        with contextlib.closing(panel.connect(self.database)) as db, db:
            for i, key in enumerate(self.keys):
                db.execute("INSERT INTO configs VALUES (?,?,?,?,?,?,?,?,?)", (
                    key, "Одинаковое имя", "Test", None, 0,
                    "test://fixture-%d" % i, "private-mgmt-id", "", 0))

    def request(self, path, method="GET", body=None, admin=False):
        headers = {"Content-Type": "application/json"}
        if admin:
            headers["Authorization"] = "Bearer test-admin"
        req = Request(self.root + path, method=method, headers=headers,
                      data=None if body is None else json.dumps(body).encode())
        try:
            response = urlopen(req, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response), response.headers

    def form(self, keys=None, expiry=0):
        return {"config_ids": self.keys[:2] if keys is None else keys, "name": "Учебная подборка", "expiry": expiry}

    def create(self):
        status, result, _ = self.request("/api/subscriptions", "POST", self.form(), admin=True)
        self.assertEqual(status, 201)
        return result

    def test_management_and_single_purpose_token(self):
        self.assertEqual(self.request("/api/subscriptions")[0], 401)
        self.assertEqual(self.request("/api/subscriptions", "POST", self.form())[0], 401)
        with contextlib.redirect_stderr(io.StringIO()) as log, contextlib.redirect_stdout(io.StringIO()) as out:
            item = self.create()
            path = item["path"]
            secret = path.split("/")[-1]
            status, feed, headers = self.request(path)
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
            self.assertEqual(feed, {"hoster": "Учебная подборка", "configs": [
                {"name": "Одинаковое имя", "protocol": "Test", "config": "test://fixture-0", "expires": "0"},
                {"name": "Одинаковое имя", "protocol": "Test", "config": "test://fixture-1", "expires": "0"}]})
            listed = self.request("/api/subscriptions", admin=True)[1]
            self.assertEqual(listed["subscriptions"][0]["config_ids"], self.keys[:2])
            self.assertNotIn(secret, json.dumps(listed))
            self.assertNotIn("test://", json.dumps(listed))
            self.assertEqual(self.request("/config/feed/" + item["id"])[0], 404)
            self.assertEqual(self.request("/api/subscriptions/" + item["id"] + "/revoke", "POST", {})[0], 401)
        self.assertNotIn(secret, log.getvalue() + out.getvalue())
        with contextlib.closing(panel.connect(self.database)) as db:
            self.assertNotIn(secret, "\n".join(db.iterdump()))
            self.assertEqual(db.execute("SELECT digest FROM feeds").fetchone()[0],
                             hashlib.sha256(secret.encode()).hexdigest())

    def test_expiry_requires_explicit_zero_and_failed_edits_keep_deadline(self):
        for invalid in (False, True, 0.0, None):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.request("/api/subscriptions", "POST", self.form(expiry=invalid), admin=True)[0], 400)
        for allowed in (0, "0"):
            self.assertEqual(self.request("/api/subscriptions", "POST", self.form(expiry=allowed), admin=True)[0], 201)
        st, item, _ = self.request("/api/subscriptions", "POST", self.form(expiry="2099-12-10"), admin=True)
        self.assertEqual(st, 201)
        before = self.request(item["path"])[1]
        self.assertNotEqual(before["configs"][0]["expires"], "0")
        for invalid in (False, 0.0):
            self.assertEqual(self.request("/api/subscriptions/" + item["id"], "PUT", self.form(expiry=invalid), admin=True)[0], 400)
        self.assertEqual(self.request(item["path"])[1], before)

    def test_public_link_on_tunnel_uses_configured_https_origin(self):
        self.server.public_url = "https://panel.example:8443/"
        item = self.create()
        self.assertEqual(item["url"], "https://panel.example:8443" + item["path"])
        for invalid in ("", "http://panel.example", "https://user:pass@panel.example"):
            self.server.public_url = invalid
            self.assertNotIn("url", self.create())

    def test_refresh_and_irreversible_link_revocation(self):
        a, b = self.create(), self.create()
        resource = "/api/subscriptions/" + a["id"]
        self.assertEqual(self.request(resource, "PUT", self.form([self.keys[2]]), admin=True)[0], 200)
        self.assertEqual([x["config"] for x in self.request(a["path"])[1]["configs"]], ["test://fixture-2"])
        self.assertEqual(len(self.request(b["path"])[1]["configs"]), 2)
        for _ in range(2):
            self.assertEqual(self.request(resource + "/revoke", "POST", {}, admin=True)[0], 200)
        self.assertEqual(self.request(a["path"])[0], 404)
        self.assertEqual(self.request(resource, "PUT", self.form(), admin=True)[0], 409)
        self.assertEqual(self.request(b["path"])[0], 200)

    def test_membership_deadlines_and_quota_rechecked_on_every_refresh(self):
        a = self.create()
        with contextlib.closing(panel.connect(self.database)) as db, db:
            expires = int(panel.NOW().timestamp()) + 600
            upstream = dt.datetime.fromtimestamp(expires, dt.timezone.utc).isoformat()
            db.execute("UPDATE configs SET expiry=?,upstream_expiry=? WHERE id=?", (expires+60, upstream, self.keys[0]))
            db.execute("INSERT INTO traffic_quotas VALUES (?,1,1)", (self.keys[1],))
        feed = self.request(a["path"])[1]["configs"]
        self.assertEqual(len(feed), 1)
        self.assertEqual(feed[0]["expires"], str(expires))
        with contextlib.closing(panel.connect(self.database)) as db, db:
            db.execute("UPDATE feeds SET expiry=? WHERE id=?", (expires-30, a["id"]))
        self.assertEqual(self.request(a["path"])[1]["configs"][0]["expires"], str(expires-30))
        with contextlib.closing(panel.connect(self.database)) as db, db:
            db.execute("UPDATE configs SET upstream_expiry=? WHERE id=?", ("2020-01-01T00:00:00Z", self.keys[0]))
        self.assertEqual(self.request(a["path"])[0], 410)
        with contextlib.closing(panel.connect(self.database)) as db, db:
            db.execute("UPDATE feeds SET expiry=1 WHERE id=?", (a["id"],))
        self.assertEqual(self.request(a["path"])[0], 404)
        self.assertEqual(self.request("/api/subscriptions", admin=True)[1]["subscriptions"][0]["status"], "expired")

    def test_failed_edit_preserves_old_membership_and_bounds(self):
        item = self.create()
        for bad in [[], ["a"*32], self.keys[:1]*2, [None], list(range(65))]:
            self.assertEqual(self.request("/api/subscriptions/"+item["id"], "PUT", self.form(bad), admin=True)[0], 400)
        for bad in ["not-a-day", "2020-01-01"]:
            self.assertEqual(self.request("/api/subscriptions", "POST", self.form(expiry=bad), admin=True)[0], 400)
        self.assertEqual(len(self.request(item["path"])[1]["configs"]), 2)
        with contextlib.closing(panel.connect(self.database)) as db, db:
            db.execute("UPDATE configs SET link=? WHERE id=?", ("x" * (2*1024**2), self.keys[0]))
        self.assertEqual(self.request("/api/subscriptions", "POST", self.form(), admin=True)[0], 400)

    def test_migration_is_idempotent(self):
        a = self.create()
        panel.initialize(self.database)
        self.assertEqual(len(self.request(a["path"])[1]["configs"]), 2)
        self.assertEqual(len(self.request("/api/configs", admin=True)[1]["configs"]), 3)


if __name__ == "__main__":
    unittest.main()
