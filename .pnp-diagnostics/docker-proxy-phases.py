#!/usr/bin/env python3
"""Diagnostic shell phase labels only; source and Lean/export argv untouched."""
import importlib.util
import os
from pathlib import Path
import sys


def phases(arguments):
    args = list(arguments)
    if not args or args[0] != 'run':
        return args
    mounts = [args[i + 1] for i, x in enumerate(args[:-1]) if x == '-v']
    source_mounts = [x for x in mounts if x.endswith('/source-input:/input:ro')]
    if not source_mounts:
        return args
    if len(source_mounts) != 1 or args[-4:-1] != ['sh', '-eu', '-c']:
        raise ValueError('Exact source-input compiler shell required')
    lines = args[-1].splitlines()
    compile_line = ('lake env lean --root=/input --trust=0 -DmaxHeartbeats=2000000 '
                    '-o /workspace/Candidate.olean /input/Candidate.lean >&2')
    if len(lines) != 3 or lines[0] != 'cd /opt/full-lean' or lines[1] != compile_line \
            or not lines[2].startswith("lake env sh -eu -c 'export LEAN_PATH="):
        raise ValueError('Exact pinned compile/export commands required')
    stage = Path(source_mounts[0].removesuffix(':/input:ro')).parent.name
    if stage != 'candidate' and not (stage.startswith('dependency-') and stage[11:].isdigit()):
        raise ValueError('Expected candidate or dependency source stage')
    def marker(phase):
        return "printf '%s\\n' 'PNP-DIAG PHASE " + stage + ' ' + phase + "' >&2"
    args[-1] = '\n'.join([lines[0], marker('COMPILE_BEGIN'), lines[1],
                          marker('COMPILE_OK_EXPORT_BEGIN'), lines[2], marker('EXPORT_OK'), ''])
    return args


def main():
    spec = importlib.util.spec_from_file_location('pnp_base_proxy', os.environ['PNP_DIAGNOSTIC_BASE_PROXY'])
    base = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(base)
    sys.argv = [sys.argv[0]] + phases(sys.argv[1:])
    return base.main()


if __name__ == '__main__':
    raise SystemExit(main())
