"""Regression cases from the second review; no production Kea is contacted."""

import copy
import csv
import http.server
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kea_manager import i18n
from kea_manager.model import DhcpConfig, KeaProject
from kea_manager.model.backend import ApiBackend, ConfigConflictError
from kea_manager.model import leases
from kea_manager.util import ctrlsocket


class FakeService:
    """Stateful server with opaque revision tokens and optional normalization."""

    def __init__(self, family, revisions=True):
        self.family = family
        self.root = {f"Dhcp{family}": {f"subnet{family}": []}}
        self.revision = 1
        self.revisions = revisions
        self.calls = []
        self.on_test = None
        self.normalize = False
        self.fail_write = False
        self.lose_set_response = False
        self.endpoint = SimpleNamespace(client=lambda *a, **kw: self)

    def change(self):
        self.root[f"Dhcp{self.family}"]["server-tag"] = "external"
        self.revision += 1

    def send_command(self, command, arguments=None):
        self.calls.append((command, copy.deepcopy(arguments)))
        result = {"result": 0}
        if command == "config-get":
            result["arguments"] = copy.deepcopy(self.root)
        elif command == "config-test" and self.on_test:
            self.on_test()
        elif command == "config-set":
            self.root = copy.deepcopy(arguments)
            if self.normalize:
                self.root[f"Dhcp{self.family}"]["renew-timer"] = 300
            self.revision += 1
            if self.lose_set_response:
                raise ctrlsocket.ControlSocketError("lost response")
        elif command == "config-write" and self.fail_write:
            raise ctrlsocket.CommandError(1, "disk full")
        if self.revisions and command in ("config-get", "config-set"):
            result.setdefault("arguments", {})["hash"] = f"revision-{self.revision}"
        return result

    @property
    def mutations(self):
        return [name for name, _ in self.calls if name in ("config-set", "config-write")]


class TestConcurrentConfig(unittest.TestCase):
    def setUp(self):
        i18n.install("ru")
        self.v4, self.v6 = FakeService(4), FakeService(6)
        self.backend = ApiBackend(self.v4.endpoint, self.v6.endpoint)
        self.project = self.backend.load()
        self.v4.calls.clear()
        self.v6.calls.clear()

    def edit(self, family=4):
        self.project.service(family).dhcp["valid-lifetime"] = 600

    def test_external_change_blocks_all_writes_and_keeps_local_edits(self):
        self.edit(4)
        self.edit(6)
        self.v6.change()
        with self.assertRaises(ConfigConflictError):
            self.backend.save(self.project)
        self.assertEqual(self.v4.mutations + self.v6.mutations, [])
        self.assertEqual(self.project.dhcp6.dhcp["valid-lifetime"], 600)
        self.assertEqual(self.v6.root["Dhcp6"]["server-tag"], "external")

    def test_changed_during_validation_is_detected(self):
        self.edit()
        self.v4.on_test = self.v4.change
        with self.assertRaises(ConfigConflictError):
            self.backend.save(self.project)
        self.assertEqual(self.v4.mutations, [])

    def test_unchanged_other_family_is_not_reapplied(self):
        self.edit()
        self.v6.change()
        self.backend.save(self.project)
        self.assertEqual(self.v4.mutations, ["config-set", "config-write"])
        self.assertEqual(self.v6.calls, [])
        self.edit(6)
        with self.assertRaises(ConfigConflictError):
            self.backend.save(self.project)

    def test_normalized_config_and_second_save_use_returned_revision(self):
        self.v4.normalize = True
        self.edit()
        self.backend.save(self.project)
        self.project.dhcp4.dhcp["valid-lifetime"] = 900
        self.backend.save(self.project)
        self.assertEqual(self.v4.root["Dhcp4"]["valid-lifetime"], 900)
        self.assertEqual(self.v4.root["Dhcp4"]["renew-timer"], 300)
        self.v4.calls.clear()
        self.backend.save(self.project)
        self.assertEqual(self.v4.calls, [])

    def test_no_hash_falls_back_to_configuration_comparison(self):
        self.v4.revisions = False
        self.project = self.backend.load()
        self.edit()
        self.backend.save(self.project)
        self.v4.change()
        self.project.dhcp4.dhcp["valid-lifetime"] = 900
        before = len(self.v4.mutations)
        with self.assertRaises(ConfigConflictError):
            self.backend.save(self.project)
        self.assertEqual(len(self.v4.mutations), before)

    def test_write_retry_does_not_reapply_and_checks_for_external_changes(self):
        self.edit()
        self.v4.fail_write = True
        with self.assertRaises(ctrlsocket.CommandError):
            self.backend.save(self.project)
        self.v4.fail_write = False
        self.v4.calls.clear()
        self.backend.save(self.project)
        self.assertEqual(self.v4.mutations, ["config-write"])
        self.project.dhcp4.dhcp["valid-lifetime"] = 900
        self.backend.save(self.project, write=False)
        self.v4.change()
        self.v4.calls.clear()
        with self.assertRaises(ConfigConflictError):
            self.backend.save(self.project)
        self.assertEqual(self.v4.mutations, [])

    def test_unknown_result_requires_reload_before_retry(self):
        self.edit()
        self.v4.lose_set_response = True
        with self.assertRaises(ctrlsocket.ControlSocketError):
            self.backend.save(self.project)
        self.v4.calls.clear()
        with self.assertRaises(ConfigConflictError):
            self.backend.save(self.project)
        self.assertEqual(self.v4.calls, [])

    def test_save_without_loaded_baseline_is_rejected(self):
        backend = ApiBackend(self.v4.endpoint)
        with self.assertRaises(ConfigConflictError):
            backend.save(KeaProject(DhcpConfig.new(4)))
        self.assertEqual(self.v4.calls, [])


