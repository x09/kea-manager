"""Regression cases from the review of scoped settings, reservations and PD."""
import copy
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from kea_manager.model.config import DhcpConfig, KeaProject
from kea_manager.model.backend import ApiBackend, Endpoint
from kea_manager.model import network_settings as ns, prefix_delegation as pd, lease_actions
from kea_manager.model.leases import LeaseRecord


def config(family=6):
    cfg = DhcpConfig.new(family)
    subnet = cfg.add_subnet('192.0.2.0/24' if family == 4 else '2001:db8:1::/64', 1)
    return cfg, subnet


def pool(**extra):
    return dict({'prefix': '2001:db8:100::', 'prefix-len': 48, 'delegated-len': 56}, **extra)


class PdReviewTests(unittest.TestCase):
    def test_list_classes_are_replaced_by_legacy_edit_without_conflict(self):
        cfg, subnet = config()
        entry = pool(**{'client-classes': ['router', 'known'], 'user-context': {'keep': True},
                        'option-data': [], 'evaluate-additional-classes': ['extra']})
        subnet['pd-pools'] = [entry]
        pd.edit_pool(cfg, subnet, {'client-class': 'premium'}, 0)
        self.assertIs(entry, subnet['pd-pools'][0])
        self.assertEqual(entry['client-classes'], ['premium'])
        self.assertNotIn('client-class', entry)
        self.assertEqual(entry['user-context'], {'keep': True})
        self.assertEqual(entry['evaluate-additional-classes'], ['extra'])

    def test_legacy_classes_roundtrip_and_explicit_clear(self):
        cfg, subnet = config()
        subnet['pd-pools'] = [pool(**{'client-class': 'router'})]
        pd.edit_pool(cfg, subnet, {'delegated-len': 60}, 0)
        self.assertEqual(subnet['pd-pools'][0]['client-class'], 'router')
        pd.edit_pool(cfg, subnet, {'client-classes': ['router', 'second class']}, 0)
        self.assertEqual(pd.pool_classes(subnet['pd-pools'][0]), ['router', 'second class'])
        self.assertNotIn('client-class', subnet['pd-pools'][0])
        pd.edit_pool(cfg, subnet, {'client-classes': []}, 0)
        self.assertNotIn('client-classes', subnet['pd-pools'][0])

    def test_bad_class_lists_and_both_formats_are_rejected_atomically(self):
        cfg, subnet = config()
        for values in ({'client-classes': 'router'}, {'client-classes': [1]},
                       {'client-classes': ['']}, {'client-class': 1},
                       {'client-class': 'a', 'client-classes': ['b']}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                pd.edit_pool(cfg, subnet, pool(**values))
            self.assertNotIn('pd-pools', subnet)
        subnet['pd-pools'] = [pool(**{'client-class': 'a', 'client-classes': ['b']})]
        with self.assertRaises(ValueError):
            cfg.validate()
        pd.edit_pool(cfg, subnet, {'client-classes': ['a', 'b']}, 0)
        cfg.validate()

    def test_zero_prefix_rejected_at_edit_load_and_lease_conversion(self):
        cfg, subnet = config()
        with self.assertRaises(ValueError):
            cfg.add_reservation(subnet, duid='01:aa', prefixes=['::/0'])
        self.assertNotIn('reservations', subnet)
        subnet['reservations'] = [{'duid': '01:aa', 'prefixes': ['::/0']}]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, 'config.json')
            with self.assertRaises(ValueError):
                cfg.save(str(path))
            self.assertFalse(path.exists())
        subnet.pop('reservations')
        record = LeaseRecord('::', duid='01:aa', subnet_id='1', lease_type='IA_PD',
                             prefix_len=0, expire=int(time.time()) + 300)
        with self.assertRaises(ValueError):
            lease_actions.reservation_from_lease(cfg, record)
        cfg.add_reservation(subnet, duid='01:aa', prefixes=['::/1', '2001:db8::1/128'])
        cfg.validate()

    def test_malformed_row_can_be_previewed_repaired_or_deleted(self):
        cfg, subnet = config()
        for malformed in ('bad', None, 12, []):
            subnet['pd-pools'] = [malformed]
            pd.edit_pool(cfg, subnet, pool(), 0, commit=False)
            self.assertEqual(subnet['pd-pools'], [malformed])
            with self.assertRaises(ValueError):
                pd.edit_pool(cfg, subnet, pool(**{'delegated-len': 8}), 0)
            self.assertEqual(subnet['pd-pools'], [malformed])
            pd.edit_pool(cfg, subnet, pool(), 0)
            cfg.validate()
            subnet['pd-pools'] = [malformed]
            pd.remove_pool(cfg, subnet, 0)
            self.assertEqual(subnet['pd-pools'], [])


