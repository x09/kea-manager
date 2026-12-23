"""Регрессии shared-networks, DHCPv6 reservations и API-бэкенда."""

import copy
import json
from pathlib import Path
import tempfile
import unittest

from kea_manager.model import DhcpConfig, KeaProject
from kea_manager.model.backend import ApiBackend, Endpoint
from kea_manager.util import ctrlsocket
from test_core import _FakeKeaHTTP


class TestSharedNetworks(unittest.TestCase):
    def config(self, family):
        key = "subnet4" if family == 4 else "subnet6"
        cidr = "192.0.2.0/24" if family == 4 else "2001:db8::/64"
        body = {key: [{"id": 2, "subnet": cidr}], "shared-networks": [
            {"name": "lan", "valid-lifetime": 7200,
             "relay": {"ip-addresses": ["192.0.2.1" if family == 4 else "2001:db8::1"]},
             "user-context": {"site": "office"},
             key: [{"id": 1, "subnet": cidr, "user-context": {"keep": True}}]},
            {"name": "empty"}]}
        return DhcpConfig(family, {f"Dhcp{family}": body}, configured=True)

    def test_read_only_traversal_and_round_trip(self):
        for family in (4, 6):
            with self.subTest(family=family):
                cfg = self.config(family)
                before = copy.deepcopy(cfg.root)
                self.assertEqual([s["id"] for s in cfg.subnets()], [2, 1])
                self.assertEqual(cfg.next_subnet_id(), 3)
                self.assertEqual(cfg.root, before)
                network = cfg.shared_networks()[0]
                nested = cfg.subnets_in(network)[0]
                nested["id"] = 7
                cfg.add_subnet(nested["subnet"], shared_network=network)
                with tempfile.TemporaryDirectory() as d:
                    path = str(Path(d) / "kea.conf")
                    cfg.save(path)
                    loaded = DhcpConfig.load(path, family)
                self.assertEqual(loaded.root, cfg.root)
                self.assertEqual(len(loaded.subnets_in()), 1)
                self.assertEqual(len(loaded.subnets_in(loaded.shared_networks()[0])), 2)
                self.assertEqual(network["relay"], before[f"Dhcp{family}"]["shared-networks"][0]["relay"])
                self.assertEqual(nested["user-context"], {"keep": True})

    def test_unique_ids_include_every_container(self):
        for family in (4, 6):
            with self.subTest(family=family):
                cfg = self.config(family)
                first = cfg.subnets()[0]
                with self.assertRaises(ValueError):
                    cfg.add_subnet(first["subnet"], 1)
                with self.assertRaises(ValueError):
                    cfg.add_subnet(first["subnet"], 2, shared_network=cfg.shared_networks()[1])
                with self.assertRaises(ValueError):
                    cfg.validate_subnet_id(1, current=first)
                cfg.validate_subnet_id(2, current=first)
                for value in (0, -1, 4294967295, True, "1"):
                    with self.assertRaises(ValueError):
                        cfg.validate_subnet_id(value)

    def test_delete_uses_original_container_and_identity(self):
        cfg = self.config(4)
        # Даже одинаковые dict не должны приводить к удалению другого объекта.
        network = cfg.shared_networks()[0]
        clone = copy.deepcopy(cfg.subnets_in()[0])
        network["subnet4"].append(clone)
        cfg.remove_subnet(2)
        self.assertEqual(len(cfg.subnets_in()), 1)
        self.assertEqual([s["id"] for s in cfg.subnets_in(network)], [1])
        cfg.remove_subnet(1)
        self.assertEqual(cfg.subnets_in(network), [])
        self.assertEqual(cfg.subnets_in()[0]["id"], 2)
        self.assertIn("relay", network)

    def test_network_crud_and_foreign_container(self):
        cfg = self.config(6)
        network = cfg.add_shared_network(" new ")
        cfg.rename_shared_network(network, "renamed")
        self.assertEqual(network["name"], "renamed")
        for name in ("lan", "  "):
            with self.assertRaises(ValueError):
                cfg.add_shared_network(name)
        before = copy.deepcopy(cfg.root)
        with self.assertRaises(ValueError):
            cfg.add_subnet("2001:db8:1::/64", shared_network={"name": "foreign"})
        self.assertEqual(cfg.root, before)
        cfg.remove_shared_network(network)
        self.assertEqual(len(cfg.shared_networks()), 2)


