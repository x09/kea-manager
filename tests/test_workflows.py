"""Lease workflows and review/save boundaries, without a live Kea server."""

import csv
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock

from kea_manager import i18n
from kea_manager.model import DhcpConfig, KeaProject
from kea_manager.model import changes, lease_actions
from kea_manager.model.leases import LeaseRecord, read_leases_api
from kea_manager.util.ctrlsocket import CommandError, RESULT_EMPTY


class TestLeaseWorkflows(unittest.TestCase):
    def setUp(self):
        i18n.install("ru")
        self.cfg = DhcpConfig.new(4)
        self.cfg.add_subnet("192.0.2.0/24", 1)
        network = self.cfg.add_shared_network("office")
        self.subnet = self.cfg.add_subnet("192.0.2.0/24", 2, shared_network=network)
        self.lease = LeaseRecord("192.0.2.10", hwaddr="AA:BB:CC:DD:EE:FF",
                                 client_id="01:AA:BB:CC:DD:EE:FF", subnet_id="2",
                                 expire=int(time.time()) + 3600, hostname="Printer")

    def test_search_all_identifiers_and_cidr(self):
        other = LeaseRecord("198.51.100.5", duid="00:03:00:01:11:22")
        records = [other, self.lease]
        for query in ("printer", "AA-BB-CC-DD-EE-FF", "01aabbccddeeff", "192.0.2.0/24", "192.0.2.10"):
            with self.subTest(query=query):
                self.assertEqual(lease_actions.filter_leases(records, query), [1])
        self.assertEqual(lease_actions.filter_leases(records, "000300011122"), [0])
        self.assertEqual(lease_actions.filter_leases(records, "no-match"), [])

    def test_state_and_subnet_filters_combine(self):
        records = [self.lease, LeaseRecord("192.0.2.2", subnet_id="2", expire=1),
                   LeaseRecord("192.0.2.3", subnet_id="2", state=1, expire=9999),
                   LeaseRecord("192.0.2.4", subnet_id="1", state=3)]
        self.assertEqual(lease_actions.filter_leases(records, subnet_id="2", state="active", now=100), [0])
        self.assertEqual(lease_actions.filter_leases(records, state="expired", now=100), [1])
        self.assertEqual(lease_actions.filter_leases(records, state="1"), [2])
        self.assertEqual(lease_actions.filter_leases(records, subnet_id="2", state="3"), [])

    def test_csv_round_trip_and_formula_escaping(self):
        self.lease.hostname = 'Принтер, "офис"\nэтаж 2'
        formula = LeaseRecord("192.0.2.2", hostname=" =HYPERLINK(\"bad\")")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "leases.csv"
            lease_actions.export_leases(path, [self.lease, formula])
            self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))
            rows = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))))
        self.assertEqual(rows[0]["hostname"], self.lease.hostname)
        self.assertEqual(rows[0]["client_id"], self.lease.client_id)
        self.assertTrue(rows[1]["hostname"].startswith("' ="))

    def test_v4_reservation_uses_id_in_shared_network_not_first_cidr(self):
        subnet, initial = lease_actions.reservation_from_lease(self.cfg, self.lease)
        self.assertIs(subnet, self.subnet)
        self.assertEqual(initial["ip-address"], self.lease.address)
        result = lease_actions.add_lease_reservation(self.cfg, subnet, dict(
            hw_address=initial["hw-address"], ip_address=initial["ip-address"], hostname=initial["hostname"]))
        self.assertIs(result, self.subnet["reservations"][0])
        self.assertFalse(self.cfg.subnets_in()[0].get("reservations"))

    def test_unknown_or_duplicate_subnet_id_never_guesses_by_address(self):
        self.lease.subnet_id = "9"
        with self.assertRaises(ValueError):
            lease_actions.reservation_from_lease(self.cfg, self.lease)
        self.lease.subnet_id = "2"
        self.cfg.subnets_in()[0]["id"] = 2  # externally loaded invalid configuration
        with self.assertRaises(ValueError):
            lease_actions.reservation_from_lease(self.cfg, self.lease)

    def test_inactive_and_missing_identifier_are_rejected_without_mutation(self):
        before = changes.snapshot(KeaProject(self.cfg))
        self.lease.client_id = ""
        for state, expiry, mac in ((1, self.lease.expire, self.lease.hwaddr),
                                   (0, 1, self.lease.hwaddr), (0, self.lease.expire, "")):
            self.lease.state, self.lease.expire, self.lease.hwaddr = state, expiry, mac
            with self.assertRaises(ValueError):
                lease_actions.reservation_from_lease(self.cfg, self.lease)
        self.assertEqual(changes.snapshot(KeaProject(self.cfg)), before)

    def test_duplicate_mac_and_global_address_conflicts(self):
        self.subnet["reservations"] = [{"hw-address": "aa-bb-cc-dd-ee-ff", "ip-address": "192.0.2.99"}]
        with self.assertRaises(ValueError):
            lease_actions.reservation_from_lease(self.cfg, self.lease)
        self.subnet["reservations"] = []
        self.cfg.dhcp["reservations"] = [{"hw-address": "00:11:22:33:44:55", "ip-address": self.lease.address}]
        with self.assertRaises(ValueError):
            lease_actions.reservation_from_lease(self.cfg, self.lease)

    def test_conflicts_checked_again_after_dialog_edits(self):
        subnet, initial = lease_actions.reservation_from_lease(self.cfg, self.lease)
        self.subnet["reservations"] = [{"hw-address": "00:11:22:33:44:55", "ip-address": "192.0.2.99"}]
        with self.assertRaises(ValueError):
            lease_actions.add_lease_reservation(self.cfg, subnet, dict(
                hw_address=initial["hw-address"], ip_address="192.0.2.99"))
        self.assertEqual(len(self.subnet["reservations"]), 1)

    def test_existing_client_id_reservation_prevents_duplicate_under_mac(self):
        self.subnet["reservations"] = [{"client-id": self.lease.client_id,
                                         "ip-address": "192.0.2.99"}]
        with self.assertRaises(ValueError):
            lease_actions.reservation_from_lease(self.cfg, self.lease)
        self.assertEqual(len(self.subnet["reservations"]), 1)

    def test_v6_prefers_duid_and_normalizes_address_for_conflicts(self):
        cfg = DhcpConfig.new(6)
        subnet = cfg.add_subnet("2001:db8::/64", 2)
        lease = LeaseRecord("2001:db8::10", duid="00:03:00:01:11:22:33:44:55:66",
                            hwaddr=self.lease.hwaddr, subnet_id="2", expire=self.lease.expire, lease_type="IA_NA")
        target, fields = lease_actions.reservation_from_lease(cfg, lease)
        self.assertIs(target, subnet)
        self.assertEqual(fields["duid"], lease.duid)
        self.assertEqual(fields["ip-addresses"], [lease.address])
        self.assertNotIn("hw-address", fields)
        self.assertNotIn("ip-address", fields)
        subnet["reservations"] = [{"duid": "00:01:00:02", "ip-addresses": ["2001:0db8:0:0:0:0:0:0010"]}]
        with self.assertRaises(ValueError):
            lease_actions.reservation_from_lease(cfg, lease)

    def test_v6_prefix_and_temporary_leases_are_not_address_reservations(self):
        cfg = DhcpConfig.new(6)
        cfg.add_subnet("2001:db8::/64", 2)
        for lease_type in ("2", "IA_PD", "1", "IA_TA"):
            lease = LeaseRecord("2001:db8::", duid="00:01:00:02", subnet_id="2",
                                expire=self.lease.expire, lease_type=lease_type)
            with self.subTest(lease_type=lease_type), self.assertRaises(ValueError):
                lease_actions.reservation_from_lease(cfg, lease)

    def test_empty_api_page_result_three_is_success(self):
        client = Mock()
        client.send_command.side_effect = [
            {"arguments": {"leases": [{"ip-address": "192.0.2.1", "cltt": 100, "valid-lft": 200}]}},
            CommandError(RESULT_EMPTY, "No leases")]
        self.assertEqual(len(read_leases_api(client)), 1)

    def test_cancelled_pagination_sends_no_further_requests(self):
        client = Mock()
        self.assertEqual(read_leases_api(client, cancelled=lambda: True), [])
        client.send_command.assert_not_called()


