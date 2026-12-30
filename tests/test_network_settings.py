import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from kea_manager.model.config import DhcpConfig, KeaProject
from kea_manager.model import network_settings as ns
from kea_manager.model.backend import ApiBackend, Endpoint


class NetworkSettingsTests(unittest.TestCase):
    def setUp(self):
        self.cfg = DhcpConfig.new(4)
        self.cfg.dhcp['valid-lifetime'] = 4000
        self.network = self.cfg.add_shared_network('lan')
        self.subnet = self.cfg.add_subnet('192.0.2.0/24', shared_network=self.network)

    def test_scope_inheritance_and_reset_without_materializing(self):
        ns.apply_settings(self.cfg, self.cfg.dhcp, {'renew-timer': '1000'})
        ns.apply_settings(self.cfg, self.network, {'renew-timer': '1200'})
        ns.apply_settings(self.cfg, self.subnet, {'renew-timer': '1500'})
        ns.apply_settings(self.cfg, self.subnet, {'renew-timer': ''})
        scope, parents = ns.context(self.cfg, self.subnet)
        self.assertEqual(ns.inherited('renew-timer', parents), (1200, 'lan'))
        self.assertNotIn('renew-timer', self.subnet)
        self.assertIs(self.subnet, self.network['subnet4'][0])

    def test_invalid_parent_change_is_atomic_and_checks_descendants(self):
        self.subnet['min-valid-lifetime'] = 2000
        before = copy.deepcopy(self.cfg.root)
        with self.assertRaises(ValueError):
            ns.apply_settings(self.cfg, self.cfg.dhcp, {'valid-lifetime': '1500', 'allocator': 'random'})
        self.assertEqual(self.cfg.root, before)

    def test_relay_roundtrip_and_family_validation(self):
        self.subnet['relay'] = {'ip-addresses': ['192.0.2.1'], 'user-context': {'x': 1}}
        ns.apply_settings(self.cfg, self.subnet, {'relay': '192.0.2.2, 192.0.2.3'})
        self.assertEqual(self.subnet['relay']['user-context'], {'x': 1})
        with self.assertRaises(ValueError):
            ns.apply_settings(self.cfg, self.subnet, {'relay': '2001:db8::1'})
        ns.apply_settings(self.cfg, self.subnet, {'relay': ''})
        self.assertNotIn('relay', self.subnet)

    def test_global_relay_not_supported(self):
        self.assertNotIn('relay', ns.fields(4, 'global'))

    def test_invalid_numbers_and_types(self):
        for key, values in {'valid-lifetime': ['-1', '1.5', '4294967296'],
                            't1-percent': ['nan', 'inf', '0', '1'],
                            'adaptive-lease-time-threshold': ['0', '1.1'],
                            'reservations-global': ['yes']}.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    ns.apply_settings(self.cfg, self.cfg.dhcp, {key: value})

    def test_explicit_false_survives_inheritance(self):
        self.cfg.dhcp['reservations-global'] = True
        ns.apply_settings(self.cfg, self.subnet, {'reservations-global': 'false'})
        self.assertIs(self.subnet['reservations-global'], False)

    def test_adaptive_flq_and_incompatible_allocator(self):
        ns.apply_settings(self.cfg, self.network, {'allocator': 'flq', 'adaptive-lease-time-threshold': '.85', 'min-valid-lifetime': '600'})
        self.assertNotIn('allocator', self.subnet)
        before = copy.deepcopy(self.cfg.root)
        with self.assertRaises(ValueError):
            ns.apply_settings(self.cfg, self.subnet, {'allocator': 'shared-flq'})
        self.assertEqual(self.cfg.root, before)
        ns.apply_settings(self.cfg, self.subnet, {'allocator': 'random', 'adaptive-lease-time-threshold': '1'})

    def test_adaptive_requires_shorter_minimum(self):
        with self.assertRaises(ValueError):
            ns.apply_settings(self.cfg, self.network, {'allocator': 'flq', 'adaptive-lease-time-threshold': '.8'})

    def test_parent_allocator_can_be_overridden(self):
        self.subnet.update({'allocator': 'flq', 'min-valid-lifetime': 300})
        ns.apply_settings(self.cfg, self.cfg.dhcp, {'adaptive-lease-time-threshold': '.8'})

    def test_v6_pd_only_flq_and_preferred_lifetime(self):
        cfg = DhcpConfig.new(6)
        subnet = cfg.add_subnet('2001:db8::/64')
        with self.assertRaises(ValueError):
            ns.apply_settings(cfg, subnet, {'allocator': 'flq'})
        ns.apply_settings(cfg, subnet, {'pd-allocator': 'flq', 'adaptive-lease-time-threshold': '.8',
                                        'valid-lifetime': '4000', 'min-valid-lifetime': '600'})
        with self.assertRaises(ValueError):
            ns.apply_settings(cfg, subnet, {'preferred-lifetime': '5000'})
        ns.apply_settings(cfg, subnet, {'preferred-lifetime': '2000', 'interface-id': 'relay-1'})

    def test_ratios_and_explicit_timer_zero(self):
        ns.apply_settings(self.cfg, self.subnet, {'calculate-tee-times': 'true', 'renew-timer': '0',
                                                 'rebind-timer': '0', 't1-percent': '.4', 't2-percent': '.7'})
        with self.assertRaises(ValueError):
            ns.apply_settings(self.cfg, self.subnet, {'t1-percent': '.8'})

    def test_lifetime_triplets(self):
        for values in ({'min-valid-lifetime': '5000'}, {'max-valid-lifetime': '3000'}):
            with self.assertRaises(ValueError):
                ns.apply_settings(self.cfg, self.subnet, values)

    def test_sflq_pool_size_limit(self):
        self.subnet['pools'] = [{'pool': '10.0.0.0/7'}]
        with self.assertRaises(ValueError):
            ns.apply_settings(self.cfg, self.subnet, {'allocator': 'shared-flq'})

    def test_save_validates_before_writing_either_family(self):
        cfg6 = DhcpConfig.new(6)
        cfg6.dhcp['allocator'] = 'flq'
        project = KeaProject(self.cfg, cfg6)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, 'kea-dhcp4.conf')
            path.write_text('original')
            with self.assertRaises(ValueError):
                project.save_dir(directory)
            self.assertEqual(path.read_text(), 'original')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, 'kea-dhcp6.conf')
            with self.assertRaises(ValueError):
                cfg6.save(str(path))
            self.assertFalse(path.exists())

    def test_api_invalid_settings_do_not_reach_server(self):
        backend = ApiBackend(Endpoint())
        self.cfg.dhcp['t1-percent'] = float('nan')
        with self.assertRaises(ValueError):
            backend.save(KeaProject(self.cfg))

    def test_export_roundtrip_preserves_unknown(self):
        self.network['user-context'] = {'keep': True}
        ns.apply_settings(self.cfg, self.network, {'relay': '192.0.2.1', 'allocator': 'random'})
        with tempfile.TemporaryDirectory() as d:
            self.cfg.save(str(Path(d, 'config.json')))
            loaded = DhcpConfig.load(str(Path(d, 'config.json')), 4)
            self.assertEqual(loaded.root, self.cfg.root)

    def test_identifier_selection_order(self):
        ns.apply_settings(self.cfg, self.cfg.dhcp, {'host-reservation-identifiers': 'client-id, hw-address'})
        self.assertEqual(self.cfg.dhcp['host-reservation-identifiers'], ['client-id', 'hw-address'])
        with self.assertRaises(ValueError):
            ns.apply_settings(self.cfg, self.cfg.dhcp, {'host-reservation-identifiers': 'unknown'})


