#!/usr/bin/env python3
"""Explicitly instrumented diagnostic, never official verification evidence.

Preserves the original module basename, compiler trust/heartbeat options,
export command and all Docker resource/isolation flags. Only the first
candidate source is copied and annotated for declaration-level progress.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys


def mark_borrow_steps(source):
    start = source.index('theorem borrow_nat ')
    end = source.index('\ntheorem reduction_decompose ', start)
    block = source[start:end]
    emitted = []
    for line in block.splitlines():
        label = None
        if line.startswith('  have '):
            label = 'before ' + line.strip().split()[1]
        elif line == '  calc':
            label = 'before finalcalc'
        elif line == '    calc':
            label = 'hmasked before calc'
        elif line.strip() == 'intro q hq':
            label = 'hq before intro'
        elif line.strip().startswith('obtain '):
            label = 'hq before mem_map obtain'
        elif line.strip().startswith('exact (flag_facts'):
            label = 'hq before flag_facts'
        elif line.strip().startswith('simpa only [hl]'):
            label = 'hp before pack_add_const'
        elif line.strip().startswith('simpa only [List.length_map'):
            label = 'hmask before mask_pack'
        elif line.strip() == 'simp only [List.map_map]':
            label = 'he before map_map'
        elif line.strip() == 'apply List.map_congr_left':
            label = 'he before map_congr_left'
        elif line.strip() == 'intro x hx':
            label = 'he before intro'
        elif line.strip().startswith('exact single_sign_bit'):
            label = 'he before single_sign_bit'
        elif line.startswith('      simpa only [Nat.zero_add'):
            label = 'finalcalc before exact division'
        if label:
            indent = line[:len(line) - len(line.lstrip())]
            emitted.append(indent + 'run_tac do IO.eprintln ' + json.dumps('PNP-DIAG borrow_nat ' + label))
        emitted.append(line)
    block = '\n'.join(emitted) + '\n'
    # These are terms inside calc, so their markers belong in a tiny by proof.
    block = block.replace(':=\n        congrArg (fun n : Nat => n &&& pack (List.replicate 5 S)) hp.symm',
        ':= by\n        run_tac do IO.eprintln "PNP-DIAG borrow_nat hmasked hp congrArg"\n        exact congrArg (fun n : Nat => n &&& pack (List.replicate 5 S)) hp.symm')
    for term, label in [('hmask', 'hmasked mask equality'), ('congrArg pack he', 'hmasked map equality'),
                        ('pack_scale (xs.map flag) S', 'hscale')]:
        block = block.replace(' := ' + term + '\n', ' := by\n        run_tac do IO.eprintln "PNP-DIAG borrow_nat ' + label + '"\n        exact ' + term + '\n')
    block = block.replace(':= congrArg (fun n : Nat => n / S) hmasked',
        ':= by\n      run_tac do IO.eprintln "PNP-DIAG borrow_nat final division congrArg"\n      exact congrArg (fun n : Nat => n / S) hmasked')
    return source[:start] + block + source[end:]


def instrument(arguments):
    args = list(arguments)
    if not args or args[0] != 'run':
        return args
    mounts = [args[i + 1] for i, value in enumerate(args[:-1]) if value == '-v']
    candidate_mounts = [value for value in mounts if value.endswith('/candidate/source-input:/input:ro')]
    if not candidate_mounts:
        return args
    if len(candidate_mounts) != 1 or args[-4:-1] != ['sh', '-eu', '-c']:
        raise ValueError('Exact candidate compiler command shape required for diagnostic')
    lines = args[-1].splitlines()
    original_compile = ('lake env lean --root=/input --trust=0 -DmaxHeartbeats=2000000 '
                        '-o /workspace/Candidate.olean /input/Candidate.lean >&2')
    if len(lines) != 3 or lines[0] != 'cd /opt/full-lean' or lines[1] != original_compile \
            or not lines[2].startswith("lake env sh -eu -c 'export LEAN_PATH="):
        raise ValueError('Exact pinned compiler/exporter script required for diagnostic')
    inputs = Path(candidate_mounts[0].removesuffix(':/input:ro'))
    original = (inputs / 'Candidate.lean').read_bytes()
    if not 0 < len(original) <= 524288:
        raise ValueError('Bounded assembled source required')
    source = mark_borrow_steps(original.decode('utf-8'))
    source_lines = source.splitlines()
    last_import = max(i for i, line in enumerate(source_lines) if line.startswith('import '))
    declaration = re.compile(r'^\s*(?:@\[[^\n]*\]\s*)*(?:noncomputable\s+)?'
                             r'(def|theorem|lemma|abbrev|structure|inductive)\s+([A-Za-z_][A-Za-z0-9_\x27.]*)')
    annotated, owner, count = [], 'imports', 0
    for index, line in enumerate(source_lines):
        if index == last_import + 1:
            annotated += ['set_option Elab.async false', '#check "PNP-DIAG imports complete"']
        namespace = re.match(r'^namespace B_([a-f0-9]{64})\s*$', line)
        if namespace:
            owner = namespace.group(1)[:12]
        match = declaration.match(line)
        if match:
            count += 1
            label = f'PNP-DIAG before L{index + 1} B_{owner} {match.group(1)} {match.group(2)}'
            annotated.append('#check ' + json.dumps(label, ensure_ascii=False))
        # Diagnostic progress commands must not split a doc-comment modifier
        # from its declaration. Turning docs into ordinary comments is nonlogical.
        annotated.append(line.replace('/--', '/-'))
    if not 1 <= count <= 200:
        raise ValueError('Bounded known declaration progress required')
    target = inputs / 'diagnostic'
    target.mkdir(mode=0o755)
    data = ('\n'.join(annotated) + '\n').encode()
    (target / 'Candidate.lean').write_bytes(data)
    (target / 'Candidate.lean').chmod(0o444)
    diagnostic_compile = original_compile.replace('--root=/input ', '--root=/input/diagnostic ')
    diagnostic_compile = diagnostic_compile.replace('/input/Candidate.lean', '/input/diagnostic/Candidate.lean')
    # Diagnostic only: Lake resolves the same environment, then stdbuf disables
    # libc buffering on the original Lean executable. No extra compile/warmup.
    diagnostic_compile = diagnostic_compile.replace('--trust=0 ', '--trust=0 -DstderrAsMessages=false ')
    lean_arguments = diagnostic_compile.removeprefix('lake env lean ').removesuffix(' >&2')
    startup = ('if ! command -v stdbuf >/dev/null; then '
               'printf "%s\n" "PNP-DIAG ERROR stdbuf unavailable" >&2; exit 127; fi; '
               'printf "%s\n" "PNP-DIAG PHASE LAKE_ENV_READY" >&2; '
               'exec stdbuf -o0 -e0 /opt/lean/bin/lean ' + lean_arguments)
    diagnostic_compile = "lake env sh -eu -c '" + startup + "' >&2"
    metadata = f'PNP-DIAG instrumented original={hashlib.sha256(original).hexdigest()} markers={count} async=false'
    banner = "printf '%s\\n' '" + metadata + "' >&2"
    args[-1] = '\n'.join([lines[0], banner,
        "printf '%s\\n' 'PNP-DIAG PHASE COMPILE_BEGIN' >&2", diagnostic_compile,
        "printf '%s\\n' 'PNP-DIAG PHASE COMPILE_OK_EXPORT_BEGIN' >&2", lines[2],
        "printf '%s\\n' 'PNP-DIAG PHASE EXPORT_OK' >&2", ''])
    return args


def main():
    base_path = Path(os.environ['PNP_DIAGNOSTIC_BASE_PROXY']).resolve()
    spec = importlib.util.spec_from_file_location('pnp_base_diagnostic_proxy', base_path)
    base = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(base)
    sys.argv = [sys.argv[0]] + instrument(sys.argv[1:])
    return base.main()


if __name__ == '__main__':
    raise SystemExit(main())
