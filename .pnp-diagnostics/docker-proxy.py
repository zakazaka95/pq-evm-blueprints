#!/usr/bin/env python3
"""Logging-only Docker CLI proxy; the pinned PNP validator stays unmodified.

Stdout remains the original serialized-proof stream. Stderr is copied byte for
byte to the validator while retaining a bounded diagnostic copy on the runner.
The proxy never changes Docker arguments, container resources or exit status.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid


def main():
    real = os.environ['PNP_REAL_DOCKER']
    args = sys.argv[1:]
    if not args or args[0] != 'run':
        os.execv(real, [real] + args)
    directory = Path(os.environ['PNP_DIAGNOSTIC_LOG_DIR'])
    directory.mkdir(parents=True, exist_ok=True)
    prefix = directory / ('stage-' + str(time.time_ns()) + '-' + uuid.uuid4().hex[:8])
    started = time.monotonic()
    status, size, saved = None, 0, 0
    digest = hashlib.sha256()
    # Original PNP MAX_LOG is 32 KiB. Keep up to 64 KiB to include the chunk
    # which might trigger that original bound; never retain a proof/export file.
    maximum = 65536
    receipt_path = prefix.with_suffix('.json')
    initial = {'diagnosticOnly': True, 'arguments': args, 'exitStatus': None,
               'elapsedSeconds': None, 'stderrBytes': None, 'savedStderrBytes': None,
               'state': 'started'}
    receipt_path.write_text(json.dumps(initial, indent=2) + '\n')
    child = subprocess.Popen([real] + args, stdout=sys.stdout.buffer, stderr=subprocess.PIPE)
    try:
        with prefix.with_suffix('.stderr.log').open('xb') as log:
            while True:
                chunk = child.stderr.read1(8192)
                if not chunk:
                    break
                size += len(chunk)
                digest.update(chunk)
                keep = chunk[:max(0, maximum - saved)]
                log.write(keep)
                log.flush()
                saved += len(keep)
                sys.stderr.buffer.write(chunk)
                sys.stderr.buffer.flush()
        status = child.wait()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        child.stderr.close()
        receipt = {'diagnosticOnly': True, 'arguments': args, 'exitStatus': status, 'state': 'finished',
                   'elapsedSeconds': round(time.monotonic() - started, 3),
                   'stderrBytes': size, 'savedStderrBytes': saved,
                   'stderrTruncatedInDiagnosticCopy': size > saved,
                   'stderrSha256': digest.hexdigest()}
        receipt_path.write_text(json.dumps(receipt, indent=2) + '\n')
    return status if status >= 0 else 128 - status


if __name__ == '__main__':
    raise SystemExit(main())
