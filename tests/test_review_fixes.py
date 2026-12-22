import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from kea_manager.model import DhcpConfig, KeaProject, ha
from kea_manager.model.backend import ApiBackend
from kea_manager.util import jsonc, ctrlsocket

class ReviewFixes(unittest.TestCase):
    def test_stage_failure_preserves_original(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'config';p.write_text('original')
            with patch('os.fsync', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):jsonc.dump({'new':True},str(p))
            self.assertEqual(p.read_text(),'original')
            self.assertEqual(list(Path(d).iterdir()),[p])

    def test_second_replace_failure_rolls_back_and_keeps_model_paths(self):
        with tempfile.TemporaryDirectory() as d:
            a=Path(d)/'kea-dhcp4.conf';b=Path(d)/'kea-dhcp6.conf'
            a.write_text('old4');b.write_text('old6');a.chmod(0o640)
            project=KeaProject(DhcpConfig.new(4),DhcpConfig.new(6))
            replace=os.replace;calls=[]
            def fail_second(src,dst):
                calls.append(dst)
                if len(calls)==2:raise OSError('second replace failed')
                replace(src,dst)
            with patch('os.replace',side_effect=fail_second):
                with self.assertRaises(OSError):project.save_dir(d)
            self.assertEqual(a.read_text(),'old4');self.assertEqual(b.read_text(),'old6')
            self.assertEqual(a.stat().st_mode&0o777,0o640)
            self.assertIsNone(project.dhcp4.path)
            self.assertEqual(len(list(Path(d).iterdir())),2)

    def test_success_preserves_mode_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            target=Path(d)/'real';target.write_text('old');target.chmod(0o640)
            link=Path(d)/'link';link.symlink_to(target)
            jsonc.dump({'new':True},str(link))
            self.assertTrue(link.is_symlink());self.assertEqual(jsonc.load(str(target)),{'new':True})
            self.assertEqual(target.stat().st_mode&0o777,0o640)

    def test_rollback_failure_keeps_backup(self):
        with tempfile.TemporaryDirectory() as d:
            a=Path(d)/'a';b=Path(d)/'b';a.write_text('old-a');b.write_text('old-b')
            replace=os.replace;calls=[]
            def fail(src,dst):
                calls.append(dst)
                if len(calls)>1:raise OSError('failure')
                replace(src,dst)
            with patch('os.replace',side_effect=fail):
                with self.assertRaisesRegex(OSError,'backup:'):
                    jsonc.dump_many([({},str(a)),({},str(b))])
            self.assertTrue(any(p.read_text()=='old-a' for p in Path(d).glob('.kea-manager-*')))

    def test_tls_validation_at_file_and_api_save(self):
        project=KeaProject(DhcpConfig.new(4))
        group=ha.enable_ha(project.dhcp4.dhcp)
        group.update({'this-server-name':'s1','mode':'hot-standby','peers':[
            {'name':'s1','role':'primary','url':'https://192.0.2.1/'},
            {'name':'s2','role':'standby','url':'https://192.0.2.2/'}]})
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError,'trust-anchor'):project.save_dir(d)
            self.assertEqual(list(Path(d).iterdir()),[])
        ep=Mock()
        with self.assertRaises(ValueError):ApiBackend(ep).save(project)
        ep.client.assert_not_called()
        group.update(dict.fromkeys(ha.TLS_KEYS,'/remote/file'))
        self.assertTrue(ha.validate_ha(group)[0])
        group['peers'][1]['key-file']=''
        self.assertFalse(ha.validate_ha(group)[0])

    def test_url_validation(self):
        for value in ('http://','https://host:abc','http://host:65536','http://host:0',
                      'http://host:', 'http://2001:db8::1/', 'http://[bad]/',
                      'http://bad host/', 'http://user:secret@host/', 'http://999.2.3.4/'):
            with self.subTest(value=value):self.assertFalse(ha.validate_url(value)[0])
        for value in ('http://kea.example:8000/', 'https://[2001:db8::1]:8000/',
                      'https://192.0.2.1/', 'https://kea-server/'):
            with self.subTest(value=value):self.assertTrue(ha.validate_url(value)[0])

    def test_no_v6_fallback(self):
        ep4,ep6=Mock(),Mock()
        with self.assertRaises(ctrlsocket.ControlSocketError):ApiBackend(ep4).lease_client(6)
        ep4.client.assert_not_called()
        ApiBackend(ep4,ep6).lease_client(6);ep6.client.assert_called_once()