class TestOptionSelection(unittest.TestCase):
    def setUp(self):
        i18n.install("ru")

    def test_edit_selected_namespace_and_preserve_fields_on_rename(self):
        try:
            from kea_manager.ui.panels import OptionsPanel
        except ImportError:
            self.skipTest("tkinter недоступен")
        entries = [{"name": "boot-url", "space": "vendor-1", "data": "first"},
                   {"name": "boot-url", "space": "vendor-2", "code": 1,
                    "data": "second", "csv-format": False,
                    "client-classes": ["phones"], "user-context": {"keep": True}}]
        before = copy.deepcopy(entries)
        container = {"option-data": entries}
        panel = SimpleNamespace(cfg=DhcpConfig.new(4), container=container,
                                _selected_index=lambda: 1, wait_window=lambda d: None,
                                _refresh=Mock(), _notify=Mock(), grab_current=lambda: None)
        panel._option_dialog = lambda **kwargs: OptionsPanel._option_dialog(panel, **kwargs)
        for name in ("boot-url", "renamed-url"):
            dialog = SimpleNamespace(result=dict(name=name, data="changed", always_send=True))
            with patch("kea_manager.ui.panels.OptionDialog", return_value=dialog):
                OptionsPanel._edit(panel)
            self.assertEqual(entries[0], before[0])
            self.assertEqual(entries[1], dict(before[1], name=name, data="changed", **{"always-send": True}))

    def test_add_standard_option_does_not_change_vendor_or_class_option(self):
        for family in (4, 6):
            entries = [{"name": "test", "space": "vendor-1", "data": "vendor"},
                       {"name": "test", "client-classes": ["phones"], "data": "class"}]
            before = copy.deepcopy(entries)
            container = {"option-data": entries}
            DhcpConfig.set_option(container, "test", "global", family=family)
            self.assertEqual(entries[:2], before)
            self.assertEqual(entries[2]["data"], "global")

    def test_code_only_option_keeps_its_identity(self):
        container = {"option-data": [{"code": 200, "space": "dhcp4", "data": "first"}]}
        DhcpConfig.update_option(container, 0, "", "second")
        self.assertEqual(container["option-data"], [{"code": 200, "space": "dhcp4", "data": "second"}])


