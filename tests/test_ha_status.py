import copy
import unittest
from unittest.mock import Mock
from kea_manager import i18n
from kea_manager.model.ha_status import parse_status, read_status


def config():
    return {'mode': 'hot-standby', 'this-server-name': 'one', 'peers': [
        {'name': 'one', 'role': 'primary', 'url': 'https://one:8000/'},
        {'name': 'two', 'role': 'standby', 'url': 'https://two:8000/'},
        {'name': 'backup', 'role': 'backup', 'url': 'https://backup:8000/'}]}


def response():
    return {'result': 0, 'arguments': {'high-availability': [{
        'ha-mode': 'hot-standby', 'ha-servers': {
            'local': {'server-name': 'one', 'role': 'primary', 'state': 'hot-standby'},
            'remote': {'server-name': 'two', 'role': 'standby', 'last-state': 'hot-standby',
                       'in-touch': True, 'communication-interrupted': False, 'age': 3}}}]}}


def client_for(family=4):
    client = Mock()
    def command(name):
        if name == 'config-get':
            return {'result': 0, 'arguments': {'Dhcp'+str(family): {'hooks-libraries': [
                {'library': '/usr/lib64/kea/hooks/libdhcp_ha.so',
                 'parameters': {'high-availability': [config()]}}]}}}
        if name == 'status-get':
            return response()
        raise AssertionError('Unexpected command: '+name)
    client.send_command.side_effect = command
    return client


class TestHaStatus(unittest.TestCase):
    def setUp(self):
        i18n.install('ru')

    def test_current_and_historical_states(self):
        result = parse_status(response(), config())
        self.assertTrue(result['one'].online)
        self.assertFalse(result['one'].historical)
        self.assertTrue(result['two'].online)
        self.assertTrue(result['two'].historical)
        self.assertEqual(result['two'].age, 3)
        self.assertNotIn('backup', result)

    def test_prior_contact_does_not_mask_current_interruption(self):
        value = response()
        remote = value['arguments']['high-availability'][0]['ha-servers']['remote']
        remote['communication-interrupted'] = True
        self.assertFalse(parse_status(value, config())['two'].online)
        del remote['communication-interrupted']
        self.assertIsNone(parse_status(value, config())['two'].online)
        remote['communication-interrupted'] = False
        remote['in-touch'] = False
        status = parse_status(value, config())['two']
        self.assertIsNone(status.online)
        self.assertEqual(status.state, '')
        self.assertIsNone(status.age)

    def test_passive_backup_has_no_remote_status(self):
        cfg, value = config(), response()
        cfg['mode'] = value['arguments']['high-availability'][0]['ha-mode'] = 'passive-backup'
        del value['arguments']['high-availability'][0]['ha-servers']['remote']
        self.assertEqual(set(parse_status(value, cfg)), {'one'})

    def test_different_relationship_and_ambiguous_response_rejected(self):
        for kind in ('wrong-name', 'duplicate', 'missing'):
            value = response()
            relations = value['arguments']['high-availability']
            if kind == 'wrong-name':
                relations[0]['ha-servers']['local']['server-name'] = 'other'
            elif kind == 'duplicate':
                relations.append(copy.deepcopy(relations[0]))
            else:
                relations.clear()
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                parse_status(value, config())

    def test_bad_roles_and_untyped_flags_never_turn_green(self):
        value = response()
        remote = value['arguments']['high-availability'][0]['ha-servers']['remote']
        remote.update({'in-touch': 'true', 'communication-interrupted': 'false'})
        self.assertIsNone(parse_status(value, config())['two'].online)
        remote['role'] = 'primary'
        self.assertNotIn('two', parse_status(value, config()))

    def test_read_both_families_is_readonly(self):
        for family in (4, 6):
            client, cfg = client_for(family), config()
            before = copy.deepcopy(cfg)
            self.assertTrue(read_status(client, family, cfg)['one'].online)
            self.assertEqual([c.args[0] for c in client.send_command.call_args_list], ['config-get', 'status-get'])
            self.assertEqual(cfg, before)

    def test_edited_url_is_not_labeled_as_running_peer(self):
        client, cfg = client_for(), config()
        cfg['peers'][1]['url'] = 'https://different:8000/'
        with self.assertRaises(ValueError):
            read_status(client, 4, cfg)
        self.assertEqual(client.send_command.call_count, 1)

    def test_cancel_between_requests(self):
        client = client_for()
        read_status(client, 4, config(), cancelled=lambda: client.send_command.call_count > 0)
        self.assertEqual(client.send_command.call_count, 1)
