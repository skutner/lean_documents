"""What skill folder each arm is staged: the original arms keep the skill as it was at commit 569a4d89.

The opt-in source-bound profile adds files to `skills/evidence-to-proof-review/` and changes its
`scripts/markdown_audit.py`. These tests stage whole campaigns with stand-in agents, hash the skill
folder each agent would see, and compare it with the stored manifest of the 569a4d89 folder. They need
neither git (except the one test that regenerates the manifest) nor Lean nor a model.
"""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evalsuite'))
sys.path.insert(0, str(ROOT / 'tests'))
import run_blind  # noqa: E402
from evalsuite_campaign_fixture import Campaign, perfect  # noqa: E402
from evalsuite_fidelity_campaign import FamilyCampaign  # noqa: E402

ARMS_FILE = ROOT / 'evalsuite/arms-fidelity.json'
SKILL = ROOT / 'skills/evidence-to-proof-review'
BASELINE = ROOT / 'evalsuite/skill_baseline'
MANIFEST = json.loads((BASELINE / 'manifest.json').read_text(encoding='utf-8'))
COMMIT = '569a4d89f8c9a6013e004f964454c64c390932d1'
AUDIT = 'scripts/markdown_audit.py'
AUDIT_BLOB = '59286045c5ac1dd8aa7c652b5e1089cd381807a2'     # git blob of the original helper at the commit
PRODUCT_AUDIT = 'scripts/audit.py'
PRODUCT_AUDIT_BLOB = 'c2773e7b5aa41b0b0db90f4585c8dc0ea84fa5d0'  # git blob of original audit.py at 569a4d89
BASELINE_RESTORED = (PRODUCT_AUDIT, AUDIT)
PLAIN_ARMS = ('skill-no-lean', 'skill-lean', 'skill-lean-interface')
OPT_IN = 'skill-lean-source-bound'
# SHA-256 of the files of the three original arms, as committed: they must stay byte-identical.
ORIGINAL_FILES = {
    'arms.json': 'b9293ba66c612f108dd7ac535353db3a0fa3efa421eb003283faa16ba2d19562',
    'prompts/task.md': 'a2b829fbbac1ffa16cc709f1d9408676fe6913be8afc3a02ae622db2026ac1ca',
    'prompts/plain.md': 'd0a2e1eea236c34245ec626de4a3d9fd7b01b11d65127743ce858124b671db78',
    'prompts/skill-no-lean.md': 'f83875065995cf9a282128edca543760547ca6f8e9724904f8ad1b3a54c6d612',
    'prompts/skill-lean.md': '620e59f41c429fa719a84c8d0dc9659e425e539804a8473edcc3ddcdcef106ba',
}
TEST_RUN = Path(tempfile.mkdtemp(prefix='evalsuite-source-bound-tests-', dir=ROOT / 'tmp'))


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def folder_files(root):
    """Relative path to SHA-256 for every file below `root`, ignoring the caches the runner never stages."""
    return {path.relative_to(root).as_posix(): sha256(path.read_bytes())
            for path in sorted(Path(root).rglob('*'))
            if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc'}


def profile_files():
    return sorted(name for name in folder_files(SKILL) if run_blind.is_source_bound_path(name))


class BaselineTests(unittest.TestCase):
    def test_original_helper_is_pinned_to_the_git_blob_without_git(self):
        for rel, name, blob in ((AUDIT, 'markdown_audit.py', AUDIT_BLOB),
                                (PRODUCT_AUDIT, 'audit.py', PRODUCT_AUDIT_BLOB)):
            data = (BASELINE / name).read_bytes()
            self.assertEqual(hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest(), blob, name)
            self.assertEqual(sha256(data), MANIFEST['files'][rel], name)
        self.assertEqual(run_blind.SKILL_BASELINE_AUDIT, BASELINE / 'markdown_audit.py')

    def test_manifest_lists_the_original_folder_and_no_profile_file(self):
        self.assertEqual((MANIFEST['commit'], MANIFEST['algorithm'], MANIFEST['schema_version']), (COMMIT, 'sha256', 1))
        self.assertEqual(MANIFEST['folder'], 'skills/evidence-to-proof-review')
        self.assertIn('SKILL.md', MANIFEST['files'])
        self.assertFalse([name for name in MANIFEST['files'] if run_blind.is_source_bound_path(name)])
        for name, digest in MANIFEST['files'].items():
            self.assertRegex(digest, r'^[0-9a-f]{64}$', name)

    def test_profile_files_are_exactly_what_the_checkout_adds(self):
        """Everything the profile added is recognised, and every other file is one the original folder had."""
        current = folder_files(SKILL)
        added = sorted(set(current) - set(MANIFEST['files']))
        expected_added = sorted(profile_files() + [name for name in current if run_blind.is_compact_path(name)])
        self.assertEqual(added, expected_added)
        self.assertTrue({'scripts/source_bound_audit.py', 'references/source-bound.md',
                         'assets/source_bound/Types.lean'} <= set(added))
        changed = sorted(name for name in MANIFEST['files'] if current.get(name) != MANIFEST['files'][name])
        self.assertEqual(changed, sorted(BASELINE_RESTORED), 'only the baseline-preserved scripts differ from 569a4d89')
        for rel, (_, baseline_file) in dict(run_blind.SKILL_BASELINE_FILES).items() if False else [
                (AUDIT, (None, BASELINE / 'markdown_audit.py')), (PRODUCT_AUDIT, (None, BASELINE / 'audit.py'))]:
            self.assertEqual(sha256(baseline_file.read_bytes()), MANIFEST['files'][rel])
            self.assertNotEqual(current[rel], MANIFEST['files'][rel])

    def test_original_files_of_the_three_original_arms_are_unchanged(self):
        for name, digest in ORIGINAL_FILES.items():
            with self.subTest(name=name):
                self.assertEqual(sha256((ROOT / 'evalsuite' / name).read_bytes()), digest)

    @unittest.skipUnless((ROOT / '.git').exists() and shutil.which('git'), 'needs a git checkout (Mac only)')
    def test_manifest_matches_git_ls_tree_and_show(self):
        """Regenerate the manifest from the repository itself, with git, and compare it with the stored one."""
        def git(*args):
            return subprocess.run(['git', '-C', str(ROOT), *args], check=True, capture_output=True).stdout
        commit = git('rev-parse', '--verify', COMMIT + '^{commit}').decode().strip()
        self.assertEqual(commit, COMMIT)
        files = {}
        for entry in git('ls-tree', '-r', '-z', commit, '--', MANIFEST['folder']).split(b'\0'):
            if entry:
                meta, path = entry.split(b'\t', 1)
                self.assertEqual(meta.split()[1], b'blob')
                relative = path.decode().removeprefix(MANIFEST['folder'] + '/')
                files[relative] = sha256(git('show', f'{commit}:{path.decode()}'))
        self.assertEqual(files, MANIFEST['files'])
        blob = git('rev-parse', f'{commit}:{MANIFEST["folder"]}/{AUDIT}').decode().strip()
        self.assertEqual(blob, AUDIT_BLOB)


class StagingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix=self._testMethodName[:35] + '-', dir=TEST_RUN))
        patch = mock.patch.object(run_blind, 'toolchain_python', return_value=None)
        patch.start()
        self.addCleanup(patch.stop)

    def run_campaign(self, campaign, policy=perfect, **options):
        options.setdefault('arms_file', ARMS_FILE)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            code = campaign.run(policy, **options)
        return code, errors.getvalue()

    def staged_skills(self, campaign, **options):
        """Run every skill arm of the fidelity arms file and return what each agent's skill folder held."""
        seen = {}

        def agent(call):
            skill = call['cwd'] / 'skill'
            if skill.is_dir():
                seen.setdefault(call['arm'], []).append((folder_files(skill), run_blind.tree_hash(skill)))
            return perfect(call)
        arms = ','.join(('plain',) + PLAIN_ARMS + (OPT_IN,))
        code, errors = self.run_campaign(campaign, agent, arms=arms, **options)
        self.assertEqual(code, 0, errors)
        return seen

    def test_original_arms_see_the_original_skill_and_the_opt_in_arm_the_profile(self):
        campaign = FamilyCampaign(self.root, dossiers=1, families=['approvals'])
        seen = self.staged_skills(campaign)
        self.assertNotIn('plain', seen, 'the arm without the skill stages no skill folder')
        self.assertEqual(sorted(seen), sorted(PLAIN_ARMS + (OPT_IN,)))
        current = folder_files(SKILL)
        for arm in PLAIN_ARMS:
            with self.subTest(arm=arm):
                self.assertEqual(len(seen[arm]), 2, 'a correct and a mixed report')
                for files, _ in seen[arm]:
                    self.assertEqual(files, MANIFEST['files'], f'{arm} must see the 569a4d89 skill, file for file')
        self.assertEqual(len(seen[OPT_IN]), 2)
        self.assertEqual(seen[OPT_IN][0], seen[OPT_IN][1])
        files, _ = seen[OPT_IN][0]
        self.assertEqual(files, current)
        self.assertEqual(sorted(name for name in files if run_blind.is_source_bound_path(name)), profile_files())
        self.assertTrue(set(profile_files()) <= set(files))
        self.assertNotEqual(files[AUDIT], MANIFEST['files'][AUDIT])
        self.assertNotEqual(files[PRODUCT_AUDIT], MANIFEST['files'][PRODUCT_AUDIT])
        compact_files = [name for name in files if run_blind.is_compact_path(name)]
        self.assertEqual({name for name in files if files[name] != MANIFEST['files'].get(name)},
                         set(profile_files()) | set(compact_files) | set(BASELINE_RESTORED))
        # The campaign records the skill as the original arms saw it, and the whole folder for the opt-in arm.
        stored = json.loads((campaign.out / 'campaign.json').read_text())
        self.assertEqual(stored['skill_sha256'], seen[PLAIN_ARMS[0]][0][1])
        self.assertEqual(stored['skill_source_bound_sha256'], seen[OPT_IN][0][1])
        self.assertNotEqual(stored['skill_sha256'], stored['skill_source_bound_sha256'])

    def test_a_campaign_of_the_original_arms_records_what_it_always_recorded(self):
        campaign = Campaign(self.root, dossiers=1)
        seen = {}

        def agent(call):
            if (call['cwd'] / 'skill').is_dir():
                seen.setdefault(call['arm'], []).append(folder_files(call['cwd'] / 'skill'))
            return perfect(call)
        code, errors = self.run_campaign(campaign, agent, arms_file=run_blind.HERE / 'arms.json')
        self.assertEqual(code, 0, errors)
        self.assertEqual(sorted(seen), ['skill-lean', 'skill-no-lean'])
        for arm, listed in seen.items():
            self.assertEqual(len(listed), 2, arm)
            for files in listed:
                self.assertEqual(files, MANIFEST['files'], arm)
        stored = json.loads((campaign.out / 'campaign.json').read_text())
        self.assertNotIn('skill_source_bound_sha256', stored)
        self.assertEqual(stored['skill_sha256'], run_blind.skill_tree_hash({'skill': True}, SKILL))
        # A campaign that already holds these original arms resumes with the same record and starts nothing.
        calls = len(campaign.calls)
        code, errors = self.run_campaign(campaign, perfect, arms_file=run_blind.HERE / 'arms.json')
        self.assertEqual((code, len(campaign.calls)), (0, calls), errors)

    def test_probe_stages_the_same_skill_as_a_review(self):
        for arm, expected in (('skill-lean', MANIFEST['files']), (OPT_IN, None)):
            with self.subTest(arm=arm):
                campaign = Campaign(self.root / arm, dossiers=1)
                observed = []

                def launch(command, cwd, env, seconds, log):
                    observed.append(folder_files(Path(cwd) / 'skill'))
                    return {'ended': 'exit_0', 'exit_code': 0, 'seconds': 0}
                overrides = {'launch': launch, 'node': 'node', 'ala': {'entry': '/fake/ala.mjs'},
                             'probe': lambda context: [run_blind.probe_arm(context, context['arms'][arm])]}
                with mock.patch.object(run_blind.sys, 'platform', 'linux'), \
                        mock.patch.object(run_blind, 'assert_simulated_agent', return_value='/fake/codex'), \
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    run_blind.main(campaign.argv('probe', arms=arm, arms_file=ARMS_FILE), overrides)
                self.assertEqual(observed, [expected if expected is not None else folder_files(SKILL)])

    def test_opt_in_arm_needs_a_skill_folder_with_the_profile(self):
        campaign = Campaign(self.root, dossiers=1)
        bare = campaign.root / 'skill'
        bare.mkdir()
        (bare / 'SKILL.md').write_text('Test skill\n')
        code, errors = self.run_campaign(campaign, arms=OPT_IN, skill=bare)
        self.assertEqual(code, 1, errors)
        self.assertIn('source_bound', errors)
        self.assertFalse(campaign.calls)

    def test_a_folder_without_the_profile_is_staged_as_it_is(self):
        """An arm that does not opt in never gets a helper substituted into a folder that has no profile."""
        campaign = Campaign(self.root, dossiers=1)
        custom = campaign.root / 'skill'
        (custom / 'scripts').mkdir(parents=True)
        (custom / 'SKILL.md').write_text('Test skill\n')
        (custom / AUDIT).write_text('print("custom helper")\n')
        staged = []
        code, errors = self.run_campaign(
            campaign, lambda call: staged.append(folder_files(call['cwd'] / 'skill')) or perfect(call),
            arms='skill-lean', skill=custom)
        self.assertEqual(code, 0, errors)
        self.assertEqual(staged, [folder_files(custom)] * 2)
        self.assertEqual(staged[0][AUDIT], sha256(b'print("custom helper")\n'))

    def test_view_never_writes_through_a_link_into_the_real_skill(self):
        skill = self.root / 'skill'
        (skill / 'scripts').mkdir(parents=True)
        (skill / 'SKILL.md').write_text('Test skill\n')
        (skill / 'scripts/source_bound_audit.py').write_text('# profile\n')
        outside = self.root / 'outside.py'
        outside.write_text('# not to be touched\n')
        (skill / AUDIT).symlink_to(outside)
        with run_blind.skill_folder({'id': 'skill-lean'}, skill) as view:
            self.assertEqual(sorted(folder_files(view)), ['SKILL.md', AUDIT])
            self.assertFalse((view / AUDIT).is_symlink())
            self.assertEqual((view / AUDIT).read_bytes(), (BASELINE / 'markdown_audit.py').read_bytes())
            view_dir = view.parent
        self.assertFalse(view_dir.exists(), 'the copy is removed after staging')
        self.assertEqual(outside.read_text(), '# not to be touched\n')
        self.assertTrue((skill / 'scripts/source_bound_audit.py').is_file())
        with run_blind.skill_folder({'id': OPT_IN, 'source_bound': True}, skill) as view:
            self.assertEqual(view, skill)

    def test_view_keeps_the_original_file_mode_and_leaves_the_source_alone(self):
        before = folder_files(SKILL)
        with run_blind.skill_folder({'id': 'skill-lean'}, SKILL) as view:
            for name in MANIFEST['files']:
                self.assertEqual(os.stat(view / name).st_mode & 0o777, os.stat(SKILL / name).st_mode & 0o777, name)
        self.assertEqual(folder_files(SKILL), before)