class TestIPv6Reservations(unittest.TestCase):
    def setUp(self):
        self.cfg = DhcpConfig.new(6)
        self.subnet = self.cfg.add_subnet("2001:db8::/64")
        self.duid = "00:03:00:01:00:11:22:33:44:55"

    def test_old_single_address_call_emits_ipv6_array(self):
        entry = self.cfg.add_reservation(self.subnet, "00:11:22:33:44:55", "2001:db8::10")
        self.assertEqual(entry["ip-addresses"], ["2001:db8::10"])
        self.assertNotIn("ip-address", entry)

    def test_duid_multi_address_update_preserves_prefixes_and_options(self):
        entry = self.cfg.add_reservation(self.subnet, duid=self.duid,
                                        ip_addresses=["2001:db8::10", "2001:db8::11"])
        extra = {"prefixes": ["2001:db8:100::/56"],
                 "excluded-prefixes": ["2001:db8:100:1::/64"],
                 "option-data": [{"name": "dns-servers", "data": "2001:db8::53"}],
                 "user-context": {"owner": "lab"}}
        entry.update(copy.deepcopy(extra))
        self.cfg.update_reservation(self.subnet, 0, duid=self.duid,
                                    ip_addresses=["2001:db8::12"], hostname="router")
        self.assertEqual(entry["ip-addresses"], ["2001:db8::12"])
        self.assertNotIn("hw-address", entry)
        self.assertNotIn("ip-address", entry)
        for key, value in extra.items():
            self.assertEqual(entry[key], value)
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "kea-dhcp6.conf")
            self.cfg.save(path)
            self.assertEqual(DhcpConfig.load(path, 6).root, self.cfg.root)

    def test_invalid_edit_does_not_mutate_reservation(self):
        self.cfg.add_reservation(self.subnet, duid=self.duid, ip_addresses=["2001:db8::10"])
        before = copy.deepcopy(self.cfg.root)
        for values in ({"ip_addresses": ["192.0.2.1"]},
                       {"ip_addresses": ["2001:db8:1::1"]},
                       {"ip_addresses": ["bad"]},
                       {"hw_address": "00:11:22:33:44:55"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.cfg.update_reservation(self.subnet, 0, duid=self.duid, **values)
            self.assertEqual(self.cfg.root, before)

    def test_legacy_ipv6_key_is_repaired_on_edit(self):
        entry = {"hw-address": "00:11:22:33:44:55", "ip-address": "2001:db8::10"}
        self.subnet["reservations"] = [entry]
        self.cfg.update_reservation(self.subnet, 0, duid=self.duid,
                                    ip_addresses=["2001:db8::11"])
        self.assertNotIn("ip-address", entry)
        self.assertNotIn("hw-address", entry)
        self.assertEqual(entry["duid"], self.duid)

    def test_bad_duid_rejected_without_adding_entry(self):
        for duid in ("x:y", "00:1", "00::01"):
            with self.assertRaises(ValueError):
                self.cfg.add_reservation(self.subnet, duid=duid, ip_addresses=["2001:db8::10"])
        self.assertNotIn("reservations", self.subnet)


class TestApiPreflight(unittest.TestCase):
    def test_v6_test_failure_does_not_apply_v4(self):
        commands = []

        def handler(family):
            def respond(req, auth):
                if req["command"] == "config-get":
                    return 200, json.dumps({"result": 0, "arguments": {f"Dhcp{family}": {}}})
                commands.append(req["command"])
                if family == 6 and req["command"] == "config-test":
                    return 200, json.dumps({"result": 1, "text": "invalid IPv6 config"})
                return 200, json.dumps({"result": 0})
            return respond

        with _FakeKeaHTTP(handler(4)) as server4, _FakeKeaHTTP(handler(6)) as server6:
            backend = ApiBackend(Endpoint(host="127.0.0.1", port=server4.port),
                                 Endpoint(host="127.0.0.1", port=server6.port))
            project = backend.load()
            for cfg in (project.dhcp4, project.dhcp6):
                cfg.dhcp["valid-lifetime"] = 600
            with self.assertRaises(ctrlsocket.CommandError):
                backend.save(project)
        self.assertEqual(commands, ["config-test", "config-test"])

    def test_both_families_are_tested_before_set_and_write(self):
        commands = []

        def handler(family):
            state = {f"Dhcp{family}": {}}
            def respond(req, auth):
                if req["command"] == "config-get":
                    return 200, json.dumps({"result": 0, "arguments": state})
                commands.append((req["command"], next(iter(req.get("arguments", {})), None)))
                if req["command"] == "config-set":
                    state.clear()
                    state.update(req["arguments"])
                return 200, json.dumps({"result": 0})
            return respond

        with _FakeKeaHTTP(handler(4)) as server4, _FakeKeaHTTP(handler(6)) as server6:
            backend = ApiBackend(Endpoint(host="127.0.0.1", port=server4.port),
                                 Endpoint(host="127.0.0.1", port=server6.port))
            project = backend.load()
            for cfg in (project.dhcp4, project.dhcp6):
                cfg.dhcp["valid-lifetime"] = 600
            result = backend.save(project)
        self.assertEqual(len(result), 2)
        self.assertEqual(commands, [("config-test", "Dhcp4"), ("config-test", "Dhcp6"),
                                    ("config-set", "Dhcp4"), ("config-write", None),
                                    ("config-set", "Dhcp6"), ("config-write", None)])

    def test_missing_v6_endpoint_fails_before_any_command(self):
        commands = []

        def handler(req, auth):
            commands.append(req)
            return 200, json.dumps({"result": 0})

        with _FakeKeaHTTP(handler) as server:
            backend = ApiBackend(Endpoint(host="127.0.0.1", port=server.port))
            with self.assertRaises(ctrlsocket.ControlSocketError):
                backend.save(KeaProject(DhcpConfig.new(4), DhcpConfig.new(6)))
        self.assertEqual(commands, [])
