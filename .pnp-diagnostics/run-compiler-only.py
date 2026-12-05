#!/usr/bin/env python3
"""Explicit compiler-only diagnostic; never invokes or simulates validator success.

Uses the exact v6 validator's load_closure, assemble, policy_input, write_input,
and docker_command. Runs its original Candidate.lean compiler command only.
No export, kernels, semantic audit, dependency-use audit or acceptance evidence.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
MAX_COMPILER_LOG = 65536


def capture_compiler(command, cwd, environment, output, timeout):
    """Keep complete stderr within 64 KiB; terminate on excess or timeout."""
    child = subprocess.Popen(command, cwd=cwd, env=environment,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    deadline = time.monotonic() + timeout
    sizes = {'stdout': 0, 'stderr': 0}
    stopped = None
    try:
        with (output / 'compiler.stdout.log').open('wb') as stdout, \
             (output / 'compiler.stderr.log').open('wb') as stderr, selectors.DefaultSelector() as selector:
            destinations = {'stdout': stdout, 'stderr': stderr}
            selector.register(child.stdout, selectors.EVENT_READ, 'stdout')
            selector.register(child.stderr, selectors.EVENT_READ, 'stderr')
            while selector.get_map():
                if time.monotonic() >= deadline:
                    stopped = 'timeout'
                    break
                for key, _ in selector.select(min(0.25, max(0, deadline - time.monotonic()))):
                    chunk = os.read(key.fileobj.fileno(), 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    kind = key.data
                    remaining = MAX_COMPILER_LOG - sizes[kind]
                    destinations[kind].write(chunk[:remaining])
                    sizes[kind] += len(chunk)
                    if sizes[kind] > MAX_COMPILER_LOG:
                        stopped = kind + '-limit'
                        break
                if stopped:
                    break
            if stopped:
                os.killpg(child.pid, signal.SIGKILL)
            try:
                status = child.wait(timeout=max(1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                stopped = 'timeout'
                os.killpg(child.pid, signal.SIGKILL)
                status = child.wait()
        return (124 if stopped == 'timeout' else 125 if stopped else status), stopped, sizes
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        child.stdout.close()
        child.stderr.close()


def module_at(name, filename):
    spec = importlib.util.spec_from_file_location(name, filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(case, protocol, output, helper):
    helper.require(case['policyVersion'] == 6, 'This diagnostic is explicitly v6 only')
    protocol = protocol.resolve()
    output = output.resolve()
    helper.require(not output.exists(), 'Fresh compiler-only output directory required')
    git_head = subprocess.check_output(['git', '-C', str(protocol), 'rev-parse', 'HEAD'], text=True).strip()
    helper.require(git_head == helper.PINS[6] == case['protocolCommit'], 'Exact reviewed v6 protocol required')
    subprocess.run(['git', '-C', str(protocol), 'diff', '--quiet', 'HEAD', '--'], check=True)
    output.mkdir(parents=True)
    official = module_at('pnp_exact_v6_compiler_diagnostic', protocol / 'scripts' / 'verify_full_lean.py')
    (output / 'case.json').write_text(json.dumps(case, indent=2) + '\n')
    with tempfile.TemporaryDirectory(prefix='pnp-compiler-only-') as temporary:
        work = Path(temporary)
        environment = helper.public_environment(work)
        # Trusted setup precedes downloading contributor Lean bytes.
        image_file = work / 'image.env'
        subprocess.run(['bash', str(protocol / 'github' / 'build-full-lean.sh')], cwd=protocol,
                       env={**environment, 'GITHUB_ENV': str(image_file)}, check=True, timeout=3600)
        images = [line.split('=', 1)[1] for line in image_file.read_text().splitlines()
                  if line.startswith('TRUSTED_LEAN_IMAGE=')]
        helper.require(len(images) == 1 and re.fullmatch(r'sha256:[a-f0-9]{64}', images[0]),
                       'Original v6 builder must return one exact image ID')
        image = images[0]
        data = work / 'data'
        data.mkdir()
        artifact = helper.fetch_blob(case['artifact'], 32768)
        policy = helper.fetch_blob(case['policy'], 65536)
        policy_path = data / 'policy.json'
        policy_path.write_bytes(policy)
        official.policy_input(argparse.Namespace(policy=str(policy_path),
            policy_hash=case['policy']['sha256'], repository=case['repository']))
        manifest_items = []
        for i, dependency in enumerate(case['dependencies']):
            helper.require(dependency['bundleHash'] == dependency['artifact']['sha256'],
                           'Exact dependency byte hash required')
            blob = helper.fetch_blob(dependency['artifact'], 32768)
            filename = data / ('dependency-' + str(i) + '.json')
            filename.write_bytes(blob)
            manifest_items.append({'id': dependency['id'], 'bundle_hash': dependency['bundleHash'],
                'artifact_hash': dependency['bundleHash'], 'path': str(filename)})
        manifest = (json.dumps({'version': 1, 'artifacts': manifest_items},
            ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')
        # This is precisely export_candidate's item order and assembler call.
        root, artifacts, order = official.load_closure(artifact, manifest)
        items = [artifacts[key] for key in order] + [root]
        source, imports = official.assemble(items)
        inputs = output / 'source-input'
        inputs.mkdir(mode=0o755)
        official.write_input(inputs, 'Candidate.lean', source)
        script = ('cd /opt/full-lean\n'
                  'lake env lean --root=/input --trust=0 -DmaxHeartbeats=2000000 '
                  '-o /workspace/Candidate.olean /input/Candidate.lean >&2\n')
        name = 'pnp-compiler-only-' + uuid.uuid4().hex
        command = official.docker_command(inputs, image, name,
            ['sh', '-eu', '-c', script], writable=True)
        command[0] = shutil.which('docker')
        helper.require(command[0] is not None, 'Standard runner Docker required')
        started = time.monotonic()
        status, stopped, log_sizes = None, None, {}
        # Preserve complete bounded stderr, before validator truncation.
        try:
            status, stopped, log_sizes = capture_compiler(command, protocol,
                environment, output, official.TOTAL_TIMEOUT)
        finally:
            subprocess.run([command[0], 'rm', '--force', name], env=environment,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)
        summary = {'diagnosticOnly': True, 'mode': 'compiler-only', 'officialPreflight': False,
            'verified': False, 'production_verified': False, 'acceptanceEvidence': False,
            'kernelsRun': 0, 'exporterRun': False, 'semanticAuditRun': False,
            'dependencyUseAuditRun': False, 'compilerExitStatus': status, 'timedOut': stopped == 'timeout',
            'diagnosticStop': stopped, 'logByteCounts': log_sizes, 'logLimitBytes': MAX_COMPILER_LOG,
            'elapsedSeconds': round(time.monotonic() - started, 3), 'image': image,
            'protocolCommit': git_head, 'head': case['head'], 'base': case['base'],
            'artifactSha256': root['bundle_hash'], 'assembledSourceSha256': hashlib.sha256(source).hexdigest(),
            'dependencyOrder': order, 'imports': imports, 'dockerArguments': command[1:]}
        (output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
        print(json.dumps(summary))
        # JSON escaping prevents candidate diagnostics becoming Actions commands.
        print(json.dumps({'compilerOnlyOriginalStderr': (output / 'compiler.stderr.log').read_text(errors='replace')}))
        return status if status >= 0 else 128 - status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', choices=['keccak'], required=True)
    parser.add_argument('--describe', action='store_true')
    parser.add_argument('--protocol', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    helper = module_at('pnp_public_diagnostic_helpers', HERE / 'run-diagnostic.py')
    case = helper.load_case(args.case)
    helper.require(case['policyVersion'] == 6, 'Compiler-only mode is v6 only')
    if args.describe:
        print('protocol_commit=' + case['protocolCommit'])
        print('policy_version=6')
        print('diagnostic_mode=compiler-only')
        return 0
    helper.require(args.protocol is not None and args.output is not None, 'Protocol/output required')
    return run(case, args.protocol, args.output, helper)


if __name__ == '__main__':
    raise SystemExit(main())
