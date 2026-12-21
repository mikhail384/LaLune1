"""Actual loopback binds and fake component socket tables; no VPS or installers."""
import contextlib
import errno
import io
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

import host_info
import panel


class PanelBindTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))

    def occupy(self, family, host, port=0):
        s = self.stack.enter_context(socket.socket(family, socket.SOCK_STREAM))
        if family == socket.AF_INET6:
            s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        s.bind((host, port))
        s.listen(1)
        return s

    def bind(self, port, explicit=None, bind="127.0.0.1", auto=True):
        server = panel.bind_panel(bind, explicit, auto, self.tmp / "db", self.tmp, "fixture",
                                  preferred=port)
        self.addCleanup(server.server_close)
        return server

    def test_real_listener_falls_back_and_locked_port_survives_restart(self):
        other = self.occupy(socket.AF_INET, "127.0.0.1")
        original = other.getsockname()[1]
        server = self.bind(original)
        chosen = server.server_port
        self.assertNotEqual(original, chosen)
        self.assertEqual(server.socket.getsockname(), ("127.0.0.1", chosen))
        with socket.create_connection(("127.0.0.1", chosen), timeout=1):
            pass
        server.server_close()
        second = self.bind(original)
        self.assertEqual(second.server_port, chosen)
        second.server_close()
        self.occupy(socket.AF_INET, "127.0.0.1", chosen)
        # Do not silently move a remembered listener if someone now uses that port.
        with self.assertRaises(OSError) as exc:
            self.bind(original)
        self.assertEqual(exc.exception.errno, errno.EADDRINUSE)
        self.assertEqual(other.getsockname()[1], original)

    def test_explicit_and_container_ports_do_not_move_on_conflict(self):
        original = self.occupy(socket.AF_INET, "127.0.0.1").getsockname()[1]
        with self.assertRaises(OSError):
            self.bind(original, explicit=str(original))
        with self.assertRaises(OSError):
            self.bind(original, auto=False)
        with self.assertRaises(ValueError):
            self.bind(original, bind="0.0.0.0", auto=True)
        for port in ("0", "65536"):
            with self.assertRaises(ValueError):
                self.bind(original, explicit=port)

    def test_ipv6_listener_is_considered_when_starting_ipv4(self):
        try:
            v6 = self.occupy(socket.AF_INET6, "::1")
        except OSError as err:
            if err.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT):
                self.skipTest("IPv6 loopback unavailable")
            raise
        busy = v6.getsockname()[1]
        server = self.bind(busy)
        self.assertNotEqual(server.server_port, busy)
        self.assertEqual(v6.getsockname()[1], busy)

    def test_auto_pinned_conflict_in_opposite_family_never_moves(self):
        helper = self.occupy(socket.AF_INET, "127.0.0.1")
        candidate = helper.getsockname()[1]
        helper.close()
        server = self.bind(candidate)
        actual = server.server_port
        server.server_close()
        try:
            self.occupy(socket.AF_INET6, "::1", actual)
        except OSError as err:
            if err.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT):
                self.skipTest("IPv6 loopback unavailable")
            raise
        for pinned in (None, str(actual)):  # recorded in SQLite, then in root env
            with self.assertRaises(OSError) as exc:
                self.bind(candidate, explicit=pinned)
            self.assertEqual(exc.exception.errno, errno.EADDRINUSE)
        # Legacy explicit non-auto listener is not newly prevented from binding
        # its original family just because a different family is independently used.
        old = self.bind(candidate, explicit=str(actual), auto=False)
        self.assertEqual(old.server_port, actual)

    def test_parallel_first_bind_only_publishes_one_choice(self):
        # A concurrent chooser commits between real bind and pin. Our unpublished
        # listener must be closed; the previously committed port wins.
        first = self.occupy(socket.AF_INET, "127.0.0.1")
        candidate = first.getsockname()[1]
        first.close()
        def commit_other(_, port):
            with contextlib.closing(panel.connect(self.tmp / "db")) as db, db:
                db.execute("INSERT INTO first_bind VALUES (1,?)", (port,))
        with patch.object(panel, "check_peer_loopback_family", side_effect=commit_other):
            with self.assertRaises(RuntimeError):
                self.bind(candidate)
        self.occupy(socket.AF_INET, "127.0.0.1", candidate)

    def test_systemd_notified_only_of_bound_port_no_secrets(self):
        path = str(self.tmp / "notify")
        port = self.occupy(socket.AF_INET, "127.0.0.1").getsockname()[1]
        server = self.bind(port)
        # AF_UNIX datagrams are disabled in the cloud sandbox: verify the exact
        # systemd wire contract on a mock, not a purported live systemd daemon.
        with patch.dict(os.environ, {"NOTIFY_SOCKET": path}), patch.object(panel.socket, "socket") as create:
            panel.systemd_ready(server.server_port)
            create.assert_called_once_with(socket.AF_UNIX, socket.SOCK_DGRAM)
            outgoing = create.return_value.__enter__.return_value
            outgoing.connect.assert_called_once_with(path)
            outgoing.sendall.assert_called_once_with(f"READY=1\nSTATUS=LaLuneHTTP {server.server_port}".encode())

    def test_component_conflicts_consider_tcp_and_udp_in_both_families(self):
        occupied = {name: set() for name in ("tcp", "tcp6", "udp", "udp6")}
        def procfile(path, **kw):
            name = Path(path).name
            contents = "header\n" + "".join(f" 0: 00000000:{p:04X} 00000000:0000 0A\n" for p in occupied[name])
            return io.StringIO(contents)
        with patch("builtins.open", side_effect=procfile):
            for proto in panel.INSTALLABLE_CORES:
                self.assertEqual(host_info.core_port_capacity(proto), "available")
            occupied["udp6"].update([46000, *range(46100, 46297, 4)])
            self.assertEqual(host_info.core_port_capacity("RoVS"), "conflict")
            occupied["tcp6"].update(range(9080, 9130))
            self.assertEqual(host_info.core_port_capacity("ToTS"), "conflict")
            occupied["udp"].update(range(56000, 56050))
            self.assertEqual(host_info.core_port_capacity("MRTT"), "conflict")
        with patch("builtins.open", side_effect=PermissionError()):
            self.assertEqual(host_info.core_port_capacity("MRTT"), "unknown")
