"""Offline integration tests. All provider, container, cron, TLS and DNS I/O is isolated."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

if os.name == 'nt':
    sys.modules['fcntl'] = Mock(LOCK_EX=2, LOCK_NB=4)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import domain_panel as panel
import domain_tls as tls


class DomainPanelTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        root = self.root = Path(enter(tempfile.TemporaryDirectory()))
        state = root / 'ssl'
        enter(redirect_stdout(io.StringIO()))
        enter(patch.multiple(tls, ROOT=root, STATE=state, TOKEN=state/'secrets/cloudflare.ini',
                             CONF=state/'domain.json', CRON=root/'cron'))
        enter(patch.object(panel, 'HISTORY', state/'preflight.json'))
        if os.name == 'nt':
            enter(patch.object(os, 'fchmod', create=True))
        enter(patch.object(tls.shutil, 'which', return_value='/mock/tool'))
        enter(patch.object(tls, 'compose', return_value=['docker', 'compose']))
        self.commands = enter(patch.object(tls.subprocess, 'run',
                                          return_value=Mock(returncode=0, stdout=b'')))
        enter(patch.object(tls, '_quiet', return_value=0))
        self.info = dict(State=dict(Running=True), HostConfig=dict(PortBindings={'8443/tcp': [{}]}))
        enter(patch.object(tls, 'node_info', return_value=self.info))
        enter(patch.object(tls.socket, 'gethostbyname_ex', return_value=('', [], ['8.8.8.8'])))
        enter(patch.object(tls, 'validate', return_value='d'*64))
        enter(patch.object(tls, 'probe', return_value='d'*64))
        # Keep the real version file writes. Windows may require elevated
        # privileges to create the symlinks used by the Linux deployment.
        if os.name == 'nt':
            self.links = enter(patch.object(tls, 'link'))
            enter(patch.object(tls, 'schedule'))
        self.live = state/'config/live/sg.example.com'
        self.live.mkdir(parents=True)
        (self.live/'fullchain.pem').write_bytes(b'test-certificate')
        (self.live/'privkey.pem').write_bytes(b'test-key')
        self.data = dict(domain='sg.example.com', ip='8.8.8.8', port=8443,
                         token='test-only-secret-1234567', email='ops@example.com')
        self.rows, self.writes = [], []
        enter(patch.object(tls, 'request', self.cloudflare))

    def cloudflare(self, host, path, token, body=None, method='GET'):
        self.assertEqual(host, 'api.cloudflare.com')
        self.assertEqual(token, self.data['token'])
        if '?name=' in path and 'dns_records' not in path:
            return [dict(id='zone', status='active')] if path.endswith('=example.com') else []
        if method != 'GET':
            self.writes.append(method)
            self.rows = [dict(body, id='record')]
        return self.rows

    def preview(self):
        replies = []
        panel.handle(dict(self.data, operation='preview'), replies.append)
        self.assertEqual(self.writes, [])
        self.assertNotIn(self.data['token'], json.dumps(replies))
        return replies[0]['plan']

    def start(self, plan, confirmation=''):
        def ack(reply):
            self.assertEqual(reply['tasks'][0]['state'], 'running')
            self.assertFalse(self.writes)
            self.assertNotIn(self.data['token'], json.dumps(reply))
        panel.handle(dict(self.data, operation='start', digest=plan['digest'], confirmed=True,
                          confirmation=confirmation), ack)
        history = panel.HISTORY.read_text()
        self.assertNotIn(self.data['token'], history)
        self.assertNotIn(self.data['email'], history)
        return panel.history()[0]

    def test_full_run(self):
        task = self.start(self.preview())
        self.assertEqual(task['state'], 'success', task)
        self.assertEqual(list(task['done']), ['environment', 'dns', 'resolve', 'issue',
                                              'schedule', 'deploy', 'verify', 'dryRun'])
        self.assertEqual(self.writes, ['POST'])
        self.assertIn(self.data['token'], tls.TOKEN.read_text())
        self.assertEqual(tls.load_config()['email'], self.data['email'])
        self.assertNotIn(self.data['token'], str(self.commands.call_args_list))
        self.assertIn('--dry-run', str(self.commands.call_args_list))
        cert = self.root/'cert'
        version = cert/'sg.example.com/versions'/('d'*64)
        self.assertEqual((version/'fullchain.pem').read_bytes(), b'test-certificate')
        self.assertEqual((version/'privkey.pem').read_bytes(), b'test-key')
        if os.name == 'nt':
            self.links.assert_any_call(cert/'sg.example.com/current', 'versions/'+('d'*64))
            self.links.assert_any_call(cert/'current', 'sg.example.com/current')
        if os.name != 'nt':
            self.assertEqual((cert/'current/fullchain.pem').read_bytes(), b'test-certificate')
            self.assertEqual((cert/'current/privkey.pem').read_bytes(), b'test-key')
            self.assertIn('--renew', tls.CRON.read_text())

    def test_fixed_path_never_overwrites_an_existing_directory(self):
        occupied = self.root/'cert/current'
        occupied.mkdir(parents=True)
        (occupied/'fullchain.pem').write_bytes(b'other-certificate')
        task = self.start(self.preview())
        self.assertEqual((task['state'], task['step']), ('failed', 'deploy'))
        self.assertEqual((occupied/'fullchain.pem').read_bytes(), b'other-certificate')

    def test_renewal_updates_the_version_without_replacing_the_fixed_link(self):
        self.start(self.preview())
        cert = self.root/'cert'
        stable = cert/'current'
        domain_current = cert/'sg.example.com/current'
        if os.name == 'nt':
            self.links.reset_mock()
        for path, data in [('fullchain.pem', b'renewed-certificate'), ('privkey.pem', b'renewed-key')]:
            (self.live/path).write_bytes(data)
        # Model the already-published links where Windows cannot create them.
        links = {stable: 'sg.example.com/current', domain_current: 'versions/'+('d'*64)}
        with ExitStack() as verify:
            if os.name == 'nt':
                verify.enter_context(patch.object(Path, 'is_symlink', autospec=True,
                                                  side_effect=lambda path: path in links))
                verify.enter_context(patch.object(tls.os, 'readlink', side_effect=links.__getitem__))
            verify.enter_context(patch.object(tls, 'validate', return_value='e'*64))
            verify.enter_context(patch.object(tls, 'probe', return_value='e'*64))
            self.assertEqual(tls.execute('--renew', tls.load_config()), (True, ''))
        if os.name == 'nt':
            self.assertNotIn(stable, [call.args[0] for call in self.links.call_args_list])
            self.links.assert_any_call(domain_current, 'versions/'+('e'*64))
            stable = cert/'sg.example.com/versions'/('e'*64)
        self.assertEqual((stable/'fullchain.pem').read_bytes(), b'renewed-certificate')
        self.assertEqual((stable/'privkey.pem').read_bytes(), b'renewed-key')

    def test_unverified_port_completes_with_notice(self):
        self.info['State']['Running'] = False
        task = self.start(self.preview())
        self.assertEqual(task['state'], 'success', task)
        self.assertIn('verify', task['done'])
        self.assertIn('dryRun', task['done'])
        self.assertFalse(task['skipped'])
        self.assertIn('安全组', task['error'])
        self.assertIn('8443', task['error'])

    def test_snapshot_changed_or_overwrite_unconfirmed(self):
        plan = self.preview()
        self.rows = [dict(id='record', type='A', content='8.8.8.8', proxied=True)]
        self.assertIn('变化', self.start(plan)['error'])
        plan = self.preview()
        self.assertTrue(plan['overwrite'])
        self.assertEqual(self.start(plan)['state'], 'failed')
        self.assertFalse(self.writes)
        self.assertEqual(self.start(plan, self.data['domain'])['state'], 'success')
        self.assertEqual(self.writes, ['PATCH'])

    def test_invalid_input_and_cname(self):
        for key, value in [('port', True), ('port', 65536), ('ip', '10.1.1.1'),
                           ('domain', 'example.com'), ('email', '-bad@x'), ('token', 'short')]:
            with self.assertRaises(tls.SetupError):
                panel.validate(dict(self.data, **{key: value}), {})
        with self.assertRaises(tls.SetupError):
            panel.validate(self.data, {'domain': 'other.example.com'})
        self.rows = [dict(type='CNAME')]
        with self.assertRaises(tls.SetupError):
            self.preview()
        self.assertFalse(self.writes)

    def test_reject_missing_consent_and_busy_worker(self):
        with self.assertRaises(tls.SetupError):
            panel.handle(dict(self.data, operation='start', confirmed=False), Mock())
        with patch.object(tls, 'state_lock', side_effect=BlockingIOError()):
            with self.assertRaises(BlockingIOError):
                self.preview()
        self.assertFalse(self.writes)

    def test_recovery_and_secret_redaction(self):
        plan = self.preview()
        with patch.object(tls, 'certbot', side_effect=subprocess.CalledProcessError(2, self.data['token'])):
            task = self.start(plan)
        self.assertEqual((task['state'], task['step']), ('failed', 'issue'))
        task['state'] = 'running'
        panel.save([task])
        with patch.object(tls, 'state_lock', side_effect=BlockingIOError()):
            self.assertEqual(panel.history()[0]['state'], 'running')
        self.assertEqual(panel.history()[0]['state'], 'failed')


if __name__ == '__main__':
    unittest.main()
