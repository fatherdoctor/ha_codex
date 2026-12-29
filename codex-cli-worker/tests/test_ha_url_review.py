"""The Home Assistant URL change, after review: manifest, transport, attribution, privacy, and the call's own checks."""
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
import ha_call
import relay_reads
import remote_host
from chat_stores import chat_store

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

    def test_credential_substrings_and_password_mode_are_never_returned(self):
        # Every caller asks PRIVATE about the part of the entity id after the domain (ha_call.py, name_match.py and
        # verification.py each split on the first dot), so the test asks it the same way.
        for suffix in ('alarm_passcode','garage_codes','door_pincode','router_apikey','router_api_key','entry_otp','wifi_pw','secret_value','token_value'):
            with self.subTest(suffix=suffix):
                self.assertTrue(relay_reads.PRIVATE.search(('input_text.'+suffix).split('.', 1)[1]))
        self.assertIsNone(relay_reads.PRIVATE.search('safe_label'))
        row={'entity_id':'input_text.sample','state':'synthetic-private-value','attributes':{'mode':'password'}}
        self.assertTrue(relay_reads.password_state(row))
        # A text entity with no attributes at all may be a password one, and its state is never returned.
        self.assertTrue(relay_reads.password_state({'entity_id':'text.sample','state':'synthetic'}))
        self.assertFalse(relay_reads.password_state({'entity_id':'input_text.sample','state':'synthetic','attributes':{'mode':'text'}}))
        self.assertFalse(relay_reads.password_state({'entity_id':'light.sample','state':'synthetic'}))

    def test_transient_discovery_is_retried_for_this_launch(self):
        fetch=Mock(side_effect=[OSError('synthetic timeout'),{'result':'ok','data':{'port':80,'ssl':False}}])
        value=core_address.CoreAddress().refresh({},'synthetic',fetch)
        self.assertEqual(value['url'],'http://homeassistant:80');self.assertEqual(fetch.call_count,2)

    def test_each_relay_launch_reads_the_address_again(self):
        # A launch that found no address does not settle for it: the next launch reads Supervisor again.
        address=core_address.CoreAddress();probe=Mock(return_value=False)
        reads=Mock(side_effect=[ValueError('synthetic'),ValueError('synthetic'),{'result':'ok','data':{'port':8123,'ssl':False}}])
        with patch.object(server,'core_address',address),patch.object(server,'read_options',return_value={**server.DEFAULT_OPTIONS,'HA_TOKEN':''}), \
             patch.object(server,'ha_token',return_value='synthetic'),patch.object(core_address,'get_json',reads), \
             patch.object(server,'probe_core',probe,create=True),patch.object(server,'check_core_access'), \
             patch.object(server.time,'sleep'):
            server.relay_env()
            self.assertIsNone(address.value['url'],'An unavailable reading is not replaced by a default port.')
            self.assertEqual([c.args for c in probe.call_args_list],[(8123,),(80,)])
            server.relay_env()
        self.assertEqual(reads.call_count,3)
        self.assertEqual(address.value['url'],'http://homeassistant:8123')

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

    def test_a_relay_launch_gets_the_workers_own_environment_and_no_tool_socket(self):
        # The relay runs Codex as the chats do, out of the worker's own environment. The call socket of the old
        # Remote Control is gone, so no launch carries one, whatever a parent process set.
        with patch.object(server,'read_options',return_value={**server.DEFAULT_OPTIONS,'HA_TOKEN':''}), \
             patch.object(server,'ha_token',return_value='synthetic-supervisor'), \
             patch.object(core_address,'get_json',return_value={'result':'ok','data':{'port':80,'ssl':False}}), \
             patch.object(server,'check_core_access'), \
             patch.dict(os.environ,{'CODEX_MARK':'invented','HA_CALL_SOCKET':'inherited','HA_RELAY_SOCKET':'inherited','SUPERVISOR_TOKEN':'inherited'}):
            env=server.relay_env()
        self.assertEqual((env['CODEX_HOME'],env['HOME']),(str(server.CODEX_HOME),str(server.DATA_ROOT)))
        self.assertEqual(env['CODEX_MARK'],'invented')  # the worker's own environment, not a bare dict
        self.assertEqual((env['SUPERVISOR_TOKEN'],env['HA_URL']),('inherited','http://supervisor/core'))
        for name in ('HA_CALL_SOCKET','HA_RELAY_SOCKET'):
            self.assertNotIn(name,env)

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

    def test_a_listing_under_the_cap_comes_back_whole(self):
        # A listing of about three megabytes fits under the cap, so every row of it comes back.
        row='{"entity_id":"light.sample","state":"on"}'
        listing=('['+','.join([row]*75000)+']').encode()
        self.assertGreater(len(listing),3*1024*1024)
        _,_,session=response(listing)
        with patch.object(core_address.requests,'Session',return_value=session):
            self.assertEqual(len(relay_reads.fetch_states('/states','synthetic')),75000)

    def test_above_sixteen_megabytes_has_clear_error(self):
        # The reply is past the cap; the error names the cap only and carries none of Core's bytes.
        body=b'invented-state-bytes'
        _,_,session=response(body*((16*1024*1024)//len(body)+1))
        with patch.object(core_address.requests,'Session',return_value=session),self.assertRaises(relay_reads.StateResponseTooLarge) as raised:
            relay_reads.fetch_states('/states','synthetic')
        self.assertEqual(str(raised.exception),'Core state response exceeds 16 MiB. Request a single entity instead.')
        self.assertNotIn('invented-state-bytes',str(raised.exception))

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


class CallCheckTests(unittest.TestCase):
    """The chat call's own cancellation check, which is the only one it holds now.

    The app's socket and RelayCall are gone (0.6). tests/test_readback_truth.py holds the readback wait itself, and
    this card does not name it, so the check that ends that wait is characterized here.
    """

    def test_only_the_exchanges_own_cancellation_ends_the_wait(self):
        store=chat_store({'canceled':{'status':'running','cancellation_requested':True},'open':{'status':'running'},
                          'remote-control':{'status':'running','cancellation_requested':True}})
        calls=ha_call.HomeAssistantCall(store,lambda:'synthetic')
        self.assertTrue(calls.canceled('canceled'))
        # Another chat's cancellation says nothing about this exchange, and neither does an id the store does not hold.
        self.assertFalse(calls.canceled('open'));self.assertFalse(calls.canceled('a chat that never ran'))
        # The name the app's calls used to hold under is an ordinary chat id now, checked like any other.
        self.assertTrue(calls.canceled('remote-control'))
        # No exchange of its own, so the store is not asked at all; it would answer False for such an id anyway.
        asked=Mock()
        with patch.object(store,'cancellation_requested',asked):
            self.assertFalse(calls.canceled(None))
        asked.assert_not_called()
