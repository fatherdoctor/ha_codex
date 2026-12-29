"""The Home Assistant URL change, after review: manifest, retired routes, attribution, privacy, and the remote host."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import yaml
from test_server import server
import remote_host

ROOT=Path(__file__).resolve().parents[1]
# What a Codex that works answers to each command of the Remote Control host; this pairing answer holds no code.
STATUS={remote_host.START:'connected',remote_host.VERSION:'running',remote_host.STOP:'stopped',remote_host.PAIR:'none'}


def sample_host(folder,run):
    """Return a Remote Control host on this folder that runs its commands with run."""
    root=Path(folder)
    return remote_host.RemoteHost(run=run,codex_home=root/'codex-home',state_path=root/'state.json',name_factory=lambda:'Sample',
        signed_in=lambda:True,workdir_factory=lambda:folder,private_socket_folder=root/'socket')


class ReviewTests(unittest.TestCase):
    # This one keeps its number on purpose: AUDITING.md cites this test by name, and that file is not part of this change.
    def test_f1_manifest_grants_the_manager_supervisor_role_and_no_wider_access(self):
        # From 0.6 the app tools install, update and restart apps, which needs the role manager (never admin).
        config=yaml.safe_load((ROOT/'config.yaml').read_text())
        self.assertIs(config.get('hassio_api'),True);self.assertEqual(config.get('hassio_role'),'manager')
        for key in ('host_network','docker_api','full_access','host_pid','privileged','auth_api'):
            with self.subTest(key=key):self.assertNotIn(key,config)

    def test_the_routes_and_the_status_field_of_a_blocked_address_are_gone(self):
        value='x'*40
        quiet={name:Mock(return_value={}) for name in ('codex_login_status','auth_status_payload','usage_status_payload',
            'integration_status','remote_control_summary','refresh_usage_status_async')}
        with patch.multiple(server,api_token=lambda:value,read_options=lambda:dict(server.DEFAULT_OPTIONS),**quiet), \
             patch.object(server.account_access,'snapshot',return_value={}),patch.dict(server.tasks,clear=True):
            client=server.app.test_client()
            by_worker={'headers':{'Authorization':f'Bearer {value}'}}
            on_page={'headers':{'X-Ingress-Path':'/api/hassio_ingress/test'},
                'environ_overrides':{'REMOTE_ADDR':server.INGRESS_PROXY_IP}}
            for caller,sign_in in (('worker',by_worker),('page',on_page)):
                for method,path,code in (('GET','/core-access',404),('POST','/core-access/restore',404),('GET','/status',200)):
                    with self.subTest(caller=caller,path=path):
                        answer=client.open(path,method=method,**sign_in)
                        self.assertEqual(answer.status_code,code)
                        if code==200:
                            self.assertIs(answer.get_json()['ok'],True);self.assertNotIn('core_access',answer.get_json())

    def test_the_reference_gives_the_supervisor_route_and_not_the_old_url_rules(self):
        """From 0.7 Codex always goes through the Supervisor, so the old HA_URL paragraphs are gone from the docs."""
        docs=(ROOT.parent/'docs/app-reference.md').read_text()
        for old in ('From **0.1.68**','From **0.1.81.2**'):
            with self.subTest(old=old):self.assertNotIn(old,docs)
        with patch.dict(os.environ,{'SUPERVISOR_TOKEN':'x'*40}):env=server.codex_env()
        self.assertEqual(env['HA_TOKEN'],env['SUPERVISOR_TOKEN'])
        paragraph=next(x for x in docs.split('\n\n') if x.startswith('Codex uses the Home Assistant MCP server first.'))
        for fact in (f"`HA_URL` to `{env['HA_URL']}`",'`SUPERVISOR_TOKEN`','`HA_TOKEN` and `ha_url` options have\nno effect'):
            with self.subTest(fact=fact):self.assertIn(fact,paragraph)
        # The long option description moved to DOCS.md above; the label stays as upstream had it.
        self.assertEqual(yaml.safe_load((ROOT/'translations/en.yaml').read_text())['configuration']['ha_url']['name'],'Home Assistant API URL')

    def test_no_command_of_the_remote_host_runs_under_its_lock(self):
        # The page reads the state under this lock, so a slow command must never hold it.
        ran={}
        def run(arguments,**_options):
            ran[tuple(arguments)]=host.lock._is_owned()
            return 0,json.dumps({'status':STATUS[tuple(arguments)]})
        with tempfile.TemporaryDirectory() as tmp, patch.object(remote_host.threading, 'Thread'), \
                patch.dict(os.environ, {"ADDON_VERSION": "0.6.0-beta.1"}):
            host=sample_host(tmp,run)
            host.start();host._start(host.starting)  # The start's own thread is replaced, so its work runs here.
            self.assertEqual(host.snapshot()['state'],'ready')
            self.assertTrue(host.check());host.pair();host.stop()
        self.assertEqual(ran,dict.fromkeys(STATUS,False))

    def test_ssl_override_preserves_certificate_verification_guidance(self):
        docs=(ROOT.parent/'docs/app-reference.md').read_text()
        self.assertIn('certificate hostname',docs);self.assertIn('Never disable TLS verification',docs)

    def test_design_note_has_no_private_mail_filename(self):
        design=(ROOT.parent/'docs/design/core-address.md').read_text()
        self.assertNotRegex(design,r'\b\d{4}-\d{2}-\d{2}-\d{4}-[a-z0-9-]+\.md\b')


class RemoteHostStopTests(unittest.TestCase):
    def test_a_stop_during_the_first_step_of_a_start_never_starts_the_remote_host(self):
        ran=[];asked=threading.Event()
        def run(arguments,*,cancelled,**_options):
            ran.append(tuple(arguments))
            if len(ran)==1:  # The start is still at its first step, before the host's own start command.
                stopper.start();asked.set();cancelled.wait(10)
            return 0,json.dumps({'status':STATUS[tuple(arguments)]})
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ADDON_VERSION": "0.6.0-beta.1"}):
            host=sample_host(tmp,run);stopper=threading.Thread(target=host.stop,daemon=True)
            host.start()
            self.assertTrue(asked.wait(10));stopper.join(20)
            self.assertFalse(stopper.is_alive())
            self.assertEqual(ran,[remote_host.STOP,remote_host.STOP])
            self.assertEqual((host.snapshot()['state'],host.enabled()),('off',False))