class TestLeaseDeletionTypes(unittest.TestCase):
    def setUp(self):
        i18n.install("ru")

    def test_ui_passes_selected_type_to_real_request_builder(self):
        try:
            from kea_manager.ui.panels import LeasesPanel
        except ImportError:
            self.skipTest("tkinter недоступен")
        for value, expected in (("0", "IA_NA"), ("1", "IA_TA"), ("2", "IA_PD"), ("IA_PD", "IA_PD")):
            with self.subTest(value=value):
                client = ctrlsocket.KeaClientBase()
                client._send_raw = Mock(return_value='{"result":0}')
                rec = leases.LeaseRecord("2001:db8:1::", lease_type=value)
                panel = SimpleNamespace(cfg=DhcpConfig.new(6), _selected_record=lambda: rec,
                                        api_backend=SimpleNamespace(lease_client=lambda f: client), reload=Mock())
                with patch("tkinter.messagebox.askyesno", return_value=True), patch("tkinter.messagebox.showinfo"):
                    LeasesPanel._delete(panel)
                request = json.loads(client._send_raw.call_args.args[0])
                self.assertEqual(request, {"command": "lease6-del", "arguments": {
                    "ip-address": rec.address, "type": expected}})
                panel.reload.assert_called_once()

    def test_unknown_v6_type_cannot_send_a_delete(self):
        client = ctrlsocket.KeaClientBase()
        client._send_raw = Mock()
        for value in ("", "99", "unexpected"):
            with self.assertRaises(ValueError):
                client.lease_del(6, "2001:db8::", lease_type=value)
        client._send_raw.assert_not_called()

    def test_v4_request_has_no_v6_type(self):
        client = ctrlsocket.KeaClientBase()
        client._send_raw = Mock(return_value='{"result":0}')
        client.lease_del(4, "192.0.2.10", lease_type="")
        self.assertEqual(json.loads(client._send_raw.call_args.args[0])["arguments"], {"ip-address": "192.0.2.10"})


class TestMemfileSnapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "leases.csv"
        self.row = dict(address="2001:db8::10", duid="00:01:02:03", valid_lifetime=3600,
                        expire=4102444800, subnet_id=1, hostname="old", state=0, lease_type=0, iaid=11)

    def write(self, suffix, rows):
        with open(str(self.path) + suffix, "w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(self.row))
            writer.writeheader()
            writer.writerows(rows)

    def read(self):
        return leases.read_leases(self.path, 6)

    def test_lfc_reads_input_then_current_and_applies_tombstones(self):
        self.write(".2", [self.row])
        self.write(".1", [dict(self.row, hostname="input")])
        self.write("", [])
        self.assertEqual(self.read()[0].hostname, "input")
        self.write("", [dict(self.row, hostname="current")])
        self.assertEqual(self.read()[0].hostname, "current")
        self.write("", [dict(self.row, valid_lifetime=0)])
        self.assertEqual(self.read(), [])

    def test_completed_replaces_old_inputs_instead_of_reviving_deleted_leases(self):
        self.write(".2", [self.row])
        self.write(".1", [dict(self.row, hostname="input")])
        self.write(".completed", [])
        self.write("", [])
        self.assertEqual(self.read(), [])
        self.write(".completed", [dict(self.row, hostname="completed")])
        self.assertEqual(self.read()[0].hostname, "completed")
        self.path.unlink()
        self.assertEqual(self.read()[0].hostname, "completed")

    def test_retries_after_rotation_during_read(self):
        self.write("", [self.row])
        original = leases._read_csv_rows
        rotated = False

        def rotate(path):
            nonlocal rotated
            if not rotated:
                rotated = True
                self.path.rename(str(self.path) + ".1")
                self.write("", [])
            return original(path)

        with patch.object(leases, "_read_csv_rows", side_effect=rotate):
            self.assertEqual(self.read()[0].hostname, "old")

    def test_rotation_is_retried_but_bounded(self):
        self.write("", [self.row])
        original = leases._read_csv_rows

        def replace(path):
            rows = original(path)
            self.write(".new", [self.row])
            Path(str(self.path) + ".new").replace(self.path)
            return rows

        with patch.object(leases, "_read_csv_rows", side_effect=replace) as reader:
            with self.assertRaisesRegex(OSError, "изменились"):
                self.read()
        self.assertEqual(reader.call_count, 3)

    def test_iaid_duid_type_and_address_notation_changes_replace_old_lease(self):
        new = dict(self.row, iaid=22, duid="00:01:02:04", hostname="new", lease_type=2,
                   address="2001:0db8:0:0:0:0:0:10")
        self.write("", [self.row, new])
        result = self.read()
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].hostname, "new")
        self.assertEqual(result[0].lease_type, "IA_PD")
        self.write("", [self.row, new, dict(new, valid_lifetime=0)])
        self.assertEqual(self.read(), [])