class ReservationExtensionsTests(unittest.TestCase):
    def setUp(self):
        self.cfg = DhcpConfig.new(4)
        self.subnet = self.cfg.add_subnet('192.0.2.0/24')

    def test_global_clientid_pxe_and_local_membership(self):
        entry = self.cfg.add_reservation(self.cfg.dhcp, family=4, client_id='01:ab:cd',
                                         ip_address='198.51.100.1', next_server='192.0.2.5',
                                         server_hostname='pxe', boot_file_name='boot.efi')
        self.assertEqual(entry['client-id'], '01:ab:cd')
        self.assertNotIn('hw-address', entry)
        with self.assertRaises(ValueError):
            self.cfg.add_reservation(self.subnet, client_id='01:ab:cd', ip_address='198.51.100.1')

    def test_pxe_only_and_identifier_only_reservations(self):
        self.cfg.add_reservation(self.subnet, client_id='aa:bb', boot_file_name='boot.efi')
        self.cfg.add_reservation(self.subnet, circuit_id="'port1'")

    def test_duplicate_identifier_bytes_atomic(self):
        self.cfg.add_reservation(self.subnet, client_id='AA:BB')
        with self.assertRaises(ValueError):
            self.cfg.add_reservation(self.subnet, client_id='aabb')
        self.assertEqual(len(self.subnet['reservations']), 1)

    def test_update_preserves_options_and_unknown_and_removes_previous_identifier(self):
        entry = self.cfg.add_reservation(self.subnet, hw_address='00:11:22:33:44:55')
        entry.update({'option-data': [{'name': 'routers', 'data': '192.0.2.1'}], 'user-context': {'x': 1}})
        self.cfg.update_reservation(self.subnet, 0, client_id='01:ab', boot_file_name='boot.efi')
        self.assertNotIn('hw-address', entry)
        self.assertEqual(entry['option-data'][0]['name'], 'routers')
        self.assertEqual(entry['user-context'], {'x': 1})
        self.cfg.update_reservation(self.subnet, 0, client_id='01:ab', boot_file_name='')
        self.assertNotIn('boot-file-name', entry)

    def test_pxe_limits_and_family(self):
        for kw in ({'server_hostname': 'x' * 64}, {'boot_file_name': 'я' * 64}, {'next_server': '::1'}):
            with self.assertRaises(ValueError):
                self.cfg.add_reservation(self.subnet, client_id='01:aa', **kw)
        with self.assertRaises(ValueError):
            DhcpConfig.reservation_fields({}, family=6, duid='00:01', next_server='192.0.2.1')

    def test_two_identifiers_are_rejected(self):
        with self.assertRaises(ValueError):
            self.cfg.add_reservation(self.subnet, hw_address='00:11:22:33:44:55', client_id='01:aa')

    def test_global_v6_family_and_preserved_prefixes(self):
        cfg = DhcpConfig.new(6)
        entry = cfg.add_reservation(cfg.dhcp, family=6, duid='00:01', ip_addresses=['2001:db8::1'])
        entry['prefixes'] = ['2001:db8:1::/64']
        cfg.update_reservation(cfg.dhcp, 0, family=6, duid='00:01', ip_addresses=['2001:db8::2'])
        self.assertEqual(entry['prefixes'], ['2001:db8:1::/64'])
        with self.assertRaises(ValueError):
            cfg.add_reservation(cfg.dhcp, family=6, client_id='00:02')

    def test_lease_without_mac_uses_client_id(self):
        import time
        from kea_manager.model.leases import LeaseRecord
        from kea_manager.model import lease_actions
        lease = LeaseRecord('192.0.2.10', client_id='01:ab:cd', subnet_id=str(self.subnet['id']), expire=int(time.time()) + 100)
        subnet, initial = lease_actions.reservation_from_lease(self.cfg, lease)
        self.assertEqual(initial['client-id'], '01:ab:cd')
        lease_actions.add_lease_reservation(self.cfg, subnet, {'client_id': initial['client-id'], 'ip_address': initial['ip-address']})

    def test_reservation_rejects_reserved_addresses_and_oversized_identifiers(self):
        for address in ('0.0.0.0', '255.255.255.255'):
            with self.assertRaises(ValueError):
                self.cfg.add_reservation(self.cfg.dhcp, family=4, client_id='01:ab', ip_address=address)
        with self.assertRaises(ValueError):
            self.cfg.add_reservation(self.subnet, client_id='aa' * 256)
        with self.assertRaises(ValueError):
            self.cfg.add_reservation(self.subnet, flex_id="'" + 'a' * 129 + "'")

    def test_pxe_exact_byte_boundaries(self):
        self.cfg.add_reservation(self.subnet, client_id='01:ab', server_hostname='x' * 63,
                                 boot_file_name='x' * 127)