class ReservationUniquenessTests(unittest.TestCase):
    def values(self, family, identity, resource='address'):
        if family == 4:
            return dict(client_id=identity, ip_address='192.0.2.10')
        if resource == 'prefix':
            return dict(duid=identity, prefixes=['2001:db8:100::/56'])
        return dict(duid=identity, ip_addresses=['2001:db8:1::10'])

    def test_duplicate_resources_obey_global_flag_in_every_scope(self):
        for family, resource in ((4, 'address'), (6, 'address'), (6, 'prefix')):
            for global_scope in (False, True):
                with self.subTest(family=family, resource=resource, global_scope=global_scope):
                    cfg, subnet = config(family)
                    target = cfg.dhcp if global_scope else subnet
                    first = cfg.add_reservation(target, **self.values(family, '01:aa', resource))
                    before = copy.deepcopy(cfg.root)
                    with self.assertRaises(ValueError):
                        cfg.add_reservation(target, **self.values(family, '01:bb', resource))
                    self.assertEqual(cfg.root, before)
                    cfg.dhcp['ip-reservations-unique'] = False
                    cfg.add_reservation(target, **self.values(family, '01:bb', resource))
                    cfg.validate()
                    cfg.update_reservation(target, 0, **self.values(family, '01:aa', resource))
                    self.assertIs(first, target['reservations'][0])
                    with self.assertRaises(ValueError):
                        cfg.add_reservation(target, **self.values(family, '01:aa', resource))

    def test_resource_update_is_atomic_and_self_edit_allowed(self):
        cfg, subnet = config(4)
        cfg.add_reservation(subnet, client_id='01:aa', ip_address='192.0.2.10')
        second = cfg.add_reservation(subnet, client_id='01:bb', ip_address='192.0.2.11')
        before = copy.deepcopy(second)
        with self.assertRaises(ValueError):
            cfg.update_reservation(subnet, 1, client_id='01:bb', ip_address='192.0.2.10')
        self.assertEqual(second, before)
        cfg.update_reservation(subnet, 1, client_id='01:bb', ip_address='192.0.2.11', hostname='renamed')
        self.assertEqual(second['hostname'], 'renamed')

    def test_loaded_duplicates_block_file_and_api_before_any_mutation(self):
        for family, resource in ((4, 'address'), (6, 'address'), (6, 'prefix')):
            cfg, subnet = config(family)
            cfg.dhcp['ip-reservations-unique'] = False
            cfg.add_reservation(subnet, **self.values(family, '01:aa', resource))
            cfg.add_reservation(subnet, **self.values(family, '01:bb', resource))
            cfg.dhcp.pop('ip-reservations-unique')
            project = KeaProject(cfg) if family == 4 else KeaProject(DhcpConfig.new(4), cfg)
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory, 'kea-dhcp4.conf')
                path.write_text('original')
                with self.assertRaises(ValueError):
                    project.save_dir(directory)
                self.assertEqual(path.read_text(), 'original')
                self.assertFalse(Path(directory, 'kea-dhcp6.conf').exists())
            ep = Mock(spec=Endpoint)
            with self.assertRaises(ValueError):
                ApiBackend(ep, ep).save(project)
            ep.client.assert_not_called()

    def test_changing_uniqueness_setting_checks_existing_entries(self):
        cfg, subnet = config()
        cfg.dhcp['ip-reservations-unique'] = False
        for identity in ('01:aa', '01:bb'):
            cfg.add_reservation(subnet, **self.values(6, identity))
        with self.assertRaises(ValueError):
            ns.apply_settings(cfg, cfg.dhcp, {'ip-reservations-unique': 'true'})
        self.assertIs(cfg.dhcp['ip-reservations-unique'], False)

    def test_scopes_are_independent_and_addresses_are_canonical(self):
        cfg, subnet = config()
        shared = cfg.add_shared_network('lan')
        other = cfg.add_subnet('2001:db8:1::/64', 2, shared_network=shared)
        for target in (cfg.dhcp, subnet, other):
            cfg.add_reservation(target, **self.values(6, '01:aa'))
        cfg.validate()
        with self.assertRaises(ValueError):
            cfg.add_reservation(subnet, duid='01:bb', ip_addresses=['2001:0db8:0001::10'])
        with self.assertRaises(ValueError):
            cfg.add_reservation(copy.deepcopy(subnet), **self.values(6, '01:cc'))

    def test_loaded_identifier_duplicates_rejected_even_when_resources_not_unique(self):
        cfg, subnet = config(4)
        cfg.dhcp['ip-reservations-unique'] = False
        subnet['reservations'] = [{'client-id': '01:AA'}, {'client-id': '01aa'}]
        with self.assertRaises(ValueError):
            cfg.validate()

    def test_lease_conversion_obeys_uniqueness_but_keeps_identity_checks(self):
        for family, resource in ((4, 'address'), (6, 'address'), (6, 'prefix')):
            cfg, subnet = config(family)
            cfg.dhcp['ip-reservations-unique'] = False
            cfg.add_reservation(subnet, **self.values(family, '01:aa', resource))
            record = LeaseRecord('192.0.2.10' if family == 4 else '2001:db8:100::' if resource == 'prefix' else '2001:db8:1::10',
                                 client_id='01:bb' if family == 4 else '', duid='01:bb' if family == 6 else '',
                                 subnet_id='1', expire=int(time.time()) + 300,
                                 lease_type='IA_PD' if resource == 'prefix' else '', prefix_len=56)
            self.assertIs(lease_actions.reservation_from_lease(cfg, record)[0], subnet)
            lease_actions.add_lease_reservation(cfg, subnet, self.values(family, '01:bb', resource))
            with self.assertRaises(ValueError):
                lease_actions.reservation_from_lease(cfg, record)


