import copy
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from kea_manager.model.config import DhcpConfig, KeaProject
from kea_manager.model import prefix_delegation as pd, lease_actions, leases
from kea_manager.model.backend import ApiBackend, Endpoint


def pool(prefix='2001:db8:100::', prefix_len=48, delegated_len=56):
    return {'prefix': prefix, 'prefix-len': prefix_len, 'delegated-len': delegated_len}


class PdModelTests(unittest.TestCase):
    def setUp(self):
        self.cfg = DhcpConfig.new(6)
        self.shared = self.cfg.add_shared_network('lan')
        self.subnet = self.cfg.add_subnet('2001:db8:1::/64', 1, shared_network=self.shared)

    def test_pool_outside_subnet_and_shared_network_roundtrip(self):
        pd.edit_pool(self.cfg, self.subnet, pool())
        self.assertEqual(self.shared['subnet6'][0]['pd-pools'], [pool()])
        self.assertNotIn('pd-pools', self.cfg.dhcp)
        with tempfile.TemporaryDirectory() as d:
            filename = str(Path(d, 'kea-dhcp6.conf'))
            self.cfg.save(filename)
            self.assertEqual(DhcpConfig.load(filename, 6).root, self.cfg.root)

    def test_canonical_v6_and_length_bounds(self):
        invalid = [pool('192.0.2.0'), pool('2001:db8:100::1'), pool('ff00::', 8),
                   pool('::', 0), pool(prefix_len=True), pool(prefix_len='48'),
                   pool(delegated_len=47), pool(delegated_len=129), pool('2001:db8:100::/48')]
        for value in invalid:
            before = copy.deepcopy(self.cfg.root)
            with self.subTest(value=value), self.assertRaises(ValueError):
                pd.edit_pool(self.cfg, self.subnet, value)
            self.assertEqual(self.cfg.root, before)

    def test_single_prefix_and_128_boundary(self):
        pd.edit_pool(self.cfg, self.subnet, pool(delegated_len=48))
        pd.edit_pool(self.cfg, self.subnet, pool('2001:db8:200::1', 128, 128))
        self.cfg.validate()

    def test_overlap_in_same_subnet_rejected_even_with_other_classes(self):
        pd.edit_pool(self.cfg, self.subnet, pool())
        for value in [pool(), pool('2001:db8:100:100::', 56, 64)]:
            value['client-class'] = 'different'
            with self.assertRaises(ValueError):
                pd.edit_pool(self.cfg, self.subnet, value)
        self.assertEqual(len(self.subnet['pd-pools']), 1)

    def test_same_pool_in_different_subnets_allowed(self):
        pd.edit_pool(self.cfg, self.subnet, pool())
        second = self.cfg.add_subnet('2001:db8:2::/64', 2)
        pd.edit_pool(self.cfg, second, pool())
        self.cfg.validate()

    def test_exclusion_pair_and_first_delegated_prefix(self):
        entry = pool()
        entry.update({'excluded-prefix': '2001:db8:100:1::', 'excluded-prefix-len': 64})
        pd.edit_pool(self.cfg, self.subnet, entry)
        for excluded, size in [('2001:db8:100:100::', 64), ('2001:db8:100::', 56),
                               ('2001:db8:100:1::1', 64), ('2001:db8:100:1::', 129),
                               ('192.0.2.1', 64), ('2001:db8:100:1::', 0)]:
            with self.subTest(excluded=excluded, size=size), self.assertRaises(ValueError):
                pd.edit_pool(self.cfg, self.subnet, {'excluded-prefix': excluded, 'excluded-prefix-len': size}, 0)
        pd.edit_pool(self.cfg, self.subnet, {'excluded-prefix': None, 'excluded-prefix-len': None}, 0)
        self.assertNotIn('excluded-prefix', self.subnet['pd-pools'][0])

    def test_partial_exclusion_rejected_and_disabled_zero_pair_accepted(self):
        for update in ({'excluded-prefix': '2001:db8:100:1::'}, {'excluded-prefix-len': 64}):
            with self.assertRaises(ValueError):
                pd.edit_pool(self.cfg, self.subnet, dict(pool(), **update))
        pd.edit_pool(self.cfg, self.subnet, dict(pool(), **{'excluded-prefix': '::', 'excluded-prefix-len': 0}))

    def test_update_preserves_unknown_and_options_and_is_atomic(self):
        original = pool()
        original.update({'user-context': {'keep': 1}, 'option-data': [{'code': 23, 'data': '2001:db8::53'}],
                         'client-classes': ['router'], 'evaluate-additional-classes': ['pxe']})
        self.subnet['pd-pools'] = [original]
        pd.edit_pool(self.cfg, self.subnet, {'delegated-len': 60, 'client-class': 'router'}, 0)
        self.assertIs(original, self.subnet['pd-pools'][0])
        self.assertEqual(original['user-context'], {'keep': 1})
        self.assertEqual(original['client-classes'], ['router'])
        before = copy.deepcopy(original)
        with self.assertRaises(ValueError):
            pd.edit_pool(self.cfg, self.subnet, {'delegated-len': 32}, 0)
        self.assertEqual(original, before)

    def test_preview_and_delete_do_not_touch_address_pools(self):
        self.subnet['pools'] = [{'pool': '2001:db8:1::10-2001:db8:1::20'}]
        before = copy.deepcopy(self.cfg.root)
        pd.edit_pool(self.cfg, self.subnet, pool(), commit=False)
        self.assertEqual(self.cfg.root, before)
        pd.edit_pool(self.cfg, self.subnet, pool())
        pd.remove_pool(self.cfg, self.subnet, 0)
        self.assertEqual(self.subnet['pools'], before['Dhcp6']['shared-networks'][0]['subnet6'][0]['pools'])
        with self.assertRaises(ValueError):
            pd.remove_pool(self.cfg, self.subnet, 0)

    def test_ipv4_and_foreign_subnet_rejected(self):
        cfg4 = DhcpConfig.new(4)
        with self.assertRaises(ValueError):
            pd.edit_pool(cfg4, cfg4.add_subnet('192.0.2.0/24'), pool())
        with self.assertRaises(ValueError):
            pd.edit_pool(self.cfg, copy.deepcopy(self.subnet), pool())

    def test_sflq_effective_capacity_is_checked_before_commit(self):
        self.shared['pd-allocator'] = 'shared-flq'
        with self.assertRaises(ValueError):
            pd.edit_pool(self.cfg, self.subnet, pool('2001:db8::', 32, 64))
        pd.edit_pool(self.cfg, self.subnet, pool('2001:db8::', 32, 56))

    def test_invalid_loaded_pool_blocked_before_any_file_or_api_write(self):
        self.subnet['pd-pools'] = [pool(delegated_len=20)]
        project = KeaProject(DhcpConfig.new(4), self.cfg)
        with tempfile.TemporaryDirectory() as d:
            filename = Path(d, 'kea-dhcp4.conf')
            filename.write_text('original')
            with self.assertRaises(ValueError):
                project.save_dir(d)
            self.assertEqual(filename.read_text(), 'original')
            self.assertFalse(Path(d, 'kea-dhcp6.conf').exists())
        ep = Mock(spec=Endpoint)
        backend = ApiBackend(ep, ep)
        with self.assertRaises(ValueError):
            backend.save(project)
        ep.client.assert_not_called()

    def test_malformed_pool_reports_validation_error(self):
        for value in [None, {}, ['bad'], [{'prefix': '2001:db8::'}]]:
            self.subnet['pd-pools'] = value
            with self.assertRaises(ValueError):
                self.cfg.validate()


class PdReservationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = DhcpConfig.new(6)
        self.subnet = self.cfg.add_subnet('2001:db8:1::/64', 1)

    def test_multiple_prefixes_and_sparse_exclusions(self):
        entry = self.cfg.add_reservation(self.subnet, duid='00:01', prefixes=['2001:db8:100::/56', '2001:db8:200::/56'],
                                         excluded_prefixes=['', '2001:db8:200:1::/64'])
        self.assertEqual(entry['excluded-prefixes'], ['', '2001:db8:200:1::/64'])
        self.cfg.validate()

    def test_global_prefix_reservation_outside_dynamic_pools(self):
        entry = self.cfg.add_reservation(self.cfg.dhcp, family=6, duid='00:01', prefixes=['2001:db8:ffff::/48'])
        self.assertNotIn('ip-addresses', entry)
        self.cfg.validate()

    def test_incorrect_prefixes_and_exclusions(self):
        cases = [(['192.0.2.0/24'], []), (['2001:db8::1/64'], []), (['2001:db8::'], []),
                 (['2001:db8::/129'], []), (['ff00::/8'], []),
                 (['2001:db8::/56'], ['2001:db9::/64']),
                 (['2001:db8::/56'], ['2001:db8::/56']),
                 (['2001:db8::/56', '2001:db8:100::/56'], ['']),
                 ([], ['2001:db8::/64']), (['2001:db8::/64'] * 2, []),
                 (['2001:db8::/64'], [None])]
        for prefixes, excluded in cases:
            with self.subTest(prefixes=prefixes, excluded=excluded), self.assertRaises(ValueError):
                self.cfg.add_reservation(self.subnet, duid='00:01', prefixes=prefixes, excluded_prefixes=excluded)
        self.assertNotIn('reservations', self.subnet)

    def test_edit_and_clear_preserve_other_data(self):
        entry = self.cfg.add_reservation(self.subnet, duid='00:01', prefixes=['2001:db8:100::/56'],
                                         excluded_prefixes=['2001:db8:100:1::/64'])
        entry.update({'user-context': {'a': 1}, 'option-data': [{'name': 'dns-servers', 'data': '2001:db8::53'}]})
        self.cfg.update_reservation(self.subnet, 0, duid='00:01', hostname='router')
        self.assertEqual(entry['excluded-prefixes'], ['2001:db8:100:1::/64'])
        before = copy.deepcopy(entry)
        with self.assertRaises(ValueError):
            self.cfg.update_reservation(self.subnet, 0, duid='00:01', prefixes=['2001:db8:200::/56'])
        self.assertEqual(entry, before)
        self.cfg.update_reservation(self.subnet, 0, duid='00:01', prefixes=[], excluded_prefixes=[])
        self.assertNotIn('prefixes', entry)
        self.assertNotIn('excluded-prefixes', entry)
        self.assertEqual(entry['user-context'], {'a': 1})
        self.assertIn('option-data', entry)

    def test_duplicate_prefix_rejected_but_self_update_works(self):
        self.cfg.add_reservation(self.subnet, duid='00:01', prefixes=['2001:db8:100::/56'])
        with self.assertRaises(ValueError):
            self.cfg.add_reservation(self.subnet, duid='00:02', prefixes=['2001:0db8:0100::/56'])
        self.cfg.update_reservation(self.subnet, 0, duid='00:01', prefixes=['2001:db8:100::/56'])

    def test_prefixes_not_allowed_for_ipv4(self):
        with self.assertRaises(ValueError):
            DhcpConfig.reservation_fields({'subnet': '192.0.2.0/24'}, client_id='00:01', prefixes=['2001:db8::/64'])

    def test_loaded_bad_reservation_is_not_saved(self):
        self.subnet['reservations'] = [{'duid': '00:01', 'prefixes': ['2001:db8::/56'],
                                        'excluded-prefixes': ['2001:db9::/64']}]
        with self.assertRaises(ValueError):
            self.cfg.validate()

    def test_loaded_exclusions_require_matching_prefix_list(self):
        for fields in ({'excluded-prefixes': []},
                       {'prefixes': ['2001:db8::/56'], 'excluded-prefixes': []}):
            self.subnet['reservations'] = [dict(duid='00:01', **fields)]
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.cfg.validate()
        self.subnet.pop('reservations')
        entry = self.cfg.add_reservation(self.subnet, duid='00:01',
                                        prefixes=['2001:db8::/56'], excluded_prefixes=[])
        self.assertNotIn('excluded-prefixes', entry)
        self.cfg.validate()

    def test_pd_lease_conversion_keeps_prefix_length_and_exact_subnet(self):
        raw = {'ip-address': '2001:db8:100::', 'prefix-len': 56, 'type': 'IA_PD',
               'duid': '00:01', 'subnet-id': 1, 'cltt': int(time.time()), 'valid-lft': 600}
        record = leases._api_row_to_record(raw, 6)
        subnet, initial = lease_actions.reservation_from_lease(self.cfg, record)
        self.assertIs(subnet, self.subnet)
        self.assertEqual(initial['prefixes'], ['2001:db8:100::/56'])
        self.assertNotIn('ip-addresses', initial)
        self.assertEqual(record.address_label, '2001:db8:100::/56')
        lease_actions.add_lease_reservation(self.cfg, subnet, {'duid': initial['duid'], 'prefixes': initial['prefixes']})

    def test_csv_pd_length_missing_length_and_ta_rejection(self):
        record = leases._row_to_record({'address': '2001:db8:100::', 'prefix_len': '56',
            'lease_type': '2', 'duid': '00:01', 'subnet_id': '1', 'expire': str(int(time.time()) + 600)}, 6)
        self.assertEqual(record.prefix_len, 56)
        self.assertEqual(lease_actions.reservation_from_lease(self.cfg, record)[1]['prefixes'], ['2001:db8:100::/56'])
        for value in [None, -1, 129]:
            record.prefix_len = value
            with self.assertRaises(ValueError):
                lease_actions.reservation_from_lease(self.cfg, record)
        record.lease_type = 'IA_TA'
        with self.assertRaises(ValueError):
            lease_actions.reservation_from_lease(self.cfg, record)

    def test_global_duplicate_prefix_blocks_conversion(self):
        self.cfg.add_reservation(self.cfg.dhcp, family=6, duid='00:02', prefixes=['2001:db8:100::/56'])
        record = leases.LeaseRecord('2001:db8:100::', duid='00:01', subnet_id='1',
                  expire=int(time.time()) + 600, lease_type='IA_PD', prefix_len=56)
        with self.assertRaises(ValueError):
            lease_actions.reservation_from_lease(self.cfg, record)
