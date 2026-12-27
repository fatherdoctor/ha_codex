"""The Home Assistant URL change, after review: manifest, transport, attribution, privacy, and the remote host."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import yaml
from test_server import server
import core_address
import remote_host

ROOT=Path(__file__).resolve().parents[1]
# What a Codex that works answers to each command of the Remote Control host; this pairing answer holds no code.
STATUS={remote_host.START:'connected',remote_host.VERSION:'running',remote_host.STOP:'stopped',remote_host.PAIR:'none'}


def sample_host(folder,run):
    """Return a Remote Control host on this folder that runs its commands with run."""
    root=Path(folder)
    return remote_host.RemoteHost(run=run,codex_home=root/'codex-home',state_path=root/'state.json',name_factory=lambda:'Sample',
        signed_in=lambda:True,workdir_factory=lambda:folder,private_socket_folder=root/'socket')


def response(data):
    value=Mock();value.status_code=200;value.iter_content.return_value=[data]
    value.__enter__=Mock(return_value=value);value.__exit__=Mock(return_value=False)
    client=Mock();client.get.return_value=value
    session=Mock();session.__enter__=Mock(return_value=client);session.__exit__=Mock(return_value=False)
    return value,client,session


class ReviewTests(unittest.TestCase):
    # This one keeps its number on purpose: AUDITING.md cites this test by name, and that file is not part of this change.
    def test_f1_manifest_grants_the_manager_supervisor_role_and_no_wider_access(self):
        # From 0.6 the app tools install, update and restart apps, which needs the role manager (never admin).
        config=yaml.safe_load((ROOT/'config.yaml').read_text())
        self.assertIs(config.get('hassio_api'),True);self.assertEqual(config.get('hassio_role'),'manager')
        for key in ('host_network','docker_api','full_access','host_pid','privileged','auth_api'):
            with self.subTest(key=key):self.assertNotIn(key,config)

    def test_failed_supervisor_tries_fixed_core_ports_without_token(self):
        address=core_address.CoreAddress();probe=Mock(side_effect=[False,True])
        with patch.object(server,'core_address',address),patch.object(server,'ha_token',return_value='synthetic'), \
             patch.object(core_address,'get_json',side_effect=ValueError('synthetic 403')), \
             patch.object(server,'probe_core',probe,create=True),patch.object(server,'check_core_access'), \
             patch.object(server.time,'sleep'):
            value=server.refresh_core_address({})
        self.assertEqual(value['url'],'http://homeassistant:80')
        self.assertEqual([c.args for c in probe.call_args_list],[(8123,),(80,)])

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

    def test_transient_discovery_is_retried_for_this_launch(self):
        fetch=Mock(side_effect=[OSError('synthetic timeout'),{'result':'ok','data':{'port':80,'ssl':False}}])
        value=core_address.CoreAddress().refresh({},'synthetic',fetch)
        self.assertEqual(value['url'],'http://homeassistant:80');self.assertEqual(fetch.call_count,2)

    def test_no_command_of_the_remote_host_runs_under_its_lock(self):
        # The page reads the state under this lock, so a slow command must never hold it.
        ran={}
        def run(arguments,**_options):
            ran[tuple(arguments)]=host.lock._is_owned()
            return 0,json.dumps({'status':STATUS[tuple(arguments)]})
        with tempfile.TemporaryDirectory() as tmp,patch.object(remote_host.threading,'Thread'):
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


class TransportEdges(unittest.TestCase):
    def test_probe_is_bounded_fixed_and_never_sends_supervisor_credential(self):
        for port in (8123,80):
            _,client,session=response(b'{"name":"Home Assistant"}')
            with self.subTest(port=port),patch.object(core_address.requests,'Session',return_value=session):
                self.assertTrue(core_address.probe_core(port))
                self.assertIs(client.trust_env,False)
                client.get.assert_called_once_with(f'http://homeassistant:{port}/manifest.json',headers={},
                    timeout=(1,2),allow_redirects=False,stream=True)

    def test_probe_accepts_only_the_core_manifest_or_the_ban_answer(self):
        manifest=b'{"name":"Home Assistant","short_name":"Home Assistant"}'
        # Valid JSON with the right name, so only the size limit can refuse the longer one.
        at_limit=manifest+b' '*(65536-len(manifest))
        for label,code,body,accepted in (
                ('manifest',200,manifest,True),
                ('ban answer',403,b'403: Forbidden',True),
                ('65536 bytes',200,at_limit,True),
                ('65537 bytes',200,at_limit+b' ',False),
                ('another name',200,b'{"name":"Another app"}',False),
                ('no name',200,b'{"message":"API running."}',False),
                ('list',200,b'["Home Assistant"]',False),
                ('not JSON',200,b'<html>Home Assistant</html>',False),
                ('sign-in needed',401,b'401: Unauthorized',False),
                ('redirect',302,manifest,False),
                ('not found',404,manifest,False),
                ('other 403 text',403,b'Forbidden',False),
                ('403 with a manifest',403,manifest,False),
                ('200 with the ban text',200,b'403: Forbidden',False)):
            raw,_,session=response(body);raw.status_code=code
            with self.subTest(label),patch.object(core_address.requests,'Session',return_value=session):
                self.assertIs(core_address.probe_core(8123),accepted)

    def test_probe_that_cannot_connect_is_refused(self):
        _,client,session=response(b'');client.get.side_effect=core_address.requests.ConnectionError('synthetic')
        with patch.object(core_address.requests,'Session',return_value=session):
            self.assertIs(core_address.probe_core(8123),False)

    def test_fallback_order_and_both_failed_probes_stay_unavailable(self):
        for failure in (ValueError('403'),TimeoutError(),ValueError('JSON')):
            probe=Mock(return_value=False)
            result=core_address.CoreAddress().refresh({},'synthetic',Mock(side_effect=failure),probe=probe)
            self.assertIsNone(result['url']);self.assertEqual([c.args for c in probe.call_args_list],[(8123,),(80,)])
        probe=Mock(return_value=True)
        result=core_address.CoreAddress().refresh({},'synthetic',Mock(side_effect=ValueError()),probe=probe)
        self.assertEqual(result['url'],'http://homeassistant:8123');probe.assert_called_once_with(8123)

    def test_a_stop_during_the_first_step_of_a_start_never_starts_the_remote_host(self):
        ran=[];asked=threading.Event()
        def run(arguments,*,cancelled,**_options):
            ran.append(tuple(arguments))
            if len(ran)==1:  # The start is still at its first step, before the host's own start command.
                stopper.start();asked.set();cancelled.wait(10)
            return 0,json.dumps({'status':STATUS[tuple(arguments)]})
        with tempfile.TemporaryDirectory() as tmp:
            host=sample_host(tmp,run);stopper=threading.Thread(target=host.stop,daemon=True)
            host.start()
            self.assertTrue(asked.wait(10));stopper.join(20)
            self.assertFalse(stopper.is_alive())
            self.assertEqual(ran,[remote_host.STOP,remote_host.STOP])
            self.assertEqual((host.snapshot()['state'],host.enabled()),('off',False))
