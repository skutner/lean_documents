#!/usr/bin/env python3
"""Host-side no-network Lean 4.24.0 kernel verifier for `skill-lean-compact`.

Verifies a single self-contained agent-authored `work/models/Audit.lean` inside a
deny-by-default, no-network host sandbox (macOS Seatbelt `sandbox-exec` or Linux
`bwrap`):
  1. Comment/string-aware lexical filter rejecting `sorry`, `admit`, `axiom`,
     `native_decide`, `unsafe`, `partial`, `opaque`, `set_option`, `import`,
     metaprogramming macros/syntax/elab, `implemented_by`, `extern`, `#` commands,
     and guillemet escapes.
  2. Fresh Lean 4.24.0 compilation to `Audit.olean`.
  3. Kernel `Environment.replay` of every declared constant in `Audit.olean`.
  4. `CollectAxioms` checking every theorem uses only `{propext, Classical.choice,
     Quot.sound}` and zero native-evaluation constants (`Lean.reduceBool`,
     `Lean.reduceNat`, `Lean.ofReduceBool`, `Lean.ofReduceNat`).
  5. Claim-scoped matching (`<CID>_proved`, `<CID>_refuted`, dual-witness
     `<CID>_witness_true` + `<CID>_witness_false` or `<CID>_aux`), demoting any
     unverified formal status in `findings.json` to `blocked`.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time


ALLOWED_AXIOMS = ('propext', 'Classical.choice', 'Quot.sound')
FORBIDDEN_WORDS = frozenset({
    'sorry', 'admit', 'axiom', 'axioms', 'native_decide', 'unsafe', 'partial',
    'meta', 'run_tac', 'run_cmd', 'run_elab', 'run_meta', 'elab', 'elab_rules',
    'macro', 'macro_rules', 'syntax', 'initialize', 'builtin_initialize',
    'implemented_by', 'extern', 'opaque', 'set_option', 'import', 'prelude',
    'notation', 'infix', 'infixl', 'infixr', 'prefix', 'postfix', 'export',
    'unif_hint', 'trustCompiler', 'ofReduceBool', 'ofReduceNat', 'reduceBool',
    'reduceNat', 'init_quot',
})
STRICT_TOKEN_PATTERNS = (
    ('metaprogramming', re.compile(r'^(?:builtin|register|declare)_\w+|(?:\w+_)?(?:macro|syntax|elab|simproc|dsimproc|unexpander|delab|delaborator)(?:_\w+)?$')),
    ('coercion', re.compile(r'^(?:Coe(?:[A-Z]\w*)?|OfNat|OfScientific|NatCast|IntCast)$')),
)
TRIVIAL_TYPES = frozenset({'True', 'False -> False', 'False → False'})
MAX_MODEL_BYTES = 1_000_000
SEATBELT = '/usr/bin/sandbox-exec'
FORMAL_CLAIMS = frozenset({'proved', 'refuted', 'auxiliary'})


def mask_and_filter_lean(source: str) -> tuple[str, list[str]]:
    """Strip comments and string literals, returning (masked_code, issues)."""
    issues: list[str] = []
    if '«' in source or '»' in source:
        issues.append('escaped_identifier:guillemets')
    out: list[str] = []
    i, n, depth = 0, len(source), 0
    while i < n:
        c = source[i]
        if depth:
            if source.startswith('/-', i):
                depth += 1
                out.append('  ')
                i += 2
            elif source.startswith('-/', i):
                depth -= 1
                out.append('  ')
                i += 2
            else:
                out.append('\n' if c == '\n' else ' ')
                i += 1
            continue
        if source.startswith('/-', i):
            width = 3 if source[i + 2:i + 3] in ('-', '!') else 2
            depth = 1
            out.append(' ' * width)
            i += width
            continue
        if source.startswith('--', i):
            end = source.find('\n', i)
            end = n if end < 0 else end
            out.append(' ' * (end - i))
            i = end
            continue
        if c == '"':
            if i > 0 and source[i - 1] == '!':
                issues.append(f'string_interpolation@{i}')
            start = i
            i += 1
            while i < n and source[i] != '"':
                i += 2 if source[i] == '\\' else 1
            if i >= n:
                issues.append('unclosed_string')
                break
            i += 1
            out.append(' ' * (i - start))
            continue
        out.append(c)
        i += 1
    if depth:
        issues.append('unclosed_comment')
    code = ''.join(out)
    for m in re.finditer(r'\b([A-Za-z_][A-Za-z0-9_]*)\b', code):
        w = m.group(1)
        if w in FORBIDDEN_WORDS:
            issues.append(f'forbidden_word:{w}')
        else:
            for label, pat in STRICT_TOKEN_PATTERNS:
                if pat.fullmatch(w):
                    issues.append(f'{label}:{w}')
    if '#' in code:
        issues.append('hash_command')
    if re.search(r'@\s*\[', code):
        issues.append('attribute_annotation')
    return code, sorted(set(issues))


def _ancestors(path: Path) -> list[str]:
    out: list[str] = []
    cur = path.resolve().parent
    while str(cur) != '/' and cur != cur.parent:
        out.append(str(cur))
        cur = cur.parent
    return out


def _seatbelt_profile(toolchain: Path, stage: Path, scratch: Path) -> str:
    tc, st, sc = toolchain.resolve(), stage.resolve(), scratch.resolve()
    anc = sorted(set(['/'] + _ancestors(tc) + _ancestors(st) + _ancestors(sc)))
    anc_literals = ' '.join(f'(literal "{a}")' for a in anc)
    return (
        '(version 1)\n'
        '(deny default)\n'
        '(deny network*)\n'
        '(allow process*)\n'
        '(allow sysctl-read)\n'
        '(allow file-read-data file-read-metadata (literal "/"))\n'
        f'(allow file-read-metadata {anc_literals})\n'
        '(allow file-read*\n'
        '  (literal "/dev/null")\n'
        '  (literal "/dev/urandom")\n'
        '  (literal "/dev/random")\n'
        '  (subpath "/usr/lib")\n'
        '  (subpath "/System/Library")\n'
        '  (subpath "/usr/bin")\n'
        '  (subpath "/bin")\n'
        f'  (subpath "{tc}")\n'
        f'  (subpath "{st}")\n'
        f'  (subpath "{sc}"))\n'
        '(allow file-write*\n'
        f'  (subpath "{sc}")\n'
        '  (literal "/dev/null"))\n'
    )


def _sandbox_cmd(lean_path: Path, stage: Path, scratch: Path, *, platform: str | None = None) -> list[str]:
    plat = sys.platform if platform is None else platform
    toolchain = lean_path.parent.parent.resolve()
    if plat == 'darwin':
        if not (os.path.isfile(SEATBELT) and os.access(SEATBELT, os.X_OK)):
            raise RuntimeError('macOS sandbox-exec unavailable')
        profile_path = scratch / '.replay.sb'
        profile_path.write_text(_seatbelt_profile(toolchain, stage, scratch), encoding='utf-8')
        return [SEATBELT, '-f', str(profile_path), str(lean_path)]
    if plat.startswith('linux'):
        bwrap = shutil.which('bwrap')
        if not bwrap:
            raise RuntimeError('Linux bwrap unavailable')
        cmd = [
            bwrap, '--unshare-all', '--die-with-parent', '--new-session',
            '--dev', '/dev', '--proc', '/proc',
            '--ro-bind', str(toolchain), str(toolchain),
            '--ro-bind', str(stage), str(stage),
            '--bind', str(scratch), str(scratch),
        ]
        for sysdir in ('/usr', '/lib', '/lib64', '/bin'):
            if os.path.exists(sysdir):
                cmd.extend(['--ro-bind', sysdir, sysdir])
        cmd.append(str(lean_path))
        return cmd
    raise RuntimeError(f'Unsupported platform for no-network Lean sandbox: {plat}')


def _replay_driver_source(toolchain: Path, build_dir: Path) -> str:
    tc = str(toolchain.resolve()).replace('\\', '\\\\').replace('"', '\\"')
    bd = str(build_dir.resolve()).replace('\\', '\\\\').replace('"', '\\"')
    return f'''import Lean.Replay
import Lean.Util.CollectAxioms
open Lean

def allowedAxioms : List Name := [``propext, ``Classical.choice, ``Quot.sound]
def nativeConstants : List Name := [``Lean.reduceBool, ``Lean.reduceNat, ``Lean.ofReduceBool, ``Lean.ofReduceNat]

def main (args : List String) : IO UInt32 := do
  if Lean.versionString != "4.24.0" then
    IO.eprintln s!"VERSION_MISMATCH {{Lean.versionString}}"
    return 8
  let some modName := args.head? | return 2
  initSearchPath ⟨"{tc}"⟩ [⟨"{bd}"⟩]
  let file ← findOLean modName.toName
  unless (← file.pathExists) do
    IO.eprintln "MISSING_OLEAN"
    return 7
  let (data, _) ← readModuleData file
  if data.isModule then
    IO.eprintln "IS_MODULE_REJECTED"
    return 5
  for ci in data.constants do
    let used := ci.getUsedConstantsAsSet
    if nativeConstants.any used.contains then
      IO.eprintln s!"REPLAY_NATIVE {{ci.name}}"
      return 5
  let env ← importModules data.imports {{}}
  if data.constNames.size != data.constants.size then
    IO.eprintln "CONST_SIZE_MISMATCH"
    return 9
  let mut newConstants : Std.HashMap Name ConstantInfo := {{}}
  for name in data.constNames, ci in data.constants do
    if newConstants.contains name || ci.name != name then
      IO.eprintln s!"CONST_DUP_OR_NAME {{name}}"
      return 9
    newConstants := newConstants.insert name ci
  match ← (env.replay newConstants).toBaseIO with
  | .error e =>
    IO.eprintln s!"REPLAY_FAILED {{e}}"
    return 3
  | .ok replayed =>
    for (n, ci) in newConstants.toList do
      if let .axiomInfo _ := ci then
        IO.eprintln s!"AXIOM_DECL {{n}}"
        return 4
      if let .thmInfo tv := ci then
        let (_, s) := ((CollectAxioms.collect n).run replayed).run {{}}
        let bad := s.axioms.toList.filter (fun a => !allowedAxioms.contains a)
        if !bad.isEmpty then
          IO.eprintln s!"BAD_AXIOMS {{n}} {{bad}}"
          return 4
        let isTrivialTrue := tv.type == Expr.const ``True []
        let axList := s.axioms.toList.map (fun a => a.toString)
        IO.println (Json.mkObj [
          ("event", toJson "theorem"),
          ("name", toJson n.toString),
          ("axioms", toJson axList),
          ("trivial_true", toJson isTrivialTrue)
        ]).compress
    IO.println (Json.mkObj [("event", toJson "replay_ok")]).compress
    return 0
'''


def _norm_claim_token(claim_id: str) -> str:
    return re.sub(r'[^A-Za-z0-9]+', '_', claim_id.strip()).strip('_').upper()


def match_claim_theorems(theorems: dict[str, dict], claim_id: str) -> dict:
    """Inspect kernel-replayed theorem names belonging to `claim_id`."""
    tok = _norm_claim_token(claim_id)
    bare_hits: list[str] = []
    proved_hits: list[str] = []
    refuted_hits: list[str] = []
    wt_hits: list[str] = []
    wf_hits: list[str] = []
    aux_hits: list[str] = []
    for full_name, meta in sorted(theorems.items()):
        if meta.get('trivial_true'):
            continue
        short = full_name.rsplit('.', 1)[-1]
        up = short.upper()
        if up == tok:
            bare_hits.append(full_name)
        elif up in (f'{tok}_PROVED', f'{tok}_SUPPORTED', f'{tok}_TRUE', f'CLAIM_{tok}_PROVED'):
            proved_hits.append(full_name)
        elif up in (f'{tok}_REFUTED', f'{tok}_FALSE', f'{tok}_DISPROVED', f'CLAIM_{tok}_REFUTED'):
            refuted_hits.append(full_name)
        elif up in (f'{tok}_WITNESS_TRUE', f'{tok}_WITNESS_SAT', f'{tok}_SAT', f'{tok}_POS_WITNESS'):
            wt_hits.append(full_name)
        elif up in (f'{tok}_WITNESS_FALSE', f'{tok}_WITNESS_UNSAT', f'{tok}_COUNTERMODEL', f'{tok}_NEG_WITNESS'):
            wf_hits.append(full_name)
        elif up in (f'{tok}_AUX', f'{tok}_AUXILIARY', f'{tok}_UNDETERMINED', f'{tok}_DUAL_WITNESS', f'{tok}_BOTH'):
            aux_hits.append(full_name)
    return {
        'proved': proved_hits,
        'refuted': refuted_hits,
        'bare': bare_hits,
        'witness_true': wt_hits,
        'witness_false': wf_hits,
        'dual_witness': bool(wt_hits and wf_hits),
        'aux': aux_hits,
    }


def verify_lean_file(model_path: Path, lean_bin: Path, *, timeout: int = 120, temp_parent: Path | None = None) -> dict:
    """Lex-filter, compile to .olean, and kernel-replay `model_path` in a no-network sandbox."""
    model_path = Path(model_path)
    lean_path = Path(lean_bin)
    record: dict = {
        'status': 'error',
        'model_path': str(model_path),
        'model_sha256': None,
        'lexical_issues': [],
        'compile_seconds': None,
        'replay_seconds': None,
        'replay_ok': False,
        'theorems': {},
        'detail': None,
    }
    if model_path.is_symlink() or not model_path.is_file():
        record.update(status='missing', detail='Model file is absent or not a regular file.')
        return record
    raw = model_path.read_bytes()
    if len(raw) > MAX_MODEL_BYTES:
        record.update(status='rejected_size', detail=f'Model exceeds {MAX_MODEL_BYTES} bytes ({len(raw)}).')
        return record
    record['model_sha256'] = hashlib.sha256(raw).hexdigest()
    try:
        source = raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        record.update(status='rejected_encoding', detail=str(exc))
        return record

    _, issues = mask_and_filter_lean(source)
    record['lexical_issues'] = issues
    if issues:
        record.update(status='rejected_filter', detail='; '.join(issues[:12]))
        return record

    if not lean_path.is_file() or not os.access(str(lean_path), os.X_OK):
        record.update(status='checker_unavailable', detail=f'Lean binary unavailable: {lean_path}')
        return record

    if temp_parent is not None:
        Path(temp_parent).mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix='compact-stage-', dir=temp_parent) as st_raw, \
            tempfile.TemporaryDirectory(prefix='compact-scratch-', dir=temp_parent) as sc_raw:
        stage = Path(st_raw).resolve()
        scratch = Path(sc_raw).resolve()
        build_dir = scratch / 'build'
        build_dir.mkdir(mode=0o700)
        staged_model = stage / 'Audit.lean'
        staged_model.write_bytes(raw)
        os.chmod(staged_model, 0o444)
        driver = stage / 'ReplayDriver.lean'
        driver.write_text(_replay_driver_source(lean_path.parent.parent, build_dir), encoding='utf-8')
        os.chmod(driver, 0o444)

        try:
            base_cmd = _sandbox_cmd(lean_path, stage, scratch)
        except Exception as exc:
            record.update(status='checker_unavailable', detail=str(exc))
            return record

        env = {
            'PATH': '/usr/bin:/bin',
            'HOME': str(scratch),
            'TMPDIR': str(scratch),
            'LEAN_PATH': str(build_dir),
            'LANG': 'C.UTF-8',
        }
        olean = build_dir / 'Audit.olean'
        t0 = time.monotonic()
        try:
            comp = subprocess.run(
                [*base_cmd, f'--root={stage}', '-o', str(olean), str(staged_model)],
                cwd=str(scratch),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            record.update(status='compile_timeout', compile_seconds=round(time.monotonic() - t0, 3),
                          detail=f'Lean compile timed out after {timeout}s.')
            return record
        record['compile_seconds'] = round(time.monotonic() - t0, 3)
        if comp.returncode != 0 or not olean.is_file():
            record.update(
                status='does_not_compile',
                exit_code=comp.returncode,
                detail=(comp.stdout + comp.stderr).strip()[:1000],
            )
            return record

        t1 = time.monotonic()
        try:
            rep = subprocess.run(
                [*base_cmd, '--run', str(driver), 'Audit'],
                cwd=str(scratch),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            record.update(status='replay_timeout', replay_seconds=round(time.monotonic() - t1, 3),
                          detail=f'Kernel replay timed out after {timeout}s.')
            return record
        record['replay_seconds'] = round(time.monotonic() - t1, 3)
        if rep.returncode != 0:
            record.update(
                status='replay_rejected',
                exit_code=rep.returncode,
                detail=(rep.stderr + rep.stdout).strip()[:1000],
            )
            return record

        theorems: dict[str, dict] = {}
        saw_ok = False
        for line in rep.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get('event') == 'theorem' and isinstance(ev.get('name'), str):
                theorems[ev['name']] = {
                    'axioms': ev.get('axioms', []),
                    'trivial_true': bool(ev.get('trivial_true', False)),
                }
            elif ev.get('event') == 'replay_ok':
                saw_ok = True
        if not saw_ok:
            record.update(status='replay_rejected', detail='Replay driver exited 0 without replay_ok marker.')
            return record

        record.update(status='verified', replay_ok=True, theorems=theorems, detail=None)
        return record


def gate_compact_findings(findings: list[dict], verification: dict) -> int:
    """Preserve `formal_status` only for claims backed by kernel-replayed theorems in `verification`.

    Demotes any unsupported formal claim (`proved`, `refuted`, `auxiliary`) to `blocked`.
    Also records per-claim theorem matches and counts inside `verification`.
    """
    theorems = verification.get('theorems', {}) if verification.get('status') == 'verified' else {}
    accepted: dict[str, str] = {}
    claim_matches: dict[str, dict] = {}
    demotions: list[dict] = []
    dual_witness_claims: list[str] = []

    for row in findings:
        cid = row['claim_id']
        sem = row['semantic_state']
        submitted = row['formal_status']
        m = match_claim_theorems(theorems, cid)
        claim_matches[cid] = m
        if m['dual_witness']:
            dual_witness_claims.append(cid)

        allowed: str | None = None
        if verification.get('status') == 'verified':
            if sem == 'supported' and (m['proved'] or m['bare']):
                allowed = 'proved'
            elif sem == 'refuted' and (m['refuted'] or m['bare']):
                allowed = 'refuted'
            elif sem in ('undetermined', 'both') and (m['dual_witness'] or m['aux']):
                allowed = 'auxiliary'
            elif m['aux'] or m['dual_witness'] or m['proved'] or m['refuted']:
                # Non-matching theorem counts at most as auxiliary if explicitly claimed as auxiliary.
                allowed = 'auxiliary'

        if submitted in FORMAL_CLAIMS:
            if allowed == submitted:
                accepted[cid] = submitted
            elif submitted == 'auxiliary' and allowed in ('proved', 'refuted', 'auxiliary'):
                accepted[cid] = 'auxiliary'
            else:
                row['formal_status'] = 'blocked'
                demotions.append({
                    'claim_id': cid,
                    'semantic_state': sem,
                    'submitted_status': submitted,
                    'allowed_status': allowed,
                })

    verification.update({
        'claim_matches': claim_matches,
        'accepted_claims': accepted,
        'accepted_proved': sum(1 for v in accepted.values() if v == 'proved'),
        'accepted_refuted': sum(1 for v in accepted.values() if v == 'refuted'),
        'accepted_auxiliary': sum(1 for v in accepted.values() if v == 'auxiliary'),
        'dual_witness_claims': sorted(set(dual_witness_claims)),
        'formal_claims_demoted': len(demotions),
        'demotions': demotions,
    })
    return len(demotions)


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description='Verify Audit.lean via no-network Lean 4.24.0 kernel replay.')
    ap.add_argument('model', type=Path, help='Path to Audit.lean')
    ap.add_argument('--lean', type=Path, required=True, help='Path to lean 4.24.0 binary')
    ap.add_argument('--timeout', type=int, default=120)
    args = ap.parse_args(argv)
    res = verify_lean_file(args.model, args.lean, timeout=args.timeout)
    print(json.dumps(res, indent=2))
    return 0 if res['status'] == 'verified' else 1


if __name__ == '__main__':
    raise SystemExit(main())