class ArmSpecTests(unittest.TestCase):
    def arms_file(self, **changes):
        root = Path(tempfile.mkdtemp(prefix='arms-', dir=TEST_RUN))
        shutil.copytree(ROOT / 'evalsuite/prompts', root / 'prompts')
        data = json.loads(ARMS_FILE.read_text())
        data['arms'] = [dict(spec, **changes) if spec['id'] == OPT_IN else spec for spec in data['arms']]
        path = root / 'arms.json'
        path.write_text(json.dumps(data))
        return path

    def test_fifth_arm_is_the_lean_arm_plus_the_profile_and_changes_no_other_arm(self):
        original = run_blind.load_arms()
        arms = run_blind.load_arms(ARMS_FILE)
        self.assertEqual(list(arms), ['plain', 'skill-no-lean', 'skill-lean', 'skill-lean-interface', OPT_IN])
        for name, arm in original.items():
            self.assertEqual(arms[name], arm)
            self.assertNotIn('source_bound', arms[name])
        self.assertNotIn('source_bound', arms['skill-lean-interface'])
        fifth, lean = arms[OPT_IN], arms['skill-lean']
        self.assertEqual((fifth['skill'], fifth['lean'], fifth['source_bound']), (True, True, True))
        self.assertNotIn('fidelity_interface', fifth)
        self.assertEqual(fifth['task'], lean['task'])
        self.assertNotEqual(fifth['fingerprint'], lean['fingerprint'])
        prompt = (ROOT / 'evalsuite/prompts/skill-lean-source-bound.md').read_text()
        self.assertTrue(prompt.startswith((ROOT / 'evalsuite/prompts/skill-lean.md').read_text()))
        self.assertIn('--formalization-profile source-bound-v1', prompt)
        self.assertIn('skill/references/source-bound.md', prompt)
        self.assertIn('--formalization-profile', run_blind.instructions(fifth, 30, '/lean'))
        self.assertNotIn('--formalization-profile', run_blind.instructions(lean, 30, '/lean'))

    def test_opt_in_needs_a_boolean_and_both_skill_and_lean(self):
        for changes in ({'source_bound': 'true'}, {'source_bound': 1}, {'lean': False}, {'skill': False}):
            with self.subTest(changes=changes):
                with self.assertRaises(run_blind.RunError):
                    run_blind.load_arms(self.arms_file(**changes))
        self.assertTrue(run_blind.load_arms(self.arms_file())[OPT_IN]['source_bound'])
        self.assertNotIn('source_bound', run_blind.load_arms(self.arms_file(source_bound=False))[OPT_IN])

    def test_profile_paths_are_recognised_exactly(self):
        yes = ['scripts/source_bound_audit.py', 'scripts/source_bound_x.py', 'assets/source_bound',
               'assets/source_bound/Types.lean', 'references/source-bound.md']
        no = ['scripts/markdown_audit.py', 'scripts/source_bound_x.txt', 'scripts/sub/source_bound_x.py',
              'assets/source_bound.lean', 'assets/EvidenceLogic.lean', 'references/source_bound.md',
              'references/formalization.md', 'SKILL.md']
        self.assertEqual([name for name in yes if run_blind.is_source_bound_path(name)], yes)
        self.assertEqual([name for name in no if run_blind.is_source_bound_path(name)], [])

    def test_default_arms_file_auto_selects_fidelity_arms_when_requested_without_changing_fingerprints(self):
        auto_root = Path(tempfile.mkdtemp(prefix='auto-arms-', dir=TEST_RUN))
        campaign = FamilyCampaign(auto_root / 'auto-arms', dossiers=1, families=['approvals'])
        with mock.patch.object(run_blind, 'toolchain_python', return_value=None), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            code = run_blind.main(campaign.argv('plan', arms='skill-lean-interface,skill-lean-source-bound'))
        self.assertEqual(code, 0, errors.getvalue())
        baseline = run_blind.load_arms()
        extended = run_blind.load_arms(ARMS_FILE)
        for name in ('plain', 'skill-no-lean', 'skill-lean'):
            self.assertEqual(baseline[name]['fingerprint'], extended[name]['fingerprint'])


