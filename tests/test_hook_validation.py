"""Hook preflight and empty-map preservation regressions (Kea 3.2.1)."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from kea_manager.model import DhcpConfig, KeaProject, hooks
from kea_manager.model.backend import ApiBackend


class HookValidationTests(unittest.TestCase):
    def test_ddns_empty_map_roundtrip(self):
        cfg = DhcpConfig.new(4)
        entry = hooks.enable(cfg.dhcp, 'libdhcp_ddns_tuning.so')
        with self.assertRaisesRegex(ValueError, 'parameters'):
            hooks.validate_config(cfg.dhcp, 4)
        hooks.set_parameters(cfg.dhcp, 'libdhcp_ddns_tuning.so', {})
        self.assertEqual(entry['parameters'], {})
        hooks.validate_config(cfg.dhcp, 4)
        with tempfile.TemporaryDirectory() as d:
            p = str(Path(d)/'kea-dhcp4.conf')
            cfg.save(p)
            self.assertIn('"parameters": {}', Path(p).read_text())
        hooks.set_parameters(cfg.dhcp, 'libdhcp_ddns_tuning.so', None)
        self.assertNotIn('parameters', entry)

    def test_required_fields_and_types(self):
        for name, bad, good in [
            ('flex_option', {}, {'options': []}),
            ('run_script', {'name': []}, {'name': '/remote/script.sh'}),
            ('lease_query', {'requesters': []}, {'requesters': ['192.0.2.1']}),
            ('ha', {'high-availability': [{}]}, {'high-availability': [
                {'mode': 'passive-backup', 'this-server-name': 's1',
                 'peers': [{'name': 's1', 'url': 'http://192.0.2.1/', 'role': 'primary'}]}]}),
        ]:
            name = 'libdhcp_' + name + '.so'
            with self.subTest(name=name):
                self.assertTrue(hooks.parameter_errors(name, {'parameters': bad}))
                self.assertFalse(hooks.parameter_errors(name, {'parameters': good}))
        self.assertTrue(hooks.parameter_errors('libdhcp_ddns_tuning.so', {'parameters': {'hostname-expr': 3}}))
        self.assertTrue(hooks.parameter_errors('custom.so', {'parameters': []}))

    def test_optional_custom_and_family(self):
        for name in ('libdhcp_lease_cmds.so', 'libdhcp_flex_id.so', 'custom.so'):
            hooks.validate_config({'hooks-libraries': [{'library': name}]}, 6)
        hooks.validate_config({'hooks-libraries': [{'library': 'libdhcp_ping_check.so', 'parameters': {}}]}, 4)
        with self.assertRaises(ValueError):
            hooks.validate_config({'hooks-libraries': [{'library': 'libdhcp_ping_check.so', 'parameters': {}}]}, 6)

    def invalid_project(self):
        project = KeaProject(DhcpConfig.new(4), DhcpConfig.new(6))
        project.dhcp6.configured = True
        hooks.enable(project.dhcp6.dhcp, 'libdhcp_run_script.so')
        return project

    def test_file_preflight_checks_both_before_any_write(self):
        project = self.invalid_project()
        before = copy.deepcopy(project.dhcp6.root)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, 'DHCP6'):
                project.save_dir(d)
            self.assertEqual(list(Path(d).iterdir()), [])
        self.assertEqual(project.dhcp6.root, before)

    def test_api_preflight_sends_no_commands(self):
        project = self.invalid_project()
        ep4, ep6 = Mock(), Mock()
        backend = ApiBackend(ep4, ep6)
        with self.assertRaisesRegex(ValueError, 'DHCP6'):
            backend.save(project)
        ep4.client.assert_not_called()
        ep6.client.assert_not_called()