class TestChangeReview(unittest.TestCase):
    def test_snapshot_is_independent_and_diff_preserves_unknown_fields(self):
        project = KeaProject()
        project.dhcp4.dhcp["custom-extension"] = {"x": "original"}
        before = changes.snapshot(project)
        project.dhcp4.dhcp["custom-extension"]["x"] = "changed"
        diff = changes.project_diff(before, project)
        self.assertIn('-      "x": "original"', diff)
        self.assertIn('+      "x": "changed"', diff)
        self.assertEqual(before[4]["Dhcp4"]["custom-extension"]["x"], "original")

    def test_key_reordering_does_not_create_false_diff(self):
        self.assertEqual(changes.config_diff({"x": 1, "y": 2}, {"y": 2, "x": 1}, "test"), "")

    def test_disabled_v6_is_not_shown_as_server_deletion(self):
        project = KeaProject(DhcpConfig.new(4), DhcpConfig.new(6))
        before = changes.snapshot(project)
        project.disable_dhcp6()
        self.assertEqual(changes.project_diff(before, project), "")

    def test_save_as_uses_reviewed_directory_and_preserves_original_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            original, target = Path(tmp) / "original", Path(tmp) / "target"
            project = KeaProject(DhcpConfig.new(4), DhcpConfig.new(6))
            project.save_dir(str(original))
            original_text = (original / "kea-dhcp4.conf").read_text()
            project.dhcp4.dhcp["valid-lifetime"] = 600
            diff = changes.file_diff(project, str(target))
            self.assertIn(str(target / "kea-dhcp4.conf"), diff)
            self.assertFalse(target.exists())  # preview itself is read-only
            paths = project.save_dir(str(target))
            self.assertTrue(all(Path(path).parent == target for path in paths))
            self.assertEqual((original / "kea-dhcp4.conf").read_text(), original_text)
            self.assertEqual(changes.file_diff(project, str(target)), "")

    def test_file_diff_compares_current_destination_even_if_changed_externally(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = KeaProject()
            project.save_dir(tmp)
            path = Path(project.dhcp4.path)
            root = json.loads(path.read_text())
            root["Dhcp4"]["valid-lifetime"] = 900
            path.write_text(json.dumps(root))
            diff = changes.file_diff(project, tmp)
            self.assertIn('-    "valid-lifetime": 900', diff)
            self.assertEqual(json.loads(path.read_text()), root)

    def test_custom_config_basename_is_retained_in_new_directory(self):
        project = KeaProject(DhcpConfig(4, path="/old/custom-v4.conf"))
        self.assertEqual(project.save_targets("/new")[0][1], "/new/custom-v4.conf")
