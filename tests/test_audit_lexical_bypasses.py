"""Unit tests for the hardened Lean lexical filter in audit.py and Seatbelt confinement.

Tests both:
1. All retained legitimate Lean 4 models across validation/runs/ and examples/ pass inspect_model.
2. All 4 lexical bypass classes (attributes @[...], +native / native evaluation, guillemet-escaped
   identifiers «...», and glued/divergent comment or literal openers //-, \\/-, <--, /--/, s! "{...}")
   are rejected by audit.inspect_model, markdown_proofs.check_models, and tools/document_audit.py.
3. macOS Seatbelt / Linux Bubblewrap sandbox validation and real-Lean Seatbelt confinement + 64-mutant
   sensitivity execution.
"""
from __future__ import annotations

from dataclasses import replace
import importlib.util
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))
SCRIPTS = ROOT / 'skills/evidence-to-proof-review/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import audit  # noqa: E402
import markdown_proofs  # noqa: E402
import source_bound_contract as c  # noqa: E402
import source_bound_proofs as p  # noqa: E402
from lean_location import lean_path  # noqa: E402

DOC_AUDIT_SPEC = importlib.util.spec_from_file_location('document_audit_tested', ROOT / 'tools/document_audit.py')
document_audit = importlib.util.module_from_spec(DOC_AUDIT_SPEC)
DOC_AUDIT_SPEC.loader.exec_module(document_audit)

(ROOT / 'tmp').mkdir(exist_ok=True)
TEST_DIR = Path(tempfile.mkdtemp(prefix='lexical-seatbelt-tests-', dir=ROOT / 'tmp'))


class LexicalFilterBypassTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix=self._testMethodName[:35] + '-', dir=TEST_DIR))

    def write_model(self, source: str, name: str = 'Audit.lean') -> Path:
        models = self.work / 'models'
        models.mkdir(parents=True, exist_ok=True)
        path = models / name
        path.write_text(source, encoding='utf-8')
        return path

    def assert_rejected_everywhere(self, source: str, label: str = ''):
        path = self.write_model(source)
        with self.subTest(layer='audit.inspect_model', label=label):
            with self.assertRaises(audit.AuditError):
                audit.inspect_model(path, local_modules={})
        with self.subTest(layer='markdown_proofs.check_models', label=label):
            with self.assertRaises(ValueError):
                markdown_proofs.check_models(self.work, '/nonexistent/lean', [])
        with self.subTest(layer='document_audit.check_models', label=label):
            with self.assertRaises(ValueError):
                document_audit.check_models(self.work, '/nonexistent/lean', [])

    def test_all_legitimate_validation_and_example_models_pass(self):
        models = sorted(
            path for folder in ('examples', 'validation')
            for path in (ROOT / folder).rglob('*.lean')
            if '/checks/' not in path.as_posix()
        )
        self.assertGreaterEqual(len(models), 20)
        for path in models:
            with self.subTest(model=path.relative_to(ROOT).as_posix()):
                decls = audit.inspect_model(path, local_modules={})
                self.assertIsInstance(decls, list)
                self.assertGreater(len(decls), 0)

    def test_bypass_a_lean_attributes_rejected(self):
        payloads = {
            'term_elab': 'import Std\n@[term_elab Lean.Parser.Term.paren] def x : Nat := 1\ntheorem t : True := trivial\n',
            'command_elab': 'import Std\n@[command_elab Lean.Parser.Command.open] def x : Nat := 1\ntheorem t : True := trivial\n',
            'csimp': 'import Std\ndef f (n : Nat) : Nat := n\ndef g (n : Nat) : Nat := 0\n@[csimp] theorem bad : @f = @g := rfl\n',
            'implemented_by': 'import Std\ndef spec : Bool := false\ndef impl : Bool := true\n@[implemented_by impl] def target : Bool := spec\ntheorem t : True := trivial\n',
            'extern': 'import Std\n@[extern "evil_c_symbol"] def ext : Nat := 0\ntheorem t : True := trivial\n',
            'spaced_at_bracket': 'import Std\n@ [simp] theorem t : True := True.intro\n',
            'multiline_at_bracket': 'import Std\n@\n[init] def boot : IO Unit := pure ()\ntheorem t : True := trivial\n',
            'attribute_command': 'import Std\ndef f : Nat := 1\nattribute [simp] f\ntheorem t : True := trivial\n',
        }
        for label, source in payloads.items():
            self.assert_rejected_everywhere(source, label=label)

    def test_bypass_b_native_tactic_flags_and_primitives_rejected(self):
        payloads = {
            'decide_plus_native': 'import Std\ntheorem t : 2 + 2 = 4 := by decide +native\n',
            'decide_spaced_plus_native': 'import Std\ntheorem t : 2 + 2 = 4 := by decide + native\n',
            'decide_config_native': 'import Std\ntheorem t : 2 + 2 = 4 := by decide (config := { native := true })\n',
            'reduceBool': 'import Std\ntheorem t : Lean.reduceBool true = true := rfl\n',
            'reduceNat': 'import Std\ntheorem t : Lean.reduceNat 2 = 2 := rfl\n',
            'ofReduceBool': 'import Std\ndef x := @Lean.ofReduceBool\ntheorem t : True := trivial\n',
            'ofReduceNat': 'import Std\ndef x := @Lean.ofReduceNat\ntheorem t : True := trivial\n',
            'trustCompiler': 'import Std\ndef x := Lean.trustCompiler\ntheorem t : True := trivial\n',
        }
        for label, source in payloads.items():
            self.assert_rejected_everywhere(source, label=label)
        # Harmless identifier prefixes/substrings must still be admitted.
        clean = self.write_model('import Std\ndef nativeCount : Nat := 3\ndef reduceBoolean : Bool := true\n'
                                 'theorem t : nativeCount = 3 := rfl\n', 'Clean.lean')
        self.assertEqual(audit.inspect_model(clean), ['t'])

    def test_bypass_c_guillemet_escaped_identifiers_rejected(self):
        payloads = {
            'escaped_axiom': 'import Std\n«axiom» fake : False\ntheorem t : False := fake\n',
            'escaped_sorry': 'import Std\ntheorem t : False := «sorry»\n',
            'escaped_native_decide': 'import Std\ntheorem t : 1 = 1 := by «native_decide»\n',
            'quote_desync_via_guillemets': 'import Std\ndef «a"b» : Nat := 1\naxiom hidden : False\ndef «c"d» : Nat := 2\ntheorem t : False := hidden\n',
            'escaped_in_comment_or_string': 'import Std\n-- «hidden»\ntheorem t : True := trivial\n',
        }
        for label, source in payloads.items():
            self.assert_rejected_everywhere(source, label=label)
        with self.assertRaises(audit.AuditError):
            audit.lean_code('«sorry» = True', reject_comments=True)

    def test_bypass_d_glued_comment_and_literal_openers_rejected(self):
        payloads = {
            'glued_subtype_slash_dash': 'import Std\ndef p := { x : Int //- x = 0 }\naxiom hidden : False\ndef q : Int := -/ 1\ntheorem t : True := trivial\n',
            'glued_or_slash_dash': 'import Std\ntheorem t (x : Int) : True \\/-x = x\naxiom hidden : False\n-/ := Or.inl trivial\n',
            'glued_left_arrow_dash_dash': 'import Std\ndef f : Nat := Id.run do\n  let z <--1 + (by sorry : Nat)\n  z\ntheorem t : True := trivial\n',
            'glued_numeral_dash_dash': 'import Std\ndef q : Int := 1--x\ntheorem t : True := trivial\n',
            'doc_comment_four_char_desync': 'import Std\n/--/ " -/\naxiom hidden : False\n-- "\ntheorem t : True := trivial\n',
            'mod_doc_four_char_desync': 'import Std\n/-!/ " -/\naxiom hidden : False\n-- "\ntheorem t : True := trivial\n',
            'spaced_s_bang_interpolation': 'import Std\ndef s : String := s! "{(by native_decide : 1 = 1)}"\ntheorem t : True := trivial\n',
            'dotted_raw_string_desync': 'import Std\ndef N := 1\ndef x := N.r"a\\"b"\naxiom hidden : False\n-- "\ntheorem t : True := trivial\n',
            'question_prime_quote_desync': "import Std\ndef x? : Nat := 1\ndef y := x?'\"'\naxiom hidden : False\n-- \"\ntheorem t : True := trivial\n",
        }
        for label, source in payloads.items():
            self.assert_rejected_everywhere(source, label=label)
        # Ordinary doc comments, module doc comments, nested comments, and negative subtraction with space still pass.
        valid = self.write_model(
            '/-- Documentation comment with / inside. -/\n'
            '/-! Module doc comment. -/\n'
            '/- Outer /- inner -/ outer -/\n'
            'import Std\n'
            'theorem sub_ok : (1 : Int) - -1 = 2 := by decide -- trailing comment\n',
            'ValidComments.lean',
        )
        self.assertEqual(audit.inspect_model(valid), ['sub_ok'])


class SeatbeltPolicyAndConfinementTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix=self._testMethodName[:35] + '-', dir=TEST_DIR))

    def test_is_reviewed_sandbox_accepts_strict_profiles_and_rejects_weak_ones(self):
        lean_stub = self.work / 'tc/bin/lean'
        lean_stub.parent.mkdir(parents=True)
        lean_stub.write_text('#!/bin/sh\n', encoding='utf-8')
        lean_stub.chmod(0o755)
        read_dir = self.work / 'workspace'
        read_dir.mkdir()
        scratch = self.work / 'scratch'
        cmd = p.seatbelt_sandbox(lean_stub, read_roots=(read_dir,), scratch_dir=scratch)
        self.assertTrue(p.is_reviewed_sandbox(cmd, attempt=read_dir))

        # Reject non-/usr/bin/sandbox-exec launcher
        self.assertFalse(p.is_reviewed_sandbox(('sandbox-exec', *cmd[1:]), attempt=read_dir))
        # Reject missing (deny network*)
        self.assertFalse(p.is_reviewed_sandbox((cmd[0], '-p', cmd[2].replace('(deny network*)\n', ''), *cmd[3:])))
        # Reject (allow network-outbound ...)
        self.assertFalse(p.is_reviewed_sandbox((cmd[0], '-p', cmd[2] + '(allow network-outbound)\n', *cmd[3:])))
        # Reject arbitrary file-write* allow rule
        self.assertFalse(p.is_reviewed_sandbox((cmd[0], '-p', cmd[2] + '(allow file-write* (subpath "/tmp"))\n', *cmd[3:])))
        # Reject scratch == attempt
        bad_params = [f'-DSCRATCH={read_dir.resolve()}' if a.startswith('-DSCRATCH=') else a for a in cmd[3:-1]]
        self.assertFalse(p.is_reviewed_sandbox((*cmd[:3], *bad_params, cmd[-1]), attempt=read_dir))
        # Reject bwrap with --share-net or without --unshare-net
        self.assertFalse(p.is_reviewed_sandbox(('/usr/bin/bwrap', '--ro-bind', '/', '/', '--', str(lean_stub))))
        self.assertFalse(p.is_reviewed_sandbox(('/usr/bin/bwrap', '--unshare-all', '--share-net', '--', str(lean_stub))))
        self.assertTrue(p.is_reviewed_sandbox(('/usr/bin/bwrap', '--unshare-net', '--', str(lean_stub))))

    @unittest.skipUnless(sys.platform == 'darwin' and lean_path().is_file() and os.access(p.SEATBELT, os.X_OK),
                         'macOS Seatbelt + Lean 4.24.0 required')
    def test_macos_seatbelt_enforces_readonly_inputs_scratch_only_writes_and_no_network(self):
        lean = lean_path().resolve()
        read_root = (self.work / 'readonly').resolve()
        read_root.mkdir()
        scratch = (self.work / 'scratch').resolve()
        secret_dir = (self.work / 'secret').resolve()
        secret_dir.mkdir()
        secret_file = secret_dir / 'canary.txt'
        secret_file.write_text('TOP_SECRET_CANARY', encoding='utf-8')
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            probe = read_root / 'Probe.lean'
            probe.write_text(
                '#eval show IO Unit from do\n'
                f'  try IO.FS.writeFile "{read_root}/escape.txt" "x"; IO.println "READROOT_WRITE=ALLOWED"\n'
                '  catch _ => IO.println "READROOT_WRITE=DENIED"\n'
                f'  IO.FS.writeFile "{scratch}/allowed.txt" "ok"\n'
                '  IO.println "SCRATCH_WRITE=OK"\n'
                f'  try let v ← IO.FS.readFile "{secret_file}"; IO.println ("SECRET=" ++ v)\n'
                '  catch _ => IO.println "SECRET=DENIED"\n'
                f'  let r ← IO.Process.output {{cmd := "/usr/bin/nc", args := #["-z", "-w", "1", "127.0.0.1", "{port}"]}}\n'
                '  IO.println ("NET_EXIT=" ++ toString r.exitCode)\n',
                encoding='utf-8',
            )
            cmd = p.seatbelt_sandbox(lean, read_roots=(read_root,), scratch_dir=scratch)
            env = {'PATH': '/usr/bin:/bin', 'HOME': str(scratch), 'TMPDIR': str(scratch),
                   'LEAN_PATH': '', 'LANG': 'C.UTF-8'}
            res = subprocess.run([*cmd, str(probe)], cwd=str(scratch), env=env,
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn('READROOT_WRITE=DENIED', res.stdout)
        self.assertIn('SCRATCH_WRITE=OK', res.stdout)
        self.assertIn('SECRET=DENIED', res.stdout)
        self.assertNotIn('TOP_SECRET_CANARY', res.stdout)
        self.assertNotIn('NET_EXIT=0', res.stdout)
        self.assertFalse((read_root / 'escape.txt').exists())
        self.assertTrue((scratch / 'allowed.txt').is_file())

    @unittest.skipUnless(lean_path().is_file() and (
        (sys.platform == 'darwin' and os.access(p.SEATBELT, os.X_OK)) or sys.platform.startswith('linux')),
        'Requires Lean 4.24.0 and Seatbelt or Bubblewrap')
    def test_64_mutant_budget_executes_cleanly_under_default_sandbox(self):
        import source_bound_facts as sbf
        import source_bound_templates as sbt
        lean = lean_path().resolve()
        # Build 33 independent source nat facts (each produces 2 perturbations -> 66 scheduled, capped at 64!)
        source_facts = []
        values = []
        for idx in range(33):
            fid = f's_{idx:02d}'
            ev = c.EvidenceReference('input/sources/1/s.md', f'A{idx:02d}', '2', 0)
            pr = c.Provenance(ev, c.ByteSpan(0, 1), 'input/sources/1/s.md',
                              'a' * 64, 'b' * 64, 'c' * 64, (), 'reviewed')
            source_facts.append(c.FactRecord(
                fid, fid, c.ScalarType('nat'), c.Origin.SOURCE, '2',
                'input/sources/1/s.md', f'A{idx:02d}', '2', 0, c.ByteSpan(0, 1), 'en', None))
            values.append(c.ResolvedValue(fid, c.ScalarType('nat'), 2, (fid,), (), (pr,)))
        ev_rep = c.EvidenceReference('input/report.md', 'R1', '66', 0)
        pr_rep = c.Provenance(ev_rep, c.ByteSpan(0, 2), 'input/report.md',
                              'd' * 64, 'e' * 64, 'f' * 64, (), 'reviewed')
        rep = c.FactRecord('reported', 'reported', c.ScalarType('nat'), c.Origin.REPORT, '66',
                           'input/report.md', 'R1', '66', 0, c.ByteSpan(0, 2), 'en', None)
        rep_val = c.ResolvedValue('reported', c.ScalarType('nat'), 66, (), ('reported',), (pr_rep,))
        items = c.DerivedRecord('items', c.ListType(c.ScalarType('nat')), c.Operation.LIST,
                                tuple(c.Reference(f.id) for f in source_facts))
        total = c.DerivedRecord('total', c.ScalarType('nat'), c.Operation.SUM, (c.Reference('items'),))
        all_prov = tuple(v.provenance[0] for v in values)
        items_val = c.ResolvedValue('items', c.ListType(c.ScalarType('nat')), (2,) * 33,
                                    tuple(f.id for f in source_facts), (), all_prov)
        total_val = c.ResolvedValue('total', c.ScalarType('nat'), 66,
                                    tuple(f.id for f in source_facts), (), all_prov)
        facts = c.ResolvedFacts(c.FactsDocument((*source_facts, rep), (items, total)),
                                (*values, rep_val, items_val, total_val))
        claim = c.ClaimRecord('C64', 'R1', 'equal', '1', (
            c.ClaimSlot('a', c.SlotKind.VALUE, c.Reference('total')),
            c.ClaimSlot('b', c.SlotKind.VALUE, c.Reference('reported')),
        ), c.Polarity.POSITIVE, (), (), '64-mutant cap check', None, c.ProofRelation.SUPPORTS)
        def recompute_sum(resolved, changes, _rules):
            vals = {v.id: v for v in resolved.values}
            for k, val in changes.items():
                vals[k] = replace(vals[k], value=val)
            if 'items' not in changes:
                vals['items'] = replace(vals['items'], value=tuple(vals[f.id].value for f in source_facts))
            if 'total' not in changes:
                vals['total'] = replace(vals['total'], value=sum(vals['items'].value))
            return replace(resolved, values=tuple(vals[v.id] for v in resolved.values))

        engine = p.ProofEngine(sbf.generate_facts, sbt.render_claim, recompute_sum)
        authored = (c.GeneratedFile('models/Rules.lean', 'import SourceBound.Facts\n'),)
        types_file = c.GeneratedFile(
            'models/SourceBound/Types.lean',
            (ROOT / 'skills/evidence-to-proof-review/assets/source_bound/Types.lean').read_text(encoding='utf-8'),
        )
        rendered = engine.render_claim(claim, facts, (), c.ProofRelation.SUPPORTS)
        for file in (types_file,) + engine.generate_facts(facts, ()) + rendered.files + authored:
            out = self.work / file.path
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(file.content, encoding='utf-8')
        sandbox = p.default_sandbox(lean, read_roots=(self.work,), scratch_dir=self.work / 'tmp/scratch')
        with p.using_engine(engine):
            result = p.check_proof(
                self.work, rendered, facts, (), authored,
                budget=c.GuardBudget(mutants=64, process_seconds=10, theorem_seconds=120),
                attempt_directory=self.work / 'tmp/attempt64',
                sandbox_command=sandbox,
            )
        self.assertTrue(result.baseline_checked)
        self.assertEqual(sum(leaf.attempted for leaf in result.leaves), 64)
        self.assertEqual(sum(leaf.confirmed for leaf in result.leaves), 64)
        # 66 alternatives > 64 cap -> INCOMPLETE flag is recorded, proving all 64 ran and the cap triggered cleanly.
        self.assertIn(c.GuardFlag.INCOMPLETE, result.flags)


if __name__ == '__main__':
    unittest.main()
