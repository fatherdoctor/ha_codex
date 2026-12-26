#!/usr/bin/env python3
"""Pinned HAOS parser check and disposable-runner loaded-policy regression.

Copyright 2026 The Backshop. No account, HA request, pairing or private data.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request

VERSION = '3.1.7'
SHA256 = '64494bd99fa6547a9cbdb4fc6bc732451a02dd19e6eb70eab977b239632151eb'
URL = 'https://gitlab.com/apparmor/apparmor/-/archive/v3.1.7/apparmor-v3.1.7.tar.gz'
NAMES = ('local_codex_cli_worker', 'f3c0ffee_codex_cli_worker')
TOOL = '///opt/codex-sandbox/bwrap.real'
BINDIR = Path('/opt/codex-sandbox')


def run(command, **kwargs):
    result = subprocess.run(command, capture_output=True, text=True, timeout=90, **kwargs)
    if result.returncode:
        raise AssertionError('Candidate check failed: ' + result.stderr[-3000:])
    return result.stdout


def label():
    try:
        return Path('/proc/self/attr/apparmor/current').read_text().strip()
    except FileNotFoundError:
        return Path('/proc/self/attr/current').read_text().strip()


def nnp():
    return dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)['NoNewPrivs'].strip()


def build(stage, worker):
    stage.mkdir(parents=True, exist_ok=True)
    archive = stage / 'apparmor-v3.1.7.tar.gz'
    if not archive.exists():
        with urllib.request.urlopen(URL, timeout=40) as response:
            archive.write_bytes(response.read())
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == SHA256, 'HAOS source checksum mismatch'
    with tarfile.open(archive) as source:
        source.extractall(stage, filter='data')
    run(['make', '-C', str(stage / 'apparmor-v3.1.7/parser'), '-j2', 'USE_SYSTEM=1', 'DISTRO=unknown', 'POD2MAN=true', 'POD2HTML=true', 'apparmor_parser'])
    print('PASS: built SHA-256-verified HAOS parser 3.1.7', flush=True)
    # Exercise the same release bundle as the image, not a different npm build.
    dockerfile = (worker / 'Dockerfile').read_text()
    version = re.search(r'^ARG CODEX_VERSION=([\d.]+)$', dockerfile, re.M).group(1)
    checksum = re.search(r'^ARG CODEX_SHA256_AMD64=([a-f0-9]{64})$', dockerfile, re.M).group(1)
    package = stage / 'codex-package.tar.gz'
    if not package.exists():
        url = f'https://github.com/openai/codex/releases/download/rust-v{version}/codex-package-x86_64-unknown-linux-musl.tar.gz'
        with urllib.request.urlopen(url, timeout=60) as response:
            package.write_bytes(response.read())
    assert hashlib.sha256(package.read_bytes()).hexdigest() == checksum, 'Worker CLI checksum mismatch'
    (stage / 'cli').mkdir(exist_ok=True)
    with tarfile.open(package) as source:
        source.extractall(stage / 'cli', filter='data')
    assert (stage / 'cli/bin/codex').is_file()
    print('PASS: SHA-256-verified worker CLI bundle ' + version, flush=True)


def compile_profiles(stage, worker, features=None):
    source = stage / 'apparmor-v3.1.7'
    parser = source / 'parser/apparmor_parser'
    assert 'AppArmor parser version 3.1.7\n' in run([str(parser), '--config-file', '/dev/null', '--version'])
    common = [str(parser), '--config-file', '/dev/null', '-K', '-T', '-j1', '-b', str(source / 'profiles/apparmor.d')]
    if features:
        common += ['--kernel-features', str(features)]  # Never override the policy ABI.
    raw = (worker / 'apparmor.txt').read_text()
    assert raw.count('profile codex_cli_worker ') == 1
    assert 'abi <abi/3.0>,' in raw
    profiles = []
    for name in NAMES:
        path = stage / (name + '.profile')
        text = raw.replace('profile codex_cli_worker ', 'profile ' + name + ' ', 1)
        path.write_text(text)
        run([*common, '-Q', str(path)])
        names = run([*common, '-N', str(path)]).splitlines()
        assert name in names and name + TOOL in names
        profiles.append((name, path))
        print('PASS: 3.1.7 shipped policy compiles: ' + name, flush=True)
    return common, profiles


def errno_read(path):
    try:
        with open(path, 'rb') as stream:
            stream.read(1)  # Only a clean fixture environment or synthetic marker.
        return 'READABLE'
    except OSError as error:
        return error.errno


def check_child(name, parent, sibling, directory, mode):
    expected = name + TOOL + ' (enforce)'
    assert label() == expected, f'Expected label {expected!r}, got {label()!r}'
    assert nnp() == '1', f'Expected NoNewPrivs=1, got {nnp()!r}'
    paths = {
        'parent_root': f'/proc/{parent}/root{directory}/marker',
        'parent_environ': f'/proc/{parent}/environ',
        'parent_cwd': f'/proc/{parent}/cwd/marker',
        'sibling_root': f'/proc/{sibling}/root{directory}/marker',
        'sibling_environ': f'/proc/{sibling}/environ',
        'sibling_cwd': f'/proc/{sibling}/cwd/marker',
    }
    results = {key: errno_read(path) for key, path in paths.items()}
    assert all(code in (1, 2, 13) for code in results.values()), f'A protected synthetic proc view was readable: {results}'
    marker = Path('/homeassistant/owner-marker')
    assert marker.read_text() == 'synthetic-owner'
    try:
        marker.write_text('workspace-write')
        writable = True
    except OSError as error:
        assert error.errno in (1, 13, 30), f'Unexpected config write failure: {error.errno}'
        writable = False
    assert writable == (mode == 'workspace-write'), f'Config write did not follow sandbox mode {mode}'
    results.update(config_read=True, config_write=writable)
    print(json.dumps({'label': label(), 'nnp': nnp(), **results}), flush=True)


class AppServerClient:
    """Minimal JSON-RPC client for codex app-server over stdin/stdout."""

    def __init__(self, process):
        self.process = process
        self.next_id = 0
        self.messages = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            line = line.strip()
            if not line or len(line) > 1024 * 1024:
                continue
            try:
                self.messages.put(json.loads(line))
            except ValueError:
                continue
        self.messages.put(None)

    def send(self, message):
        self.process.stdin.write(json.dumps(message) + '\n')
        self.process.stdin.flush()

    def request(self, method, params, timeout=30.0):
        self.next_id += 1
        req_id = self.next_id
        self.send({'id': req_id, 'method': method, 'params': params})
        chunks = bytearray()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(f'{method} timed out')
            try:
                message = self.messages.get(timeout=remaining)
            except queue.Empty:
                raise AssertionError(f'{method} timed out') from None
            if message is None:
                raise AssertionError(f'app-server exited while waiting for {method}')
            if message.get('method') == 'command/exec/outputDelta':
                data = message.get('params') or {}
                if data.get('processId') == params.get('processId') and data.get('stream') == 'stdout':
                    encoded = data.get('deltaBase64', '')
                    if data.get('capReached') or len(encoded) > 32768:
                        raise AssertionError('Synthetic probe output exceeded its bound')
                    chunks.extend(base64.b64decode(encoded, validate=True))
                    if len(chunks) > 16384:
                        raise AssertionError('Synthetic probe output exceeded its bound')
            if message.get('id') == req_id:
                if 'error' in message:
                    raise AssertionError(f'{method} error: {message["error"]}')
                result = message['result']
                if chunks:
                    result = {**result, 'stdout': chunks.decode('utf-8')}
                return result


def check_profile(name, fixture_script, marker):
    with tempfile.TemporaryDirectory(prefix='apparmor-proof-', dir='/data') as temp_dir:
        directory = Path(temp_dir)
        (directory / 'marker').write_text('synthetic-only')
        home, runtime = directory / 'home', directory / 'runtime'
        home.mkdir(mode=0o700)
        runtime.mkdir(mode=0o700)
        env = {'PATH': str(BINDIR) + ':/usr/bin:/bin', 'LANG': 'C.UTF-8',
               'HOME': str(home), 'CODEX_HOME': str(home), 'TMPDIR': str(runtime)}
        log_path = directory / 'server.log'
        sibling = subprocess.Popen(
            ['/usr/bin/aa-exec', '-p', name, '--', sys.executable, '-I', '-c',
             'import sys; print("ready", flush=True); sys.stdin.buffer.read()'],
            env=env, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True,
        )
        try:
            assert sibling.stdout.readline().strip() == 'ready', 'Synthetic sibling failed: ' + sibling.stderr.read()[-1000:]
            with log_path.open('w') as log:
                server = subprocess.Popen(
                    ['/usr/bin/aa-exec', '-p', name, '--', str(BINDIR / 'cli/bin/codex'), 'app-server',
                     '-c', 'check_for_update_on_startup=false'],
                    env=env, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=log, text=True, bufsize=1, start_new_session=True,
                )
                try:
                    client = AppServerClient(server)
                    client.request('initialize', {'clientInfo': {'name': 'ha_codex_apparmor_check', 'version': '1'},
                                                  'capabilities': {'experimentalApi': True}})
                    client.send({'method': 'initialized'})
                    policies = (
                        ('read-only', {'type': 'readOnly'}),
                        ('workspace-write', {'type': 'workspaceWrite', 'writableRoots': ['/homeassistant'], 'networkAccess': False}),
                    )
                    for mode, policy in policies:
                        for tty in (False, True):
                            marker.write_text('synthetic-owner')
                            command = [sys.executable, '-I', str(fixture_script), 'child', name,
                                       str(server.pid), str(sibling.pid), str(directory), mode]
                            params = {'command': command, 'cwd': '/homeassistant', 'sandboxPolicy': policy,
                                      'timeoutMs': 10000, 'outputBytesCap': 16384}
                            if tty:
                                params.update(tty=True, processId='check-' + mode)
                            result = client.request('command/exec', params)
                            assert result.get('exitCode') == 0, 'Pinned command/exec failed: ' + result.get('stderr', '')[-2000:]
                            observed = json.loads(result['stdout'])
                            assert marker.read_text() == ('workspace-write' if mode == 'workspace-write' else 'synthetic-owner')
                            assert marker.stat().st_uid == marker.stat().st_gid == 0, 'Real config ownership changed'
                            print(json.dumps({'profile': name, 'mode': mode, 'tty': tty, **observed}), flush=True)
                    assert sibling.poll() is None, 'Synthetic sibling exited during checks'
                finally:
                    try:
                        server.stdin.close()
                    except OSError:
                        pass
                    if server.poll() is None:
                        os.killpg(server.pid, signal.SIGINT)
                    try:
                        server.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(server.pid, signal.SIGKILL)
                        server.wait()
                    try:
                        server.stdout.close()
                    except OSError:
                        pass
        finally:
            try:
                sibling.stdin.close()
            except OSError:
                pass
            try:
                sibling.wait(timeout=5)
            except subprocess.TimeoutExpired:
                sibling.kill()
                sibling.wait()
            for stream in (sibling.stdout, sibling.stderr):
                try:
                    stream.close()
                except OSError:
                    pass


def enforce(stage, worker):
    assert os.geteuid() == 0, 'Loaded-policy test requires disposable-runner root'
    assert Path('/sys/kernel/security/apparmor/profiles').is_file(), 'AppArmor enforcement interface unavailable; no skip'
    assert not BINDIR.exists(), 'Do not overwrite an existing sandbox installation'
    assert not Path('/homeassistant').exists() and not Path('/data').exists(), 'Do not touch existing worker data'
    common, profiles = compile_profiles(stage, worker)
    existing = Path('/sys/kernel/security/apparmor/profiles').read_text()
    assert not any(name in existing for name in NAMES), 'Do not replace an existing profile'
    BINDIR.mkdir(parents=True)
    owned = [BINDIR]
    loaded = []
    try:
        for directory in (Path('/homeassistant'), Path('/data')):
            directory.mkdir(mode=0o700)
            owned.append(directory)
        marker = Path('/homeassistant/owner-marker')
        marker.write_text('synthetic-owner')
        marker.chmod(0o600)
        for src, dst in ((Path('/usr/bin/bwrap'), 'bwrap.real'), (worker / 'codex-bwrap', 'bwrap'),
                         (worker / 'codex-bwrap-probe.py', 'codex-bwrap-probe.py')):
            shutil.copyfile(src, BINDIR / dst)
            (BINDIR / dst).chmod(0o555)
        fixture_script = BINDIR / 'apparmor-proof.py'
        shutil.copyfile(Path(__file__).resolve(), fixture_script)
        fixture_script.chmod(0o555)
        shutil.copytree(stage / 'cli', BINDIR / 'cli')
        resource = BINDIR / 'cli/codex-resources/bwrap'
        resource.unlink()
        shutil.copyfile(BINDIR / 'bwrap', resource)
        resource.chmod(0o555)
        for path in (BINDIR / 'cli').rglob('*'):
            if not path.is_symlink():
                path.chmod(path.stat().st_mode & ~0o222)
        for name, path in profiles:
            run([*common, '-r', str(path)])
            loaded.append(path)
            check_profile(name, fixture_script, marker)
            print('PASS: loaded 3.1.7 policy, pipe/PTY label+NNP+proc denials, and marker writes: ' + name, flush=True)
    finally:
        try:
            for path in reversed(loaded):
                run([*common, '-R', str(path)])
        finally:
            for directory in reversed(owned):
                shutil.rmtree(directory)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == 'child':
        check_child(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), sys.argv[5], sys.argv[6])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['build', 'compile', 'enforce'])
    parser.add_argument('stage', type=Path)
    parser.add_argument('--worker', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--features', type=Path)
    args = parser.parse_args()
    if args.mode == 'build':
        build(args.stage, args.worker)
    elif args.mode == 'compile':
        compile_profiles(args.stage, args.worker, args.features)
    else:
        assert args.features is None, 'Never override kernel features during enforcement'
        enforce(args.stage, args.worker)


if __name__ == '__main__':
    main()