class ScopedSettingsReviewTests(unittest.TestCase):
    def test_defaults_are_shared_by_adaptation_and_bounds_without_materialization(self):
        for family in (4, 6):
            cfg, subnet = config(family)
            key = 'allocator' if family == 4 else 'pd-allocator'
            ns.apply_settings(cfg, subnet, {key: 'flq', 'min-valid-lifetime': '5000',
                                           'adaptive-lease-time-threshold': '.8'})
            self.assertEqual(ns.effective(subnet, [cfg.dhcp], family)['valid-lifetime'], 7200)
            self.assertNotIn('valid-lifetime', cfg.dhcp)
            self.assertNotIn('valid-lifetime', subnet)
            for target in (cfg.dhcp, subnet):
                before = copy.deepcopy(cfg.root)
                with self.assertRaises(ValueError):
                    ns.apply_settings(cfg, target, {'min-valid-lifetime': '8000'})
                self.assertEqual(cfg.root, before)

    def test_default_bounds_checked_for_loaded_configs(self):
        for family in (4, 6):
            for field, value in (('min-valid-lifetime', 8000), ('max-valid-lifetime', 6000)):
                cfg, subnet = config(family)
                cfg.dhcp[field] = value
                with self.assertRaises(ValueError):
                    cfg.validate()

    def test_inherited_lifetime_and_preferred_triplet(self):
        cfg, subnet = config()
        cfg.dhcp.update({'valid-lifetime': 10000, 'min-valid-lifetime': 100})
        ns.apply_settings(cfg, subnet, {'pd-allocator': 'flq', 'adaptive-lease-time-threshold': '.8'})
        with self.assertRaises(ValueError):
            ns.apply_settings(cfg, subnet, {'min-preferred-lifetime': '200', 'max-preferred-lifetime': '500'})
        ns.apply_settings(cfg, subnet, {'min-preferred-lifetime': '200'})
        self.assertEqual(ns.lifetime_triplet(ns.effective(subnet, [cfg.dhcp], 6), 'preferred-lifetime'), (200, 200, 200))

    def test_timer_combinations_warn_but_allow_save_and_preserve_values(self):
        for family in (4, 6):
            for t1, t2 in ((3000, 2000), (4000, 4000), (5000, 6000)):
                cfg, subnet = config(family)
                messages = ns.apply_settings(cfg, subnet, {'valid-lifetime': '4000',
                    'renew-timer': str(t1), 'rebind-timer': str(t2)})
                self.assertTrue(messages)
                self.assertEqual(subnet['renew-timer'], t1)
                with tempfile.TemporaryDirectory() as directory:
                    cfg.save(str(Path(directory, 'config.json')))
            cfg, subnet = config(family)
            self.assertEqual(ns.apply_settings(cfg, subnet, {'renew-timer': '0', 'rebind-timer': '0'}), [])

    def test_timer_warning_checks_inherited_values_and_negative_still_rejected(self):
        cfg, subnet = config(4)
        cfg.dhcp.update({'renew-timer': 1000, 'rebind-timer': 2000})
        messages = ns.apply_settings(cfg, subnet, {'valid-lifetime': '300'})
        self.assertTrue(any('192.0.2.0/24' in m for m in messages))
        self.assertNotIn('renew-timer', subnet)
        with self.assertRaises(ValueError):
            ns.apply_settings(cfg, subnet, {'renew-timer': '-1'})

    def test_interface_and_interface_id_conflict_including_inheritance(self):
        cfg, subnet = config()
        shared = cfg.add_shared_network('lan')
        child = cfg.add_subnet('2001:db8:2::/64', 2, shared_network=shared)
        for target in (subnet, shared):
            before = copy.deepcopy(cfg.root)
            with self.assertRaises(ValueError):
                ns.apply_settings(cfg, target, {'interface': 'eth0', 'interface-id': 'vlan1'})
            self.assertEqual(cfg.root, before)
        ns.apply_settings(cfg, shared, {'interface-id': 'vlan1'})
        with self.assertRaises(ValueError):
            ns.apply_settings(cfg, child, {'interface': 'eth0'})
        ns.apply_settings(cfg, child, {'interface-id': 'vlan2'})

    def test_shared_interfaces_must_agree_and_failure_is_atomic(self):
        for family in (4, 6):
            cfg, standalone = config(family)
            shared = cfg.add_shared_network('lan')
            a = cfg.add_subnet(standalone['subnet'], 2, shared_network=shared)
            b = cfg.add_subnet(standalone['subnet'], 3, shared_network=shared)
            ns.apply_settings(cfg, a, {'interface': 'eth0'})
            before = copy.deepcopy(cfg.root)
            with self.assertRaises(ValueError):
                ns.apply_settings(cfg, b, {'interface': 'eth1'})
            self.assertEqual(cfg.root, before)
            with self.assertRaises(ValueError):
                ns.apply_settings(cfg, shared, {'interface': 'eth1'})
            ns.apply_settings(cfg, shared, {'interface': 'eth0'})
            ns.apply_settings(cfg, standalone, {'interface': 'eth1'})
            cfg.validate()
