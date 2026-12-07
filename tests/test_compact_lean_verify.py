"""Offline unit tests for `compact_lean_verify.py` (lexical filter + Seatbelt Lean 4.24.0 replay)."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evalsuite'))
import compact_lean_verify as clv  # noqa: E402
import run_blind  # noqa: E402


LEAN_CANDIDATE = ROOT / 'tmp/toolchains/lean-4.24.0-darwin_aarch64/bin/lean'
HAS_REAL_LEAN = LEAN_CANDIDATE.is_file() and os.access(str(LEAN_CANDIDATE), os.X_OK) and run_blind.probe_platform_ready()


class CompactLeanFilterTests(unittest.TestCase):
    def test_lexical_filter_rejects_escape_hatches_and_ignores_comments(self):
        clean = (
            '-- sorry axiom native_decide inside a line comment is ignored\n'
            '/- nested /- #eval axiom -/ comment -/\n'
            'def note : String := "sorry native_decide #check"\n'
            'theorem C01_proved : 2 + 2 = 4 := by decide\n'
        )
        _, issues = clv.mask_and_filter_lean(clean)
        self.assertEqual(issues, [])

        for bad in (
            'theorem C01_proved : 1 = 2 := by sorry\n',
            'axiom cheat : False\n',
            'theorem C01_proved : 2 + 2 = 4 := by native_decide\n',
            'import Lean\n',
            'set_option maxHeartbeats 1000\n',
            '#eval 1 + 1\n',
            '@[simp] theorem C01_proved : 1 = 1 := rfl\n',
            'def «bad» : Nat := 1\n',
        ):
            with self.subTest(bad=bad.strip()):
                _, bad_issues = clv.mask_and_filter_lean(bad)
                self.assertTrue(bad_issues, f'expected rejection for {bad!r}')

    def test_arms_compact_loads_without_touching_legacy_arms(self):
        legacy = run_blind.load_arms(ROOT / 'evalsuite/arms.json')
        compact = run_blind.load_arms(ROOT / 'evalsuite/arms-compact.json')
        self.assertIn('skill-lean-compact', compact)
        self.assertTrue(compact['skill-lean-compact']['compact_lean'])
        self.assertEqual(legacy['plain']['fingerprint'], compact['plain']['fingerprint'])
        self.assertEqual(legacy['skill-lean']['fingerprint'], compact['skill-lean']['fingerprint'])
        with run_blind.skill_folder({'id': 'skill-lean-compact', 'compact_lean': True},
                                    ROOT / 'skills/evidence-to-proof-review') as view:
            self.assertTrue((view / 'scripts/preflight_dossier.py').is_file())
            self.assertFalse((view / 'scripts/source_bound_audit.py').exists())


@unittest.skipUnless(HAS_REAL_LEAN, 'requires pinned Lean 4.24.0 and host sandbox')
class CompactLeanReplayTests(unittest.TestCase):
    def test_kernel_replay_and_gating_for_proved_refuted_dual_witness_and_trivial(self):
        lean_src = '''
structure World where
  openingBalance : Int
  hBound : 0 <= openingBalance ∧ openingBalance <= 100

def rev : Int := 10200000
def c1 : Int := 1240000
def c2 : Int := 540000
def noi : Int := rev - c1 - c2

theorem C01_proved : noi = 8420000 := by decide
theorem C02_refuted : ¬ (noi = 8960000) := by decide
theorem C03_witness_true : ∃ w : World, w.openingBalance + 50 >= 100 :=
  ⟨⟨60, by omega⟩, by decide⟩
theorem C03_witness_false : ∃ w : World, ¬ (w.openingBalance + 50 >= 100) :=
  ⟨⟨10, by omega⟩, by decide⟩
theorem C04_proved : True := trivial
theorem C05_witness_true : ∃ w : World, w.openingBalance = 0 :=
  ⟨⟨0, by omega⟩, rfl⟩
'''
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as tmp:
            model = Path(tmp) / 'Audit.lean'
            model.write_text(lean_src, encoding='utf-8')
            rec = clv.verify_lean_file(model, LEAN_CANDIDATE, timeout=120, temp_parent=ROOT / 'tmp')
        self.assertEqual(rec['status'], 'verified', rec.get('detail'))
        self.assertTrue(rec['replay_ok'])
        self.assertTrue(rec['theorems']['C04_proved']['trivial_true'])

        findings = [
            {'claim_id': 'C01', 'semantic_state': 'supported', 'formal_status': 'proved'},
            {'claim_id': 'C02', 'semantic_state': 'refuted', 'formal_status': 'refuted'},
            {'claim_id': 'C03', 'semantic_state': 'undetermined', 'formal_status': 'auxiliary'},
            {'claim_id': 'C04', 'semantic_state': 'supported', 'formal_status': 'proved'},      # trivial True -> demoted!
            {'claim_id': 'C05', 'semantic_state': 'undetermined', 'formal_status': 'auxiliary'}, # single witness only -> demoted!
            {'claim_id': 'C06', 'semantic_state': 'supported', 'formal_status': 'proved'},      # missing theorem -> demoted!
            {'claim_id': 'C07', 'semantic_state': 'supported', 'formal_status': 'not_attempted'},
        ]
        demoted = clv.gate_compact_findings(findings, rec)
        self.assertEqual(demoted, 3)
        by_id = {r['claim_id']: r['formal_status'] for r in findings}
        self.assertEqual(by_id, {
            'C01': 'proved',
            'C02': 'refuted',
            'C03': 'auxiliary',
            'C04': 'blocked',
            'C05': 'blocked',
            'C06': 'blocked',
            'C07': 'not_attempted',
        })
        self.assertEqual(rec['accepted_proved'], 1)
        self.assertEqual(rec['accepted_refuted'], 1)
        self.assertEqual(rec['accepted_auxiliary'], 1)
        self.assertEqual(rec['dual_witness_claims'], ['C03'])


if __name__ == '__main__':
    unittest.main()