from lean_location import lean_path  # noqa: E402
from types import SimpleNamespace  # noqa: E402


class SourceBoundArchiveTests(unittest.TestCase):
    def test_unverified_formal_claims_are_blocked_and_original_sheet_is_retained(self):
        for workspace_count, checker_available, expected in (
            (0, True, 'missing_workspace'),
            (2, True, 'ambiguous_workspace'),
            (1, False, 'checker_unavailable'),
        ):
            with self.subTest(expected=expected):
                root = Path(tempfile.mkdtemp(prefix='sb-archive-', dir=TEST_RUN))
                campaign = FamilyCampaign(root, dossiers=1, families=['deadlines'])

                def agent(call):
                    for index in range(workspace_count):
                        policy = call['cwd'] / 'work' / str(index) / 'audit-policy.md'
                        policy.parent.mkdir(parents=True)
                        policy.write_text('- Formalization profile: source-bound-v1\n', encoding='utf-8')
                    reply = perfect(call)
                    for row, status in zip(reply['sheet']['claims'], ('proved', 'refuted', 'auxiliary')):
                        row['formal_status'] = status
                    return reply

                with mock.patch.object(run_blind, 'toolchain_python', return_value=None), \
                        mock.patch.object(run_blind, '_real_lean_available', return_value=checker_available), \
                        mock.patch.object(run_blind, '_skill_scripts_module') as checker, \
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
                    code = campaign.run(agent, arms=OPT_IN)
                self.assertEqual(code, 0, errors.getvalue())
                checker.assert_not_called()
                self.assertEqual(len(campaign.units()), 2)
                for unit in campaign.units().values():
                    bundle = campaign.out / OPT_IN / 'runs' / unit['opaque_id']
                    retained = json.loads((bundle / 'agent' / run_blind.SHEET).read_text(encoding='utf-8'))
                    findings = json.loads((bundle / 'findings.json').read_text(encoding='utf-8'))
                    self.assertEqual([row['formal_status'] for row in retained['claims'][:3]],
                                     ['proved', 'refuted', 'auxiliary'])
                    self.assertEqual([row['formal_status'] for row in findings[:3]], ['blocked'] * 3)
                    self.assertEqual(unit['formal_claims_stripped'], 3)
                    check = json.loads((bundle / 'source-bound-verification.json').read_text(encoding='utf-8'))
                    self.assertEqual(check, unit['source_bound_verification'])
                    self.assertEqual((check['status'], check['formal_claims_demoted']), (expected, 3))

    def test_tampered_prepared_case_never_reaches_checker(self):
        for change, expected_path in (
            ('report', 'input/report.md'),
            ('sources', 'source paths or bytes'),
            ('extra_source', 'source paths or bytes'),
            ('extraction', 'Unexpected prepared input'),
            ('staged_case', 'case/report.md'),
            ('symlink', 'Unsafe or unreadable file'),
            ('hardlink', 'Unsafe or unreadable file'),
        ):
            with self.subTest(change=change):
                root = Path(tempfile.mkdtemp(prefix='sb-tampered-', dir=TEST_RUN))
                campaign = FamilyCampaign(root, dossiers=1, families=['deadlines'])
                outside = root / 'outside.md'
                outside.write_text('Outside input\n', encoding='utf-8')

                def agent(call):
                    cwd = call['cwd']
                    workspace = cwd / 'work/submitted'
                    source_dir = workspace / 'input/sources/1'
                    shutil.copytree(cwd / 'case/sources', source_dir)
                    report = workspace / 'input/report.md'
                    shutil.copyfile(cwd / 'case/report.md', report)
                    (workspace / 'audit-policy.md').write_text(
                        '- Formalization profile: source-bound-v1\n', encoding='utf-8')
                    if change == 'report':
                        report.write_text('Changed report\n', encoding='utf-8')
                    if change == 'sources':
                        next(source_dir.rglob('*.md')).write_text('Changed source\n', encoding='utf-8')
                    if change == 'extra_source':
                        (source_dir / 'extra.md').write_text('Extra source\n', encoding='utf-8')
                    if change == 'extraction':
                        (workspace / 'input/extraction-index.md').write_text('Extra record\n', encoding='utf-8')
                    if change == 'staged_case':
                        (cwd / 'case/report.md').write_text('Changed staged report\n', encoding='utf-8')
                    if change == 'symlink':
                        (workspace / 'external.md').symlink_to(outside)
                    if change == 'hardlink':
                        os.link(outside, workspace / 'external.md')
                    reply = perfect(call)
                    reply['sheet']['claims'][0]['formal_status'] = 'proved'
                    return reply

                with mock.patch.object(run_blind, 'toolchain_python', return_value=None), \
                        mock.patch.object(run_blind, '_real_lean_available', return_value=True), \
                        mock.patch.object(run_blind, 'probe_platform_ready', return_value=True), \
                        mock.patch.object(run_blind, '_skill_scripts_module') as checker, \
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
                    code = campaign.run(agent, arms=OPT_IN)
                self.assertEqual(code, 0, errors.getvalue())
                checker.assert_not_called()
                for unit in campaign.units().values():
                    check = unit['source_bound_verification']
                    self.assertIn(expected_path, check['detail'])
                    self.assertEqual(check['status'], 'error' if change in {'symlink', 'hardlink'} else 'input_mismatch')
                    self.assertEqual(check['formal_claims_demoted'], 1)

    def test_credit_requires_the_registered_anchor_status_and_proof_reference(self):
        proof = {'report_anchor': 'A01', 'status': 'proved', 'relation': 'supports',
                 'reference_kind': 'proof', 'proof_reference': 'retained.lean', 'baseline_checked': True}
        cases = {
            'exact': ({}, 'proved'),
            'wrong_anchor': ({'report_anchor': 'A02'}, 'proved'),
            'wrong_relation': ({'relation': 'refutes'}, 'proved'),
            'wrong_status': ({'status': 'refuted', 'relation': 'refutes'}, 'proved'),
            'auxiliary': ({'status': 'auxiliary', 'reference_kind': 'auxiliary'}, 'proved'),
            'missing_proof': ({'proof_reference': None}, 'proved'),
            'blocked_baseline': ({'baseline_checked': False}, 'proved'),
        }
        for case, (changes, submitted) in cases.items():
            with self.subTest(case=case):
                record = {'status': 'checked', 'claim_checks': {'C01': {**proof, **changes}}}
                findings = [{'claim_id': 'C01', 'formal_status': submitted}]
                run_blind.gate_source_bound_findings(findings, {'C01': 'A01'}, record)
                retained = case == 'exact'
                self.assertEqual(findings[0]['formal_status'], submitted if retained else 'blocked')
                self.assertEqual(record['formal_claims_demoted'], int(not retained))