class ReplyServer:
    """Loopback HTTP server for size/framing/deadline integration tests."""

    def __init__(self, reply):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                try:
                    reply(self)
                except (BrokenPipeError, ConnectionResetError):
                    pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True)

    def __enter__(self):
        self.thread.start()
        return self.server.server_address[1]

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(1)


class TestResponseLimits(unittest.TestCase):
    def request(self, reply, limit=64, timeout=1):
        with ReplyServer(reply) as port:
            return ctrlsocket.KeaHttpClient("127.0.0.1", port, timeout=timeout,
                                            max_response_bytes=limit).send_command("status-get")

    def test_declared_length_is_rejected_without_waiting_for_body(self):
        def reply(handler):
            handler.send_response(200)
            handler.send_header("Content-Length", "1000000000")
            handler.end_headers()
        with self.assertRaisesRegex(ctrlsocket.ControlSocketError, "размер"):
            self.request(reply)

    def test_chunked_and_close_delimited_replies_are_bounded_including_errors(self):
        for chunked, status in ((False, 200), (True, 200), (False, 500), (True, 500)):
            def reply(handler):
                handler.send_response(status)
                if chunked:
                    handler.send_header("Transfer-Encoding", "chunked")
                handler.end_headers()
                data = b"x" * 65
                handler.wfile.write(b"41\r\n" + data + b"\r\n0\r\n\r\n" if chunked else data)
            with self.subTest(chunked=chunked, status=status), self.assertRaisesRegex(ctrlsocket.ControlSocketError, "размер"):
                self.request(reply)

    def test_valid_reply_at_exact_limit_and_truncated_reply(self):
        data = b'{"result":0}'
        for truncated in (False, True):
            def reply(handler):
                handler.send_response(200)
                handler.send_header("Content-Length", str(len(data) + int(truncated)))
                handler.end_headers()
                handler.wfile.write(data)
            if truncated:
                with self.assertRaisesRegex(ctrlsocket.ControlSocketError, "Неполный"):
                    self.request(reply, limit=len(data) + 1)
            else:
                self.assertEqual(self.request(reply, limit=len(data)), {"result": 0})

    def test_slow_body_cannot_extend_total_wait_indefinitely(self):
        def reply(handler):
            handler.send_response(200)
            handler.end_headers()
            for _ in range(100):
                handler.wfile.write(b" ")
                handler.wfile.flush()
                time.sleep(0.02)
        start = time.monotonic()
        with self.assertRaisesRegex(ctrlsocket.ControlSocketError, "время ожидания"):
            self.request(reply, limit=1024, timeout=0.2)
        self.assertLess(time.monotonic() - start, 1.5)

    def test_slow_headers_are_also_interrupted(self):
        def reply(handler):
            handler.wfile.write(b"HTTP/1.1 200 OK\r\nX-Slow: ")
            for _ in range(100):
                handler.wfile.write(b"x")
                handler.wfile.flush()
                time.sleep(0.02)
        start = time.monotonic()
        with self.assertRaisesRegex(ctrlsocket.ControlSocketError, "время ожидания"):
            self.request(reply, timeout=0.2)
        self.assertLess(time.monotonic() - start, 1.5)

    def test_unix_response_size_and_complete_reply_without_eof(self):
        for payload, limit in ((b"x" * 65, 64), (b'{"result":0}', 12)):
            with self.subTest(limit=limit), tempfile.TemporaryDirectory() as directory:
                path = str(Path(directory) / "control.sock")
                listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                listener.bind(path)
                listener.listen(1)
                done = threading.Event()

                def serve():
                    with listener:
                        conn, _ = listener.accept()
                        with conn:
                            while conn.recv(65536):
                                pass
                            conn.sendall(payload)
                            done.wait(1)

                thread = threading.Thread(target=serve, daemon=True)
                thread.start()
                try:
                    client = ctrlsocket.KeaControlSocket(path, timeout=0.5, max_response_bytes=limit)
                    if limit == 64:
                        with self.assertRaisesRegex(ctrlsocket.ControlSocketError, "размер"):
                            client.send_command("status-get")
                    else:
                        self.assertEqual(client.send_command("status-get"), {"result": 0})
                finally:
                    done.set()
                    thread.join(1)
