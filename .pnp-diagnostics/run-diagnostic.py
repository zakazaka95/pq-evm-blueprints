#!/usr/bin/env python3
"""Public, read-only, pinned PNP verifier diagnostic on an ephemeral runner.

Only reviewed setup/this wrapper run on the host. Candidate Lean source is data
until the unchanged official verifier hands it to the isolated compiler. This
does not publish a preflight check, attest, sign, submit, merge or allocate credit.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request

HERE = Path(__file__).resolve().parent
PINS = {6: 'a2a28236abd2f4f91cd637333a4c75b36e625b31',
        7: '20d4440eff75def39d638b2137382fc80233df3e'}
V7_IMAGE = 'ghcr.io/muncleuscles/open-math-full-lean-v7@sha256:fef85b34bf86f3ac7af7d13a5a9641d3d40c22c0955abbc301fcfe587d7c11bc'
COMMIT = re.compile('[a-f0-9]{40}')
HASH = re.compile('[a-f0-9]{64}')
REPO = re.compile('[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_case(name):
    require(name in ('blueprint', 'keccak', 'verified'), 'Choose a reviewed diagnostic case')
    case = json.loads((HERE / 'cases' / (name + '.json')).read_text())
    require(case.get('ready') is True, 'Case needs root review of all immutable input pins before running')
    require(case.get('schemaVersion') == 1 and case.get('policyVersion') in PINS,
            'Exact diagnostic case schema/policy required')
    require(case.get('protocolCommit') == PINS[case['policyVersion']], 'Reviewed verifier pin required')
    require(REPO.fullmatch(case.get('repository', '')) is not None, 'Public repository required')
    require(all(COMMIT.fullmatch(case.get(k, '')) is not None for k in ('head', 'base')),
            'Immutable candidate head/base required')
    require(case['artifact']['commit'] == case['head'], 'Artifact must bind exact head')
    require(isinstance(case.get('dependencies'), list) and len(case['dependencies']) <= 16,
            'Bounded exact dependency closure required')
    return case


def fetch_blob(spec, maximum):
    require(REPO.fullmatch(spec.get('repository', '')) is not None
            and COMMIT.fullmatch(spec.get('commit', '')) is not None
            and HASH.fullmatch(spec.get('sha256', '')) is not None,
            'Immutable public blob and SHA-256 required')
    relative = spec.get('path', '')
    require(re.fullmatch('[A-Za-z0-9_./-]+', relative) is not None
            and not relative.startswith('/') and all(p not in ('', '.', '..') for p in relative.split('/')),
            'Regular immutable repository file required')
    url = 'https://raw.githubusercontent.com/' + spec['repository'] + '/' + spec['commit'] + '/' + relative
    request = urllib.request.Request(url, headers={'User-Agent': 'PNP-public-diagnostic/1'})
    with urllib.request.urlopen(request, timeout=60) as response:
        require(response.geturl().startswith('https://raw.githubusercontent.com/'), 'Unexpected blob redirect')
        data = response.read(maximum + 1)
    require(0 < len(data) <= maximum, 'Public data blob exceeds bound')
    require(hashlib.sha256(data).hexdigest() == spec['sha256'], 'Public data blob SHA-256 mismatch')
    return data


def public_environment(home):
    # Do not pass GitHub job tokens, SSH agents, inherited auth or service keys.
    config = home / 'docker-config'
    config.mkdir()
    return {'PATH': os.environ['PATH'], 'HOME': str(home), 'DOCKER_CONFIG': str(config),
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
            'GIT_TERMINAL_PROMPT': '0'}


def run(case, protocol, output):
    protocol = protocol.resolve()
    output = output.resolve()
    require(not output.exists(), 'Fresh diagnostic output directory required')
    output.mkdir(parents=True)
    git_head = subprocess.check_output(['git', '-C', str(protocol), 'rev-parse', 'HEAD'], text=True).strip()
    require(git_head == case['protocolCommit'], 'Protocol checkout differs from reviewed pin')
    policy_bytes = fetch_blob(case['policy'], 65536)
    policy = json.loads(policy_bytes)
    require(policy['version'] == case['policyVersion'] and policy['repository'] == case['repository']
            and policy['branch'] == 'research', 'Policy identity mismatch')
    (output / 'case.json').write_text(json.dumps(case, indent=2) + '\n')
    real_docker = shutil.which('docker')
    require(real_docker is not None, 'Standard runner Docker required')
    with tempfile.TemporaryDirectory(prefix='pnp-public-diagnostic-') as temporary:
        work = Path(temporary)
        environment = public_environment(work)
        # Use the original trusted image builder before loading candidate bytes.
        image_file = work / 'image.env'
        setup = {**environment, 'GITHUB_ENV': str(image_file)}
        if case['policyVersion'] == 7:
            setup['FULL_LEAN_V7_IMAGE'] = V7_IMAGE
        build_script = 'build-full-lean-v7.sh' if case['policyVersion'] == 7 else 'build-full-lean.sh'
        subprocess.run(['bash', str(protocol / 'github' / build_script)], cwd=protocol,
                       env=setup, check=True, timeout=3600)
        image_entries = [line.split('=', 1)[1] for line in image_file.read_text().splitlines()
                         if line.startswith('TRUSTED_LEAN_IMAGE=')]
        require(len(image_entries) == 1, 'Exact trusted image output required')
        image = image_entries[0]
        if case['policyVersion'] == 7:
            require(image == V7_IMAGE, 'Pinned public v7 digest required')
        else:
            require(re.fullmatch('sha256:[a-f0-9]{64}', image) is not None, 'Pinned local v6 image ID required')
        require(not policy.get('image') or policy['image'] == image, 'Policy image binding mismatch')
        (output / 'image.json').write_text(json.dumps({'protocolCommit': git_head, 'image': image,
            'diagnosticOnly': True, 'source': build_script}, indent=2) + '\n')

        inputs = work / 'inputs'
        inputs.mkdir()
        artifact = fetch_blob(case['artifact'], 32768)
        (inputs / 'candidate.json').write_bytes(artifact)
        (inputs / 'policy.json').write_bytes(policy_bytes)
        artifacts = []
        for index, dependency in enumerate(case['dependencies']):
            bundle_hash = dependency['bundleHash']
            require(HASH.fullmatch(bundle_hash) is not None and
                    dependency['artifact']['sha256'] == bundle_hash, 'Exact dependency artifact hash required')
            data = fetch_blob(dependency['artifact'], 32768)
            target = inputs / ('dependency-' + str(index) + '.json')
            target.write_bytes(data)
            artifacts.append({'id': dependency['id'], 'bundle_hash': bundle_hash,
                              'artifact_hash': bundle_hash, 'path': str(target)})
        (inputs / 'dependencies.json').write_text(json.dumps({'version': 1, 'artifacts': artifacts}, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
        proxy = work / 'proxy'
        proxy.mkdir()
        selected_proxy = 'docker-proxy-phases.py' if case.get('compilerPhaseOnlyDiagnostics') is True else ('docker-proxy-instrumented.py' if case.get('compilerProgressDiagnostics') is True else 'docker-proxy.py')
        shutil.copyfile(HERE / selected_proxy, proxy / 'docker')
        (proxy / 'docker').chmod(0o755)
        stage_logs = output / 'stages'
        stage_logs.mkdir()
        diagnostic_env = {**environment, 'PATH': str(proxy) + os.pathsep + environment['PATH'],
                          'TRUSTED_LEAN_IMAGE': image, 'PNP_REAL_DOCKER': real_docker,
                          'PNP_DIAGNOSTIC_LOG_DIR': str(stage_logs),
                          'PNP_DIAGNOSTIC_BASE_PROXY': str(HERE / 'docker-proxy.py')}
        arguments = [sys.executable, '-B', str(protocol / 'scripts' / 'verify_open.py'),
                     '--bundle', str(inputs / 'candidate.json'), '--dependencies', str(inputs / 'dependencies.json'),
                     '--policy', str(inputs / 'policy.json'), '--policy-hash', case['policy']['sha256'],
                     '--repository', case['repository'], '--head', case['head'], '--base', case['base'],
                     '--protocol-commit', case['protocolCommit']]
        # Events are daemon metadata only. They reveal exit/OOM signals even
        # when --rm deletes the failed container before an inspect is possible.
        with (output / 'container-events.jsonl').open('wb') as event_log:
            events = subprocess.Popen([real_docker, 'events', '--format', '{{json .}}',
                '--filter', 'type=container', '--filter', 'event=oom', '--filter', 'event=die'],
                env=environment, stdout=event_log, stderr=subprocess.DEVNULL)
            try:
                with (output / 'validator.stdout.json').open('wb') as stdout, (output / 'validator.stderr.log').open('wb') as stderr:
                    result = subprocess.run(arguments, cwd=protocol, env=diagnostic_env,
                                            stdout=stdout, stderr=stderr, timeout=1260)
            finally:
                events.terminate()
                try:
                    events.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    events.kill()
                    events.wait()
        stages = []
        failed_logs = []
        for receipt_path in sorted(stage_logs.glob('*.json')):
            receipt = json.loads(receipt_path.read_text())
            log_path = receipt_path.with_suffix('.stderr.log')
            log = log_path.read_bytes() if log_path.is_file() else b''
            mounts = [receipt['arguments'][i + 1] for i, argument in enumerate(receipt['arguments'][:-1]) if argument == '-v']
            stage = '/'.join(mounts[0].split(':/input:')[0].split('/')[-3:]) if mounts else 'unknown'
            stages.append({'receipt': receipt_path.name, 'stage': stage, 'exitStatus': receipt['exitStatus'],
                           'elapsedSeconds': receipt['elapsedSeconds'], 'stderrBytes': receipt['stderrBytes'],
                           'argumentsSha256': hashlib.sha256(json.dumps(receipt['arguments']).encode()).hexdigest()})
            if receipt['exitStatus'] != 0:
                failed_logs.append(log)
        summary = {'diagnosticOnly': True, 'officialPreflight': False, 'claimOrCreditEvidence': False,
                   'protocolCommit': git_head, 'image': image, 'validatorExitStatus': result.returncode,
                   'head': case['head'], 'base': case['base'], 'stages': stages}
        (output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
        public = output / 'public'
        public.mkdir()
        small_summary = json.dumps(summary, indent=2).encode() + b'\n'
        require(len(small_summary) <= 12000, 'Tiny diagnostic metadata bound exceeded')
        (public / 'summary.json').write_bytes(small_summary)
        (public / 'failed-stage.stderr.log').write_bytes((failed_logs[-1] if failed_logs else b'')[:65536])
        (public / 'container-events.jsonl').write_bytes((output / 'container-events.jsonl').read_bytes()[-8192:])
        case_json = json.dumps(case, indent=2).encode() + b'\n'
        require(len(case_json) <= 8000, 'Tiny public input metadata bound exceeded')
        (public / 'case.json').write_bytes(case_json)
        try:
            result_json = json.loads((output / 'validator.stdout.json').read_text())
            small_result = {key: result_json[key] for key in ('result', 'checker', 'verified',
                            'production_verified', 'verification', 'error') if key in result_json}
        except (ValueError, UnicodeError):
            small_result = {'diagnosticOnly': True, 'note': 'Validator output was not JSON; inspect console tail'}
        result_bytes = json.dumps(small_result, indent=2).encode() + b'\n'
        require(len(result_bytes) <= 4096, 'Tiny verifier result bound exceeded')
        (public / 'validator-result.json').write_bytes(result_bytes)
        require(sum(p.stat().st_size for p in public.iterdir()) <= 100000,
                'Diagnostic upload must stay at most 100 KB')
        # JSON escaping prevents candidate stderr from becoming Actions commands.
        print(json.dumps(summary))
        for log in failed_logs:
            print(json.dumps({'originalFailedStageStderr': log.decode('utf-8', errors='replace')}))
        return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', required=True, choices=['blueprint', 'keccak', 'verified'])
    parser.add_argument('--describe', action='store_true')
    parser.add_argument('--protocol', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    case = load_case(args.case)
    if args.describe:
        print('protocol_commit=' + case['protocolCommit'])
        print('policy_version=' + str(case['policyVersion']))
        return 0
    require(args.protocol is not None and args.output is not None, 'Protocol/output paths required')
    return run(case, args.protocol, args.output)


if __name__ == '__main__':
    raise SystemExit(main())