@unittest.skipUnless(lean_path().is_file() and run_blind.probe_platform_ready(),
                     'Requires Lean 4.24.0 and Linux Bubblewrap or macOS Seatbelt')
class SandboxedFormalExecutionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix=self._testMethodName[:35] + '-', dir=TEST_RUN))
        self.real_lean = lean_path().resolve()
        # Copy or hardlink/stage Lean inside an isolated toolchain directory outside REPO so check_layout accepts --lean.
        self.lean_dir = Path(tempfile.mkdtemp(prefix='blind-lean-test-'))
        self.addCleanup(lambda: shutil.rmtree(self.lean_dir, ignore_errors=True))
        toolchain_src = self.real_lean.parent.parent
        for sub in ('bin', 'lib'):
            shutil.copytree(toolchain_src / sub, self.lean_dir / sub, symlinks=True)
        self.lean_bin = self.lean_dir / 'bin/lean'
        patch = mock.patch.object(run_blind, 'toolchain_python', return_value=None)
        patch.start()
        self.addCleanup(patch.stop)

    def test_source_bound_arm_runs_host_sandboxed_formal_checks_and_demotes_unverified_claims(self):
        campaign = FamilyCampaign(self.root / 'sb-campaign', dossiers=1, families=['deadlines'])
        campaign.lean = self.lean_bin
        sys.path.insert(0, str(SKILL / 'scripts'))
        import datetime as _dt
        import re as _re
        import markdown_audit as md
        import source_bound_audit as sb

        def agent(call):
            cwd = call['cwd']
            ws = Path(md.prepare(SimpleNamespace(
                brief=None, report=str(cwd / 'case/report.md'),
                sources=[str(cwd / 'case/sources')], temp_root=str(cwd / 'work'),
                lean_version='4.24.0', formalization_profile='source-bound-v1',
                locale='en', source_locale=[], ocr_language='eng', extract_timeout=10, max_pages=None,
            )))
            report_text = (ws / 'input/report.md').read_text(encoding='utf-8')
            report_passages = md.audit.paragraphs(report_text)
            # Match the plain notice deadline claim: "**Cxx.** The reply deadline for notice Nxx is YYYY-MM-DD."
            claim_pat = _re.compile(r'The reply deadline for notice (N[0-9]+) is ([0-9]{4}-[0-9]{2}-[0-9]{2})\.')
            rep_anchor = notice_id = rep_due = rep_line = None
            for anchor, passage in report_passages.items():
                m = claim_pat.search(passage.strip())
                if m:
                    rep_anchor, notice_id, rep_due, rep_line = anchor, m.group(1), m.group(2), passage.strip()
                    break
            self.assertIsNotNone(rep_anchor, 'Expected a plain reply deadline claim in deadlines report')

            policy_file = next((ws / 'input/sources').rglob('policy.md'))
            policy_rel = policy_file.relative_to(ws).as_posix()
            policy_passages = md.audit.paragraphs(policy_file.read_text(encoding='utf-8'))
            r1_m = _re.search(r'before ([0-9]{4}-[0-9]{2}-[0-9]{2})\. Its reply period is ([0-9]+ days)\.',
                              policy_passages['R-01'])
            r2_m = _re.search(r'on or after ([0-9]{4}-[0-9]{2}-[0-9]{2})\. Its reply period is ([0-9]+ days)\.',
                              policy_passages['R-02'])
            cutoff = r1_m.group(1)

            reg_file = next((ws / 'input/sources').rglob('register.md'))
            reg_rel = reg_file.relative_to(ws).as_posix()
            reg_g01 = md.audit.paragraphs(reg_file.read_text(encoding='utf-8'))['G-01']
            reg_line = next(line for line in reg_g01.splitlines() if f'| {notice_id} |' in line)
            issued_date = _re.search(r'([0-9]{4}-[0-9]{2}-[0-9]{2})', reg_line).group(1)
            use_r1 = issued_date < cutoff
            rule_anchor = 'R-01' if use_r1 else 'R-02'
            rule_quote = policy_passages[rule_anchor]
            days_tok = r1_m.group(2) if use_r1 else r2_m.group(2)

            sb.add_fact(SimpleNamespace(workspace=str(ws), id='start', type='date',
                                        source=reg_rel, anchor='G-01',
                                        quote=reg_line, token=issued_date, occurrence=0,
                                        quote_occurrence=0, unit_source=None))
            sb.add_fact(SimpleNamespace(workspace=str(ws), id='days', type='nat',
                                        source=policy_rel, anchor=rule_anchor,
                                        quote=rule_quote, token=days_tok, occurrence=0,
                                        quote_occurrence=0, unit_source=None))
            sb.add_fact(SimpleNamespace(workspace=str(ws), id='due', type='date',
                                        source='input/report.md', anchor=rep_anchor,
                                        quote=rep_line, token=rep_due, occurrence=0,
                                        quote_occurrence=0, unit_source=None))
            days_int = int(days_tok.split()[0])
            expected_due = (_dt.date.fromisoformat(issued_date) + _dt.timedelta(days=days_int)).isoformat()
            relation = 'supports' if expected_due == rep_due else 'refutes'
            claimed_formal = 'proved' if relation == 'supports' else 'refuted'
            target_cid = next(c_id for c_id, a in run_blind.claim_anchors(report_passages).items() if a == rep_anchor)
            (ws / 'source-bound/claims.md').write_text(
                f'# Source-bound claims\n\n## Claim {target_cid}\nReport-anchor: {rep_anchor}\n'
                f'Shape: date_add\nVersion: 1\nPolarity: positive\nProof-relation: {relation}\n'
                'Rules:\nScope:\nRationale: Compare issued notice date plus policy reply period against reported deadline.\n'
                'Slot start: start\nSlot days: days\nSlot due: due\n',
                encoding='utf-8',
            )
            sb.regenerate(ws)
            ans = perfect(call)['sheet']
            demoted_cid = None
            for item in ans['claims']:
                if item['claim_id'] == target_cid:
                    item['formal_status'] = claimed_formal
                elif demoted_cid is None:
                    # Claim a formal proof on another claim without registering it in source-bound -> must be demoted!
                    demoted_cid = item['claim_id']
                    item['formal_status'] = 'proved'
            return {'sheet': ans}

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            code = campaign.run(agent, arms=OPT_IN)
        self.assertEqual(code, 0, errors.getvalue())
        units = list(campaign.units().values())
        self.assertEqual(len(units), 2)
        for u in units:
            self.assertIn('source_bound_verification', u)
            self.assertEqual(u['source_bound_verification']['status'], 'checked', u['source_bound_verification'])
            verified = u['source_bound_verification']['claims']
            self.assertEqual(len(verified), 1)
            cid, status = next(iter(verified.items()))
            self.assertIn(status, ('proved', 'refuted'))
            replay = u['source_bound_verification']
            self.assertEqual(replay['formal_claims_demoted'], 1)
            self.assertEqual(replay['accepted_proofs'], 1)
            self.assertEqual(replay['mutant_budget'], 64)
            bundle = campaign.out / OPT_IN / 'runs' / u['opaque_id']
            proof = replay['claim_checks'][cid]
            self.assertTrue(proof['matches_report_anchor'])
            self.assertTrue(proof['baseline_checked'])
            self.assertEqual(proof['flags'], [])
            self.assertEqual(proof['relation'], 'supports' if status == 'proved' else 'refutes')
            self.assertTrue((bundle / proof['proof_reference']).is_file())
            self.assertTrue((bundle / proof['baseline_log']).is_file())
            self.assertGreater(proof['mutants_lean_runs'], 0)
            self.assertLessEqual(proof['mutants_lean_runs'], proof['mutants_attempted'])
            self.assertLessEqual(proof['mutants_attempted'], proof['mutants_scheduled'])
            self.assertLess(proof['mutants_lean_runs'], replay['mutant_budget'])
            findings = {f['claim_id']: f['formal_status'] for f in json.loads((bundle / 'findings.json').read_text())}
            self.assertEqual(findings[cid], status)
            other_blocked = [k for k, v in findings.items() if k != cid and v == 'blocked']
            self.assertEqual(len(other_blocked), 1)

        unit = units[0]
        bundle = campaign.out / OPT_IN / 'runs' / unit['opaque_id']
        original_files = folder_files(bundle)
        case_files = {f'case/{path}': digest
                      for path, digest in folder_files(bundle / 'agent/case').items()}
        evidence_bundle = self.root / 'supplemental'
        evidence_bundle.mkdir()
        lean_info = {'path': str(self.lean_bin),
                     'version': subprocess.check_output([self.lean_bin, '--version'], text=True)}
        replay = run_blind.verify_source_bound_submission(
            bundle, lean_info, case_files, [], evidence_bundle=evidence_bundle)
        self.assertEqual(replay['status'], 'checked', replay)
        self.assertEqual(replay['claims'], unit['source_bound_verification']['claims'])
        self.assertEqual(folder_files(bundle), original_files)
        self.assertEqual({path.name for path in evidence_bundle.iterdir()}, {'source-bound-verification'})
        self.assertTrue((evidence_bundle / 'source-bound-verification/results.md').is_file())
        for check in replay['claim_checks'].values():
            self.assertTrue((evidence_bundle / check['proof_reference']).is_file())
            self.assertTrue((evidence_bundle / check['baseline_log']).is_file())

    def test_interface_arm_compiles_valid_candidate_and_scores_under_sandbox_runner(self):
        from evalsuite import fidelity_score as score
        from tests.test_evalsuite_fidelity_score import fixture_submission
        campaign = FamilyCampaign(self.root / 'iface-campaign', dossiers=1, families=['approvals'])
        campaign.lean = self.lean_bin

        def agent(call):
            key = json.loads((campaign.draft / (call['dossier'] + '.json')).read_text())
            source = fixture_submission(score.FAMILIES['approvals'], key,
                                        self.root / ('emit-' + call['cwd'].name), call['variant'])
            dest = call['cwd'] / 'work/fidelity/Candidate.lean'
            dest.parent.mkdir(parents=True)
            dest.write_text(source, encoding='utf-8')
            return perfect(call)

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            code = campaign.run(agent, arms='skill-lean-interface')
        self.assertEqual(code, 0, errors.getvalue())
        for u in campaign.units().values():
            self.assertEqual(u['interface_verification']['status'], 'compiled', u['interface_verification'])
        scored_out = self.root / 'scored'
        runner = score.sandbox_lean_runner(self.real_lean)
        summary = score.score_campaign(campaign.out, campaign.keys, scored_out, runner)
        self.assertEqual(summary['overall']['outcomes'], {'graded': 2})
        self.assertEqual(summary['overall']['fact_accuracy']['rate'], 1.0)
        self.assertEqual(summary['overall']['claim_fidelity']['rate'], 1.0)


if __name__ == '__main__':
    unittest.main()
