#!/usr/bin/env python3
"""Render bounded ephemeral diagnostics as JSON-escaped console messages only."""
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
if not root.is_dir():
    print(json.dumps({'diagnosticOnly': True, 'note': 'No diagnostic output directory was created'}))
    raise SystemExit(0)
for receipt_path in sorted((root / 'stages').glob('*.json')):
    receipt = json.loads(receipt_path.read_text())
    print(json.dumps({'dockerStage': receipt}))
    log_path = receipt_path.with_suffix('.stderr.log')
    if log_path.is_file() and log_path.stat().st_size:
        print(json.dumps({'originalDockerStderr': log_path.read_bytes().decode('utf-8', errors='replace')}))
for name, maximum in [('validator.stdout.json', 8192), ('validator.stderr.log', 32768),
                      ('container-events.jsonl', 16384), ('summary.json', 16384)]:
    target = root / name
    if target.is_file() and target.stat().st_size:
        raw = target.read_bytes()
        print(json.dumps({'file': name, 'bytes': len(raw), 'displayIsTail': len(raw) > maximum,
                          'text': raw[-maximum:].decode('utf-8', errors='replace')}))
