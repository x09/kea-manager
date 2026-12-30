"""Проверки реальных Tk-виджетов; без дисплея пропускаются.

Запуск на Linux: xvfb-run -a python3 -m unittest discover -s tests
"""

import os
import copy
import tempfile
import time
import threading
import csv
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

from kea_manager.model import DhcpConfig, KeaProject
from kea_manager.util import settings


class TestEditorUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import tkinter as tk
        except ImportError:
            raise unittest.SkipTest("tkinter недоступен")
        try:
            root = tk.Tk()
        except tk.TclError:
            raise unittest.SkipTest("Нет дисплея; используйте xvfb-run")
        root.destroy()

    def setUp(self):
        from kea_manager import i18n
        from kea_manager.ui.mainwindow import MainWindow
        i18n.install("ru")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, XDG_CONFIG_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        settings.save_server(settings.ServerEntry(name="test", kind="file", directory=tmp.name))
        project = KeaProject(DhcpConfig.new(4), DhcpConfig.new(6))
        for family in (4, 6):
            cfg = project.service(family)
            cidr = "192.0.2.0/24" if family == 4 else "2001:db8::/64"
            cfg.add_subnet(cidr, 1)
            network = cfg.add_shared_network("lan")
            cfg.add_subnet(cidr, 2, shared_network=network)
        self.app = MainWindow(project)
        self.addCleanup(self.app.destroy)
        self.app.active_server_name = "test"
        self.app.refresh_tree()
        self.app.update()
        self.error_patch = patch("tkinter.messagebox.showerror")
        self.showerror = self.error_patch.start()
        self.addCleanup(self.error_patch.stop)
        info_patch = patch("tkinter.messagebox.showinfo")
        info_patch.start()
        self.addCleanup(info_patch.stop)
        warning_patch = patch("tkinter.messagebox.showwarning")
        self.showwarning = warning_patch.start()
        self.addCleanup(warning_patch.stop)

    def test_hook_parameter_dialog_requires_fields_but_accepts_ddns_empty_map(self):
        from kea_manager.ui.panels import HookParamsDialog
        dialog = HookParamsDialog(self.app, "libdhcp_run_script.so", {})
        dialog._ok()
        self.assertIsNone(dialog.result)
        self.assertTrue(self.showerror.called)
        dialog.destroy()
        dialog = HookParamsDialog(self.app, "libdhcp_ddns_tuning.so", {})
        dialog._ok()
        self.assertEqual(dialog.result, {})

    def test_hook_list_shows_requirements_and_errors(self):
        from kea_manager.ui.panels import HooksPanel
        from kea_manager.model import hooks
        cfg = self.app.project.dhcp4
        hooks.enable(cfg.dhcp, "libdhcp_ddns_tuning.so")
        panel = HooksPanel(self.app.right)
        self.app._show_panel(panel)
        panel.load(cfg)
        self.assertIn("Ошибка", panel.tree.set("libdhcp_ddns_tuning.so", "params"))
        hooks.set_parameters(cfg.dhcp, "libdhcp_ddns_tuning.so", {})
        panel._refresh()
        self.assertNotIn("Ошибка", panel.tree.set("libdhcp_ddns_tuning.so", "params"))
        self.assertIn("Не требуются", panel.tree.set("libdhcp_lease_cmds.so", "params"))
        self.assertIn("options", panel.tree.set("libdhcp_flex_option.so", "params"))

    def test_api_apply_runs_in_worker_and_guards_repeat(self):
        import threading
        from kea_manager.model.backend import ApiBackend
        backend = Mock(spec=ApiBackend)
        backend.describe.return_value = "test"
        self.app.project.backend = backend
        entered, release = threading.Event(), threading.Event()
        threads = []
        def save(project, write, progress):
            threads.append(threading.get_ident())
            progress("Dhcp4: config-test")
            entered.set()
            release.wait(2)
            return ["OK"]
        backend.save.side_effect = save
        timer = []
        try:
            with patch.object(self.app, "_review_changes", return_value=True):
                self.app._apply_api()
                self.assertTrue(entered.wait(1))
                self.app._apply_api()
                self.assertFalse(self.app._confirm_discard())
            self.app.after(0, lambda: timer.append(True))
            self.app.update()
            self.assertTrue(timer)
            self.assertNotEqual(threads[0], threading.get_ident())
            self.app.project.dhcp4.dhcp["valid-lifetime"] = 999
        finally:
            release.set()
        deadline = time.monotonic() + 3
        while self.app._applying_api and time.monotonic() < deadline:
            self.app.update(); time.sleep(.01)
        self.assertFalse(self.app._applying_api)
        self.assertTrue(self.app.dirty)
        backend.save.assert_called_once()

    def test_api_apply_error_releases_modal_and_keeps_dirty(self):
        self.app.project.backend = Mock()
        self.app.project.backend.describe.return_value = "test"
        self.app.project.backend.save.side_effect = OSError("offline")
        self.app.dirty = True
        with patch.object(self.app, "_review_changes", return_value=True):
            self.app._apply_api()
        deadline = time.monotonic() + 3
        while self.app._applying_api and time.monotonic() < deadline:
            self.app.update(); time.sleep(.01)
        self.assertFalse(self.app._applying_api)
        self.assertIsNone(self.app.grab_current())
        self.assertTrue(self.app.dirty)
        self.assertTrue(self.showerror.called)

    def wait_api_apply(self):
        deadline = time.monotonic() + 3
        while self.app._applying_api and time.monotonic() < deadline:
            self.app.update()
            time.sleep(.01)
        self.assertFalse(self.app._applying_api)

    def common_tls_dialog(self, config):
        from kea_manager.ui.panels import HaTlsDialog
        dialog = HaTlsDialog(self.app, config)
        self.addCleanup(lambda: dialog.destroy() if dialog.winfo_exists() else None)
        return dialog

    def test_common_tls_load_cancel_and_validate_inherited_https(self):
        from copy import deepcopy
        from kea_manager.model import ha
        values = {key: "/etc/kea/" + key for key in ha.TLS_KEYS}
        config = dict(values, peers=[{"name": "peer", "url": "https://192.0.2.2/"}])
        original = deepcopy(config)
        dialog = self.common_tls_dialog(config)
        self.assertEqual({k: v.get() for k, v in dialog.tls_vars.items()}, values)
        dialog.tls_vars["key-file"].set("")
        dialog._ok()
        self.assertIsNone(dialog.result)
        self.assertTrue(self.showerror.called)
        dialog.destroy()
        self.assertEqual(config, original)

    def test_common_tls_removal_keeps_peer_overrides(self):
        from kea_manager.model import ha
        values = {key: "/etc/kea/" + key for key in ha.TLS_KEYS}
        peer = dict(values, name="peer", url="https://192.0.2.2/")
        config = dict(values, peers=[peer], **{"require-client-certs": True})
        dialog = self.common_tls_dialog(config)
        for var in dialog.tls_vars.values():
            var.set("")
        dialog._ok()
        self.assertEqual(dialog.result, {})
        ha.set_peer_tls(config, dialog.result)
        self.assertEqual(config["peers"], [peer])
        self.assertTrue(config["require-client-certs"])
        self.assertFalse(any(key in config for key in ha.TLS_KEYS))

    def test_common_tls_partial_defaults_with_peer_override(self):
        config = {"peers": [{"name": "peer", "url": "https://192.0.2.2/",
                              "key-file": "/etc/kea/key.pem"}]}
        dialog = self.common_tls_dialog(config)
        dialog.tls_vars["trust-anchor"].set("/etc/kea/ca.pem")
        dialog.tls_vars["cert-file"].set("/etc/kea/cert.pem")
        dialog._ok()
        self.assertEqual(set(dialog.result), {"trust-anchor", "cert-file"})

    def test_common_tls_panel_applies_and_partner_inherits_both_families(self):
        from kea_manager.model import ha
        from kea_manager.ui.panels import HaTlsDialog
        for family in (4, 6):
            panel, _, _ = self._ha_panel(family, backend=False)
            values = {key: "/remote/" + key for key in ha.TLS_KEYS}
            def accept(dialog):
                for key, var in dialog.tls_vars.items():
                    var.set(values[key])
                dialog._ok()
            with patch.object(panel, "wait_window", side_effect=accept):
                panel._edit_tls()
            self.assertEqual({k: panel.ha0[k] for k in ha.TLS_KEYS}, values)
            dialog = self.peer_dialog(ha_config=panel.ha0)
            dialog._ok()
            self.assertEqual(dialog.result["tls"], {})
            with patch.object(panel, "wait_window", side_effect=lambda dlg: dlg.destroy()):
                panel._edit_tls()
            self.assertEqual({k: panel.ha0[k] for k in ha.TLS_KEYS}, values)

    def peer_dialog(self, initial=None, ha_config=None):
        from kea_manager.ui.panels import PeerDialog
        dialog = PeerDialog(self.app, "hot-standby", initial or {
            "name": "peer", "url": "https://192.0.2.2:8000/", "role": "standby"
        }, ha_config=ha_config)
        self.addCleanup(lambda: dialog.destroy() if dialog.winfo_exists() else None)
        return dialog

    def test_peer_https_requires_complete_tls(self):
        from kea_manager.model import ha
        dialog = self.peer_dialog()
        dialog._ok()
        self.assertIsNone(dialog.result)
        self.assertTrue(self.showerror.called)
        for key in ha.TLS_KEYS:
            dialog.tls_inherit[key].set(False)
            dialog.tls_vars[key].set("/etc/kea/" + key + ".pem")
        dialog._ok()
        self.assertEqual(set(dialog.result["tls"]), set(ha.TLS_KEYS))

    def test_peer_tls_inheritance_and_explicit_empty(self):
        from kea_manager.model import ha
        defaults = {key: "/etc/kea/" + key for key in ha.TLS_KEYS}
        dialog = self.peer_dialog(ha_config=defaults)
        dialog.tls_inherit["key-file"].set(False)
        dialog._ok()
        self.assertIsNone(dialog.result)  # Explicit empty overrides global key.
        dialog.tls_inherit["key-file"].set(True)
        dialog._ok()
        self.assertEqual(dialog.result["tls"], {})

    def test_peer_tls_edit_roundtrip_and_scheme_switch(self):
        from kea_manager.model import ha
        tls = {key: "/remote/" + key for key in ha.TLS_KEYS}
        dialog = self.peer_dialog({"name": "peer", "role": "standby",
                                   "url": "https://192.0.2.2/", "tls": tls})
        dialog.url_var.set("http://192.0.2.2/")
        dialog.url_var.set("https://192.0.2.2/")
        dialog._ok()
        self.assertEqual(dialog.result["tls"], tls)
        config = {"peers": []}
        peer = ha.add_peer(config, "peer", dialog.result["url"], "standby", tls=tls)
        peer["basic-auth-user"] = "existing"
        ha.update_peer(config, 0, "peer", "https://192.0.2.2/", "standby", tls={})
        self.assertEqual(peer["basic-auth-user"], "existing")
        self.assertFalse(any(key in peer for key in ha.TLS_KEYS))

    def test_peer_http_disables_inherited_tls_with_empty_overrides(self):
        from kea_manager.model import ha
        dialog = self.peer_dialog(ha_config={key: "/remote/" + key for key in ha.TLS_KEYS})
        dialog.url_var.set("http://192.0.2.2/")
        for key in ha.TLS_KEYS:
            dialog.tls_inherit[key].set(False)
        dialog._ok()
        self.assertEqual(dialog.result["tls"], dict.fromkeys(ha.TLS_KEYS, ""))

    def select(self, kind, family=6):
        node = next(node for node, info in self.app.node_info.items()
                    if info["type"] == kind and info.get("family") == family
                    and (kind in ("service", "shared_network", "shared_options")
                         or info.get("shared_network") is not None))
        self.app.tree.selection_set(node)
        self.app._on_select()
        self.app.update()
        return node

    def test_nested_subnets_are_grouped_for_both_families(self):
        for family in (4, 6):
            groups = [n for n, i in self.app.node_info.items()
                      if i["type"] == "shared_network" and i["family"] == family]
            self.assertEqual(len(groups), 1)
            subnets = [n for n, i in self.app.node_info.items()
                       if i["type"] == "subnet" and i["family"] == family]
            self.assertEqual(len(subnets), 2)
            nested = next(n for n in subnets if self.app.node_info[n]["subnet"]["id"] == 2)
            self.assertEqual(self.app.tree.parent(nested), groups[0])

    def test_delete_nested_subnet_from_child_does_not_delete_root_subnet(self):
        self.select("reservations")
        with patch("tkinter.messagebox.askyesno", return_value=True):
            self.app.delete_selected()
        cfg = self.app.project.dhcp6
        self.assertEqual([s["id"] for s in cfg.subnets_in()], [1])
        self.assertEqual(cfg.subnets_in(cfg.shared_networks()[0]), [])

    def test_add_subnet_in_selected_network(self):
        self.select("shared_network")
        with patch("kea_manager.ui.mainwindow._SubnetDialog",
                   return_value=SimpleNamespace(result={"subnet": "2001:db8:1::/64"})), \
                patch.object(self.app, "wait_window"):
            self.app.add_subnet()
        cfg = self.app.project.dhcp6
        self.assertEqual([s["id"] for s in cfg.subnets_in()], [1])
        self.assertEqual([s["id"] for s in cfg.subnets_in(cfg.shared_networks()[0])], [2, 3])

    def test_edit_rejects_id_used_outside_shared_network(self):
        self.select("subnet")
        panel = self.app._current_panel
        panel.id_var.set("1")
        panel.apply()
        self.showerror.assert_called_once()
        self.assertEqual(panel.subnet["id"], 2)
        panel.id_var.set("3")
        panel.apply()
        self.assertEqual(self.app.project.dhcp6.shared_networks()[0]["subnet6"][0]["id"], 3)

    def test_network_create_rename_delete(self):
        self.select("service", 4)
        with patch("tkinter.simpledialog.askstring", return_value="new"):
            self.app.add_shared_network()
        cfg = self.app.project.dhcp4
        self.assertEqual([n["name"] for n in cfg.shared_networks()], ["lan", "new"])
        self.select("shared_network", 4)
        with patch("tkinter.simpledialog.askstring", return_value="renamed"):
            self.app.rename_shared_network()
        self.assertEqual(cfg.shared_networks()[0]["name"], "renamed")
        self.select("shared_network", 4)
        with patch("tkinter.messagebox.askyesno", return_value=True):
            self.app.delete_shared_network()
        self.assertEqual([n["name"] for n in cfg.shared_networks()], ["new"])
        self.assertEqual([s["id"] for s in cfg.subnets()], [1])

    def test_ipv6_reservation_dialog_and_table_round_trip(self):
        from kea_manager.ui.panels import ReservationDialog
        cfg = self.app.project.dhcp6
        sub = cfg.subnets_in(cfg.shared_networks()[0])[0]
        original = {"duid": "00:03:00:01:00:11:22:33:44:55",
                    "ip-addresses": ["2001:db8::10", "2001:db8::11"],
                    "prefixes": ["2001:db8:100::/56"], "hostname": "router",
                    "user-context": {"keep": True}}
        sub["reservations"] = [original.copy()]
        self.select("reservations")
        panel = self.app._current_panel
        values = panel.tree.item("0", "values")
        self.assertEqual(values[0], "duid: " + original["duid"])
        self.assertIn("2001:db8::11", values[1])
        self.assertIn("2001:db8:100::/56", values[1])
        dlg = ReservationDialog(self.app, sub["subnet"], 6, initial=original)
        self.assertEqual(dlg.hw_var.get(), "")
        self.assertEqual(dlg.duid_var.get(), original["duid"])
        dlg.ip_var.set("2001:db8:1::10")
        dlg._ok()
        self.assertIsNone(dlg.result)
        self.showerror.assert_called_once()
        dlg.ip_var.set("2001:db8::12, 2001:db8::13")
        dlg._ok()
        cfg.update_reservation(sub, 0, **dlg.result)
        updated = sub["reservations"][0]
        self.assertEqual(updated["ip-addresses"], ["2001:db8::12", "2001:db8::13"])
        self.assertEqual(updated["prefixes"], original["prefixes"])
        self.assertEqual(updated["user-context"], original["user-context"])
        self.assertNotIn("ip-address", updated)

    def test_ipv4_reservation_dialog_keeps_single_address(self):
        from kea_manager.ui.panels import ReservationDialog
        cfg = self.app.project.dhcp4
        sub = cfg.subnets_in()[0]
        entry = cfg.add_reservation(sub, "00:11:22:33:44:55", "192.0.2.10", "host")
        dlg = ReservationDialog(self.app, sub["subnet"], 4, initial=entry)
        self.assertEqual(dlg.ip_var.get(), "192.0.2.10")
        dlg.ip_var.set("192.0.2.11")
        dlg._ok()
        cfg.update_reservation(sub, 0, **dlg.result)
        self.assertEqual(entry["ip-address"], "192.0.2.11")
        self.assertNotIn("ip-addresses", entry)

    def test_connection_dialog_and_server_use_same_tls_fields(self):
        from kea_manager.ui.connect import ConnectDialog
        initial = {"tls": True, "client_cert": "/test/client.pem",
                   "client_key": "/test/client.key", "ca_cert": "/test/ca.pem"}
        dlg = ConnectDialog(self.app, initial=initial)
        self.addCleanup(dlg.destroy)
        ep = dlg._make_endpoint("127.0.0.1", "8123")
        server = settings.ServerEntry(name="tls", kind="api", v6_enabled=True,
                                      host4="127.0.0.1", host6="127.0.0.1",
                                      port4="8123", port6="8124", **initial)
        backend = self.app._build_api_backend(server)
        for endpoint in (ep, backend.ep_v4, backend.ep_v6):
            client = endpoint.client()
            self.assertEqual(client.client_cert, initial["client_cert"])
            self.assertEqual(client.client_key, initial["client_key"])
            self.assertEqual(client.ca_cert, initial["ca_cert"])
        self.showerror.assert_not_called()

    def _lease_panel(self, records, family=4):
        from kea_manager.ui.panels import LeasesPanel
        with patch("kea_manager.ui.panels.leasemod.read_leases", return_value=records):
            node = next(node for node, info in self.app.node_info.items()
                        if info["type"] == "leases" and info["family"] == family)
            self.app.tree.selection_set(node)
            self.app.update()  # dispatch the real <<TreeviewSelect>> event once
            panel = self.app._current_panel
            self.assertIsInstance(panel, LeasesPanel)
            self._finish_loading(panel)
        return panel

    def _finish_loading(self, panel):
        deadline = time.monotonic() + 3
        while panel._loading and time.monotonic() < deadline:
            self.app.update()
            time.sleep(0.005)
        self.assertFalse(panel._loading, "lease worker did not complete")

    def _sample_leases(self):
        from kea_manager.model.leases import LeaseRecord
        return [LeaseRecord("192.0.2.20", hwaddr="aa:bb:cc:dd:ee:20", hostname="Printer",
                            subnet_id="2", expire=int(time.time()) + 3600),
                LeaseRecord("192.0.2.3", hwaddr="aa:bb:cc:dd:ee:03", hostname="Router",
                            subnet_id="1", expire=int(time.time()) + 3600)]

    def test_lease_filter_sort_and_export_keep_source_identity(self):
        records = self._sample_leases()
        panel = self._lease_panel(records)
        self.assertEqual(panel.tree.get_children(), ("1", "0"))  # numeric IP order
        panel.search_var.set("PRINTER")
        self.assertEqual(panel.tree.get_children(), ("0",))
        panel.tree.selection_set("0")
        self.assertIs(panel._selected_record(), records[0])
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "filtered.csv")
            with patch("tkinter.filedialog.asksaveasfilename", return_value=path):
                panel._export()
            with open(path, encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([row["address"] for row in rows], ["192.0.2.20"])
        self.assertFalse(self.app.dirty)
        panel.search_var.set("")
        panel._sort("addr")
        self.assertEqual(panel.tree.get_children(), ("0", "1"))

    def test_lease_reservation_marks_project_dirty_and_stays_in_shared_network(self):
        panel = self._lease_panel(self._sample_leases())
        panel.tree.selection_set("0")
        result = {"hw_address": "aa:bb:cc:dd:ee:20", "ip_address": "192.0.2.20", "hostname": "Printer"}
        with patch("kea_manager.ui.panels.ReservationDialog", return_value=SimpleNamespace(result=result)) as dialog, \
                patch.object(panel, "wait_window"):
            panel._reserve()
        self.assertEqual(dialog.call_args.kwargs["initial"]["ip-address"], "192.0.2.20")
        cfg = self.app.project.dhcp4
        self.assertEqual(cfg.shared_networks()[0]["subnet4"][0]["reservations"][0]["ip-address"], "192.0.2.20")
        self.assertFalse(cfg.subnets_in()[0].get("reservations"))
        self.assertTrue(self.app.dirty)
        self.assertIn("Сохраните", panel.status_var.get())

    def test_reservation_cancel_does_not_modify_project(self):
        from kea_manager.model.changes import snapshot
        panel = self._lease_panel(self._sample_leases())
        panel.tree.selection_set("0")
        before = snapshot(self.app.project)
        with patch("kea_manager.ui.panels.ReservationDialog", return_value=SimpleNamespace(result=None)), \
                patch.object(panel, "wait_window"):
            panel._reserve()
        self.assertEqual(snapshot(self.app.project), before)
        self.assertFalse(self.app.dirty)

    def test_background_load_error_does_not_leave_stale_leases(self):
        panel = self._lease_panel(self._sample_leases())
        with patch("kea_manager.ui.panels.leasemod.read_leases", side_effect=OSError("unavailable")):
            panel.reload()
            self._finish_loading(panel)
        self.assertEqual(panel.tree.get_children(), ())
        self.assertIn("unavailable", panel.status_var.get())
        self.assertEqual(str(panel.refresh_button["state"]), "normal")

    def test_destroy_during_load_cancels_callbacks(self):
        import threading
        panel = self._lease_panel(self._sample_leases())
        gate = threading.Event()
        with patch("kea_manager.ui.panels.leasemod.read_leases", side_effect=lambda *a, **k: (gate.wait(2) and [])):
            panel.reload()
            cancelled = panel._cancel_load
            panel.destroy()
            self.app._current_panel = None
            gate.set()
            self.app.update()
        self.assertTrue(cancelled.is_set())
        self.assertIsNone(panel._poll_id)

    def test_preview_is_readonly_and_defaults_to_cancel(self):
        from kea_manager.ui.changes import ChangesDialog
        dialog = ChangesDialog(self.app, '-old\n+new\n', "review target", "save")
        self.assertFalse(dialog.result)
        self.assertEqual(str(dialog.text["state"]), "disabled")
        self.assertIn("+new", dialog.text.get("1.0", "end"))
        dialog.geometry("580x350")
        self.app.update()
        self.assertTrue(dialog.confirm_button.winfo_ismapped())
        bottom = dialog.confirm_button.winfo_rooty() + dialog.confirm_button.winfo_height()
        self.assertLessEqual(bottom, dialog.winfo_rooty() + dialog.winfo_height())
        dialog.cancel_button.invoke()
        self.assertFalse(dialog.result)
        dialog = ChangesDialog(self.app, "", "review target", "save")
        dialog.confirm_button.invoke()
        self.assertTrue(dialog.result)

    def test_cancel_file_review_does_not_write_or_change_backend(self):
        from kea_manager.model.backend import FileBackend
        backend = FileBackend("/original")
        self.app.project.backend = backend
        self.app._mark_dirty()
        with tempfile.TemporaryDirectory() as tmp, patch.object(self.app, "_review_changes", return_value=False):
            self.app._do_save(tmp)
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertIs(self.app.project.backend, backend)
        self.assertTrue(self.app.dirty)

    def test_file_save_failure_keeps_dirty_and_previous_baseline(self):
        from kea_manager.model.changes import snapshot
        baseline = snapshot(self.app.project)
        self.app.project.dhcp4.dhcp["valid-lifetime"] = 600
        self.app._mark_dirty()
        with tempfile.TemporaryDirectory() as tmp, patch.object(self.app, "_review_changes", return_value=True), \
                patch.object(self.app.project, "save_dir", side_effect=OSError("read-only")):
            self.app._do_save(tmp)
        self.assertTrue(self.app.dirty)
        self.assertEqual(self.app._saved_configs, baseline)
        self.showerror.assert_called_once()

    def test_api_review_cancel_failure_and_success_update_baseline_correctly(self):
        from kea_manager.model.backend import ApiBackend, Endpoint
        from kea_manager.util.ctrlsocket import ControlSocketError
        backend = ApiBackend(Endpoint())
        self.app.project.backend = backend
        self.app.project.dhcp4.dhcp["valid-lifetime"] = 600
        self.app._mark_dirty()
        baseline = self.app._saved_configs
        with patch.object(self.app, "_review_changes", return_value=False), patch.object(backend, "save") as save:
            self.app.save()
            self.wait_api_apply()
            save.assert_not_called()
        with patch.object(self.app, "_review_changes", return_value=True), \
                patch.object(backend, "save", side_effect=ControlSocketError("offline")):
            self.app.save()
            self.wait_api_apply()
        self.assertIs(self.app._saved_configs, baseline)
        self.assertTrue(self.app.dirty)
        with patch.object(self.app, "_review_changes", return_value=True) as review, \
                patch.object(backend, "save", return_value=["applied"]) as save:
            self.app.save()
            self.wait_api_apply()
        self.assertIn('+    "valid-lifetime": 600', review.call_args.args[0])
        save.assert_called_once()
        self.assertIsNot(save.call_args.args[0], self.app.project)
        self.assertEqual(save.call_args.args[0].dhcp4.root, self.app.project.dhcp4.root)
        self.assertTrue(save.call_args.kwargs["write"])
        self.assertFalse(self.app.dirty)
        self.assertEqual(self.app._saved_configs[4]["Dhcp4"]["valid-lifetime"], 600)

    def test_export_api_to_directory_preserves_connection_and_unapplied_edits(self):
        from kea_manager.model.backend import ApiBackend, Endpoint
        backend = ApiBackend(Endpoint())
        self.app.project.backend = backend
        self.app.project.dhcp4.dhcp["valid-lifetime"] = 600
        self.app._mark_dirty()
        baseline = self.app._saved_configs
        with tempfile.TemporaryDirectory() as tmp, patch.object(self.app, "_review_changes", return_value=True), \
                patch.object(backend, "save") as save:
            self.app._do_save(tmp)
            self.assertTrue((Path(tmp) / "kea-dhcp4.conf").is_file())
            self.assertTrue((Path(tmp) / "kea-dhcp6.conf").is_file())
            save.assert_not_called()
        self.assertIs(self.app.project.backend, backend)
        self.assertIs(self.app._saved_configs, baseline)
        self.assertTrue(self.app.dirty)
        self.assertIsNone(self.app.project.dhcp4.path)

    def _wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate() and time.monotonic() < deadline:
            self.app.update()
            time.sleep(0.005)
        self.assertTrue(predicate())

    def _monitoring_panel(self):
        from kea_manager.ui.panels import MonitoringPanel
        with patch.object(MonitoringPanel, "_init_chart"):
            panel = MonitoringPanel(self.app.right)
        panel._interval_sec = 0
        self.app._show_panel(panel)
        return panel

    def test_monitoring_keeps_event_loop_responsive_and_avoids_duplicate_requests(self):
        panel = self._monitoring_panel()
        release, entered = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        worker_ids = []
        def query(command):
            worker_ids.append(threading.get_ident())
            entered.set()
            release.wait(2)
            return {"result": 0, "arguments": {"pkt4-received": [[42, "now"]]}}
        client = Mock()
        client.send_command.side_effect = query
        ep = Mock()
        ep.client.return_value = client
        backend = SimpleNamespace(kind="api", ep_v4=ep, ep_v6=None)
        heartbeat = []
        self.app.after(10, lambda: heartbeat.append(True))
        start = time.monotonic()
        panel.load(self.app.project.dhcp4, backend)
        self.assertLess(time.monotonic() - start, 0.5)
        self._wait_for(lambda: entered.is_set() and bool(heartbeat))
        panel._refresh_now()
        self.assertTrue(panel._loading)
        self.assertEqual(client.send_command.call_count, 1)
        self.assertNotEqual(worker_ids[0], threading.get_ident())
        release.set()
        self._wait_for(lambda: not panel._loading)
        self.assertEqual(panel._curr_snapshot.get("pkt4-received"), 42)
        self.assertEqual(str(panel.refresh_button["state"]), "normal")

    def test_monitoring_ignores_result_from_previous_service(self):
        panel = self._monitoring_panel()
        release, finished = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def old_query(command):
            release.wait(2)
            finished.set()
            return {"result": 0, "arguments": {"pkt4-received": [[10, "old"]]}}
        ep4, ep6 = Mock(), Mock()
        ep4.client.return_value.send_command.side_effect = old_query
        ep6.client.return_value.send_command.return_value = {
            "result": 0, "arguments": {"pkt6-received": [[99, "new"]]}}
        backend = SimpleNamespace(kind="api", ep_v4=ep4, ep_v6=ep6)
        panel.load(self.app.project.dhcp4, backend)
        self._wait_for(lambda: ep4.client.return_value.send_command.called)
        panel.load(self.app.project.dhcp6, backend)
        self._wait_for(lambda: not panel._loading)
        release.set()
        self._wait_for(finished.is_set)
        self.app.update()
        self.assertEqual(panel._curr_snapshot.get("pkt6-received"), 99)
        self.assertEqual(panel._curr_snapshot.get("pkt4-received", -1), -1)
        ep6.client.assert_called_once_with(timeout=8)

    def test_monitoring_destroy_cancels_callbacks_while_worker_finishes(self):
        panel = self._monitoring_panel()
        release, finished = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def query(command):
            release.wait(2)
            finished.set()
            return {"result": 0, "arguments": {}}
        ep = Mock()
        ep.client.return_value.send_command.side_effect = query
        panel.load(self.app.project.dhcp4, SimpleNamespace(kind="api", ep_v4=ep))
        self._wait_for(lambda: ep.client.return_value.send_command.called)
        with patch.object(self.app, "report_callback_exception") as callback_error:
            panel.destroy()
            release.set()
            self._wait_for(finished.is_set)
            self.app.update()
            callback_error.assert_not_called()
        self.assertIsNone(panel._result_after)
        self.assertIsNone(panel._poll_id)

    def test_monitoring_recovers_after_error_and_stops_polling_in_file_mode(self):
        from kea_manager.util.ctrlsocket import ControlSocketError
        panel = self._monitoring_panel()
        ep = Mock()
        ep.client.return_value.send_command.side_effect = [
            ControlSocketError("offline"), {"result": 0, "arguments": {}}]
        panel.load(self.app.project.dhcp4, SimpleNamespace(kind="api", ep_v4=ep))
        self._wait_for(lambda: not panel._loading)
        self.assertIn("offline", panel.status_var.get())
        self.assertEqual(str(panel.refresh_button["state"]), "normal")
        panel._interval_sec = 10
        panel._refresh_now()
        self._wait_for(lambda: not panel._loading)
        self.assertIsNotNone(panel._poll_id)
        panel.load(self.app.project.dhcp4, SimpleNamespace(kind="file"))
        self.assertIsNone(panel._poll_id)
        self.assertIsNone(panel._curr_snapshot)
        self.assertIn("только", panel.status_var.get())

    def test_option_dialog_preserves_code_only_and_custom_raw_values(self):
        from kea_manager.ui.panels import OptionDialog
        for initial in ({"code": 200, "data": "abcdef"},
                        {"name": "routers", "space": "vendor-1", "data": "vendor-value"},
                        {"name": "routers", "csv-format": False, "data": "c0000201"}):
            dialog = OptionDialog(self.app, 4, initial=initial)
            dialog._ok()
            self.assertEqual(dialog.result["name"], initial.get("name", ""))
            self.assertEqual(dialog.result["data"], initial["data"])
        self.showerror.assert_not_called()

    def _ha_panel(self, family=4, backend=True):
        from kea_manager.ui.panels import HaPanel
        from kea_manager.model import ha
        from test_ha_status import config, client_for
        cfg = self.app.project.service(family)
        ha.enable_ha(cfg.dhcp).update(config())
        client = client_for(family)
        api = SimpleNamespace(ep_v4=Mock(), ep_v6=Mock()) if backend else None
        if api:
            api.ep_v4.client.return_value = client
            api.ep_v6.client.return_value = client
        panel = HaPanel(self.app.right, on_change=self.app._mark_dirty)
        self.app._show_panel(panel)
        panel.load(cfg, api_backend=api)
        self._finish_ha_poll(panel)
        return panel, client, api

    def _finish_ha_poll(self, panel):
        deadline = time.monotonic() + 3
        while panel.monitor.busy and time.monotonic() < deadline:
            self.app.update()
            time.sleep(0.005)
        self.assertFalse(panel.monitor.busy)

    def test_ha_live_columns_and_v6_endpoint(self):
        panel, client, api = self._ha_panel(6)
        self.assertIn('Доступен', panel.tree.set('0', 'online'))
        self.assertIn('последнее', panel.tree.set('1', 'ha_state'))
        self.assertEqual(str(panel.tree.set('1', 'age')), '3')
        self.assertIn('Неизвестно', panel.tree.set('2', 'online'))
        api.ep_v4.client.assert_not_called()
        api.ep_v6.client.assert_called_once_with(timeout=5)
        self.assertFalse(self.app.dirty)
        self.assertIsNotNone(panel.monitor.after_id)

    def test_ha_failure_clears_green_and_recovers(self):
        from test_ha_status import client_for
        panel, client, api = self._ha_panel()
        client.send_command.side_effect = OSError('connection lost')
        panel.monitor.refresh()
        self._finish_ha_poll(panel)
        self.assertIn('Неизвестно', panel.tree.set('0', 'online'))
        self.assertIn('connection lost', panel.status_var.get())
        client.send_command.side_effect = client_for().send_command.side_effect
        panel.monitor.refresh()
        self._finish_ha_poll(panel)
        self.assertIn('Доступен', panel.tree.set('0', 'online'))

    def test_ha_edit_invalidates_status_and_preserves_selection_on_poll(self):
        panel, client, api = self._ha_panel()
        panel.tree.selection_set('1')
        panel.monitor.refresh()
        self._finish_ha_poll(panel)
        self.assertEqual(panel.tree.selection(), ('1',))
        panel.ha0['peers'][1]['url'] = 'https://changed/'
        panel._refresh_peers()
        self._finish_ha_poll(panel)
        self.assertIn('Неизвестно', panel.tree.set('1', 'online'))
        self.assertIn('отличаются', panel.status_var.get())

    def test_ha_file_mode_without_socket_and_cleanup(self):
        panel, client, api = self._ha_panel(backend=False)
        self.assertIn('UNIX', panel.status_var.get())
        client.send_command.assert_not_called()
        panel.destroy()
        self.app._current_panel = None
        self.assertTrue(panel.monitor.stopped)
        self.assertIsNone(panel.monitor.after_id)

    def test_ha_close_during_request_stops_followup_and_callbacks(self):
        import threading
        panel, client, api = self._ha_panel()
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        original = client.send_command.side_effect
        def delayed(command):
            entered.set()
            release.wait(2)
            value = original(command)
            finished.set()
            return value
        client.send_command.reset_mock()
        client.send_command.side_effect = delayed
        panel.monitor.refresh()
        self.assertTrue(entered.wait(1))
        panel.destroy()
        self.app._current_panel = None
        release.set()
        self.assertTrue(finished.wait(1))
        self.app.update()
        self.assertTrue(panel.monitor.stopped)
        self.assertIsNone(panel.monitor.after_id)
        self.assertEqual(client.send_command.call_count, 1)

    def test_network_settings_cancel_and_invalid_apply_are_atomic(self):
        from kea_manager.ui.network_settings import NetworkSettingsDialog
        cfg = self.app.project.dhcp4
        before = copy.deepcopy(cfg.root)
        dialog = NetworkSettingsDialog(self.app, cfg, cfg.dhcp)
        dialog.vars['allocator'].set('flq')
        dialog.vars['adaptive-lease-time-threshold'].set('nan')
        dialog.apply()
        self.assertTrue(self.showerror.called)
        self.assertEqual(cfg.root, before)
        dialog.destroy()
        self.assertEqual(cfg.root, before)

    def test_network_settings_apply_shared_inheritance(self):
        from kea_manager.ui.network_settings import NetworkSettingsDialog
        cfg = self.app.project.dhcp4
        network = cfg.shared_networks()[0]
        dialog = NetworkSettingsDialog(self.app, cfg, network)
        dialog.vars['valid-lifetime'].set('3600')
        dialog.vars['min-valid-lifetime'].set('600')
        dialog.vars['allocator'].set('flq')
        dialog.vars['adaptive-lease-time-threshold'].set('.8')
        dialog.vars['relay'].set('192.0.2.1')
        dialog.apply()
        self.assertTrue(dialog.result)
        self.assertEqual(network['allocator'], 'flq')
        self.assertNotIn('allocator', network['subnet4'][0])
        self.assertEqual(network['relay']['ip-addresses'], ['192.0.2.1'])

    def test_global_reservation_tree_dialog_and_options_cancel(self):
        from kea_manager.ui.panels import ReservationDialog, ReservationOptionsDialog, ReservationsPanel
        cfg = self.app.project.dhcp4
        node = next(n for n, info in self.app.node_info.items()
                    if info['type'] == 'global_reservations' and info['family'] == 4)
        self.app.tree.selection_set(node)
        self.app._on_select()
        panel = self.app._current_panel
        self.assertIsInstance(panel, ReservationsPanel)
        self.assertIs(panel.subnet, cfg.dhcp)
        dlg = ReservationDialog(self.app, '', 4)
        dlg.id_vars['client-id'].set('01:ab:cd')
        dlg.ip_var.set('198.51.100.10')
        dlg.extra_vars['next-server'].set('192.0.2.1')
        dlg.extra_vars['boot-file-name'].set('boot.efi')
        dlg._ok()
        self.assertIsNotNone(dlg.result)
        entry = cfg.add_reservation(cfg.dhcp, **dlg.result)
        before = copy.deepcopy(entry)
        options = ReservationOptionsDialog(self.app, cfg, entry)
        options.pending['option-data'] = [{'name': 'routers', 'data': '198.51.100.1'}]
        options.destroy()
        self.assertEqual(entry, before)
        options = ReservationOptionsDialog(self.app, cfg, entry)
        options.pending['option-data'] = [{'name': 'routers', 'data': '198.51.100.1'}]
        options.apply()
        self.assertEqual(entry['option-data'][0]['name'], 'routers')
        self.assertEqual(entry['boot-file-name'], 'boot.efi')

    def test_shared_network_has_settings_and_separate_options(self):
        from kea_manager.ui.network_settings import SharedNetworkPanel
        from kea_manager.ui.panels import OptionsPanel
        self.select('shared_network', 4)
        self.assertIsInstance(self.app._current_panel, SharedNetworkPanel)
        self.select('shared_options', 4)
        self.assertIsInstance(self.app._current_panel, OptionsPanel)

    def test_pd_nodes_exist_only_for_ipv6_including_shared_network(self):
        from kea_manager.ui.prefix_delegation import PdPoolsPanel
        nodes = [(n, i) for n, i in self.app.node_info.items() if i['type'] == 'pd_pools']
        self.assertEqual(len(nodes), 2)
        self.assertTrue(all(i['family'] == 6 for _, i in nodes))
        shared_node = next(n for n, i in nodes if i['shared_network'] is not None)
        self.app.tree.selection_set(shared_node)
        self.app._on_select()
        self.assertIsInstance(self.app._current_panel, PdPoolsPanel)
        self.assertIs(self.app._current_panel.subnet, self.app.project.dhcp6.shared_networks()[0]['subnet6'][0])

    def test_pd_pool_dialog_preview_error_cancel_and_apply(self):
        from kea_manager.ui.prefix_delegation import PdPoolDialog
        from kea_manager.model import prefix_delegation as pd
        cfg = self.app.project.dhcp6
        subnet = cfg.subnets()[0]
        before = copy.deepcopy(cfg.root)
        dlg = PdPoolDialog(self.app, cfg, subnet)
        for key, value in {'prefix': '2001:db8:100::', 'prefix-len': '48', 'delegated-len': '32'}.items():
            dlg.vars[key].set(value)
        dlg._ok()
        self.assertIsNone(dlg.result)
        self.assertEqual(cfg.root, before)
        dlg.vars['delegated-len'].set('56')
        dlg._ok()
        self.assertEqual(cfg.root, before)  # dialog returns a proposal only
        self.assertEqual(dlg.result['delegated-len'], 56)
        pd.edit_pool(cfg, subnet, dlg.result)
        original = copy.deepcopy(cfg.root)
        dlg = PdPoolDialog(self.app, cfg, subnet, 0)
        dlg.vars['prefix'].set('2001:db8:200::')
        dlg.destroy()
        self.assertEqual(cfg.root, original)

    def test_pd_panel_add_delete_marks_dirty_preserves_address_pool(self):
        from kea_manager.ui.prefix_delegation import PdPoolsPanel
        cfg = self.app.project.dhcp6
        subnet = cfg.subnets()[0]
        subnet['pools'] = [{'pool': '2001:db8::10-2001:db8::20'}]
        changed = Mock()
        panel = PdPoolsPanel(self.app.right, cfg, subnet, changed)
        self.app._show_panel(panel)
        values = {'prefix': '2001:db8:100::', 'prefix-len': 48, 'delegated-len': 56}
        with patch('kea_manager.ui.prefix_delegation.PdPoolDialog', return_value=SimpleNamespace(result=values)), patch.object(panel, 'wait_window'):
            panel._add()
        changed.assert_called_once()
        self.assertEqual(panel.tree.item('0', 'values')[2], '256')
        panel.tree.selection_set('0')
        with patch('tkinter.messagebox.askyesno', return_value=True):
            panel._delete()
        self.assertEqual(subnet['pd-pools'], [])
        self.assertEqual(subnet['pools'][0]['pool'], '2001:db8::10-2001:db8::20')
        self.assertEqual(changed.call_count, 2)

    def test_reserved_prefix_pairs_keep_empty_exclusions_on_delete(self):
        from kea_manager.ui.prefix_delegation import ReservedPrefixesDialog, PrefixPairDialog
        dlg = ReservedPrefixesDialog(self.app, ['2001:db8:100::/56', '2001:db8:200::/56'], ['', '2001:db8:200:1::/64'])
        dlg.tree.selection_set('0')
        dlg.delete()
        dlg._ok()
        self.assertEqual(dlg.result, {'prefixes': ['2001:db8:200::/56'], 'excluded-prefixes': ['2001:db8:200:1::/64']})
        pair = PrefixPairDialog(self.app, '2001:db8:100::/56', '2001:db9::/64')
        pair._ok()
        self.assertIsNone(pair.result)
        pair.excluded.set('2001:db8:100:1::/64')
        pair._ok()
        self.assertEqual(pair.result, ('2001:db8:100::/56', '2001:db8:100:1::/64'))

    def test_reservation_prefix_edit_cancel_and_clear_preserve_unknown(self):
        from kea_manager.ui.panels import ReservationDialog
        cfg = self.app.project.dhcp6
        subnet = cfg.subnets()[0]
        entry = cfg.add_reservation(subnet, duid='00:01', prefixes=['2001:db8:100::/56'], excluded_prefixes=['2001:db8:100:1::/64'])
        entry['user-context'] = {'keep': True}
        before = copy.deepcopy(entry)
        dlg = ReservationDialog(self.app, subnet['subnet'], 6, initial=entry)
        dlg.pd_fields = {'prefixes': ['2001:db8:200::/56'], 'excluded-prefixes': None}
        dlg.destroy()
        self.assertEqual(entry, before)
        dlg = ReservationDialog(self.app, subnet['subnet'], 6, initial=entry)
        dlg.pd_fields = {'prefixes': None, 'excluded-prefixes': None}
        dlg._ok()
        self.assertIsNotNone(dlg.result)
        cfg.update_reservation(subnet, 0, **dlg.result)
        self.assertNotIn('prefixes', entry)
        self.assertNotIn('excluded-prefixes', entry)
        self.assertEqual(entry['user-context'], {'keep': True})

    def test_pd_lease_dialog_initial_prefix_is_returned_without_edits(self):
        from kea_manager.ui.panels import ReservationDialog
        dlg = ReservationDialog(self.app, '2001:db8::/64', 6,
                                initial={'duid': '00:01', 'prefixes': ['2001:db8:100::/56']})
        dlg._ok()
        self.assertEqual(dlg.result['prefixes'], ['2001:db8:100::/56'])
        self.assertEqual(dlg.result['ip_addresses'], [])

    def test_option_child_restores_modal_grab_after_add_edit_accept_cancel(self):
        from kea_manager.ui.panels import ReservationOptionsDialog, OptionDialog
        cfg = self.app.project.dhcp4
        original = {'client-id': '01:aa', 'option-data': [{'name': 'routers', 'data': '192.0.2.1'}]}
        for operation in ('_add', '_edit'):
            for accept in (False, True):
                entry = copy.deepcopy(original)
                dialog = ReservationOptionsDialog(self.app, cfg, entry)
                self.assertIs(self.app.grab_current(), dialog)
                dialog.panel.tree.selection_set('0')
                callback_errors = []

                def finish_child():
                    child = next((w for w in dialog.panel.winfo_children()
                                  if isinstance(w, OptionDialog) and hasattr(w, 'data_var')), None)
                    if child is None:
                        self.app.after(20, finish_child)
                        return
                    try:
                        if accept:
                            child.data_var.set('192.0.2.2')
                            child._ok()
                        else:
                            child.destroy()
                    except Exception as exc:
                        callback_errors.append(exc)
                        child.destroy()

                self.app.after(20, finish_child)
                getattr(dialog.panel, operation)()
                self.assertEqual(callback_errors, [])
                self.assertIs(self.app.grab_current(), dialog)
                self.assertTrue(dialog.winfo_exists())
                self.assertEqual(entry, original)
                if accept:
                    self.assertEqual(dialog.pending['option-data'][0]['data'], '192.0.2.2')
                dialog.destroy()
                self.assertEqual(entry, original)

    def test_pd_class_list_display_edit_and_clear(self):
        from kea_manager.ui.prefix_delegation import PdPoolsPanel, PdPoolDialog
        from kea_manager.model import prefix_delegation as pd
        cfg = self.app.project.dhcp6
        subnet = cfg.subnets()[0]
        subnet['pd-pools'] = [{'prefix': '2001:db8:100::', 'prefix-len': 48, 'delegated-len': 56,
                              'client-classes': ['router', 'second class'], 'user-context': {'keep': 1}}]
        panel = PdPoolsPanel(self.app.right, cfg, subnet, Mock())
        self.app._show_panel(panel)
        self.assertEqual(panel.tree.item('0', 'values')[-1], 'router, second class')
        dialog = PdPoolDialog(panel, cfg, subnet, 0)
        self.assertEqual(dialog.vars['client-classes'].get(), 'router, second class')
        dialog.vars['client-classes'].set('premium, second class')
        dialog._ok()
        pd.edit_pool(cfg, subnet, dialog.result, 0)
        self.assertEqual(subnet['pd-pools'][0]['client-classes'], ['premium', 'second class'])
        self.assertNotIn('client-class', subnet['pd-pools'][0])
        dialog = PdPoolDialog(panel, cfg, subnet, 0)
        dialog.vars['client-classes'].set('')
        dialog._ok()
        pd.edit_pool(cfg, subnet, dialog.result, 0)
        self.assertNotIn('client-classes', subnet['pd-pools'][0])
        self.assertEqual(subnet['pd-pools'][0]['user-context'], {'keep': 1})

    def test_malformed_pd_rows_show_errors_and_can_be_repaired_or_deleted(self):
        from kea_manager.ui.prefix_delegation import PdPoolsPanel, PdPoolDialog
        from kea_manager.model import prefix_delegation as pd
        cfg = self.app.project.dhcp6
        subnet = cfg.subnets()[0]
        subnet['pd-pools'] = ['bad']
        changed = Mock()
        panel = PdPoolsPanel(self.app.right, cfg, subnet, changed)
        self.app._show_panel(panel)
        self.assertTrue(panel.error_label.cget('text'))
        self.assertEqual(panel.tree.get_children(), ('0',))
        self.assertEqual(subnet['pd-pools'], ['bad'])
        dialog = PdPoolDialog(panel, cfg, subnet, 0)
        dialog.destroy()
        self.assertEqual(subnet['pd-pools'], ['bad'])
        dialog = PdPoolDialog(panel, cfg, subnet, 0)
        for key, value in {'prefix': '2001:db8:100::', 'prefix-len': '48', 'delegated-len': '56'}.items():
            dialog.vars[key].set(value)
        dialog._ok()
        pd.edit_pool(cfg, subnet, dialog.result, 0)
        panel.refresh()
        self.assertEqual(panel.error_label.cget('text'), '')
        cfg.validate()
        subnet['pd-pools'] = [None]
        panel.refresh()
        panel.tree.selection_set('0')
        with patch('tkinter.messagebox.askyesno', return_value=True):
            panel._delete()
        self.assertEqual(subnet['pd-pools'], [])
        changed.assert_called_once()

    def test_malformed_pd_list_reset_requires_explicit_confirmation(self):
        from kea_manager.ui.prefix_delegation import PdPoolsPanel
        cfg = self.app.project.dhcp6
        subnet = cfg.subnets()[0]
        subnet['pd-pools'] = {'bad': 'value'}
        changed = Mock()
        panel = PdPoolsPanel(self.app.right, cfg, subnet, changed)
        self.app._show_panel(panel)
        self.assertTrue(panel.error_label.cget('text'))
        with patch('tkinter.messagebox.askyesno', return_value=False):
            panel._reset_invalid()
        self.assertEqual(subnet['pd-pools'], {'bad': 'value'})
        changed.assert_not_called()
        with patch('tkinter.messagebox.askyesno', return_value=True):
            panel._reset_invalid()
        self.assertNotIn('pd-pools', subnet)
        self.assertEqual(panel.error_label.cget('text'), '')
        changed.assert_called_once()

    def test_timer_warning_is_visible_and_does_not_block_dialog_or_save(self):
        from kea_manager.ui.network_settings import NetworkSettingsDialog
        cfg = self.app.project.dhcp4
        dialog = NetworkSettingsDialog(self.app, cfg, cfg.dhcp)
        dialog.vars['valid-lifetime'].set('4000')
        dialog.vars['renew-timer'].set('3000')
        dialog.vars['rebind-timer'].set('2000')
        dialog.apply()
        self.assertTrue(dialog.result)
        self.showwarning.assert_called_once()
        self.assertEqual(cfg.dhcp['renew-timer'], 3000)
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(self.app, '_review_changes', return_value=True) as review:
                self.app._do_save(directory)
            self.assertIn('T1=3000', review.call_args.args[1])
            self.assertTrue(Path(directory, 'kea-dhcp4.conf').exists())

    def test_reservation_panel_uses_service_uniqueness_setting(self):
        from kea_manager.ui.panels import ReservationsPanel
        cfg = self.app.project.dhcp6
        subnet = cfg.subnets()[0]
        cfg.dhcp['ip-reservations-unique'] = False
        cfg.add_reservation(subnet, duid='01:aa', prefixes=['2001:db8:100::/56'])
        panel = ReservationsPanel(self.app.right)
        self.app._show_panel(panel)
        panel.load(cfg, subnet)
        result = {'duid': '01:bb', 'family': 6, 'prefixes': ['2001:db8:100::/56']}
        with patch('kea_manager.ui.panels.ReservationDialog', return_value=SimpleNamespace(result=result)), patch.object(panel, 'wait_window'):
            panel._add()
        self.assertEqual(len(subnet['reservations']), 2)
        cfg.validate()
