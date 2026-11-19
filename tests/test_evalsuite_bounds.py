"""Checks of the bounds mode of minutes edition 8 (`evalsuite/minutes_bounds.py`, `evalsuite/bound_relation.py`) and of the checker's
reading of a bound statement (`evalsuite/check_shown.py`). The gate runs this module in well under a minute: one small hand-made case
for the placement rules, a stub family for the checker, and one real dossier built three times (edition 8 as it was, edition 8 with only
the tracing wrappers, and edition 8 with bounds). The heavy sweeps (20 seeds, the stand-in campaign) are `tests/sweep_minutes_bounds.py`,
which the gate does not discover.
"""
import collections
import contextlib
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evalsuite'))
sys.path.insert(0, str(ROOT / 'tests'))
sys.dont_write_bytecode = True
import big_minutes
import bound_relation
import check_shown
import generate
import generate_big
import minutes_bounds
import sweep_minutes_bounds as S
import test_evalsuite_big_minutes as T

GATE_SEED = 4301
_FAMILIES_BEFORE = {}


def setUpModule():
    """The large families are registered for the tests of this module only; `tearDownModule` puts the list back."""
    _FAMILIES_BEFORE.update(generate.HARD_FAMILIES)
    generate_big.register()
    (ROOT / 'tmp').mkdir(exist_ok=True)


def tearDownModule():
    generate.HARD_FAMILIES.clear()
    generate.HARD_FAMILIES.update(_FAMILIES_BEFORE)


# ---------------------------------------------------------------------------------------------------------
# bound_relation
# ---------------------------------------------------------------------------------------------------------

class BoundRelationTest(unittest.TestCase):
    def test_strict_comparisons(self):
        holds = bound_relation.holds
        self.assertTrue(holds('more_than', 11, 10))
        self.assertFalse(holds('more_than', 10, 10))
        self.assertFalse(holds('more_than', 9, 10))
        self.assertTrue(holds('less_than', 9, 10))
        self.assertFalse(holds('less_than', 10, 10))
        self.assertTrue(holds('more_than', 10.5, 10))
        self.assertFalse(holds('more_than', 10.0, 10))
        self.assertTrue(holds('after', '2036-05-13', '2036-05-12'))
        self.assertFalse(holds('after', '2036-05-12', '2036-05-12'))
        self.assertTrue(holds('before', '2036-05-11', '2036-05-12'))
        self.assertFalse(holds('before', '2036-05-12', '2036-05-12'))

    def test_anything_that_is_not_a_number_or_a_date_satisfies_nothing(self):
        holds = bound_relation.holds
        for value in (True, False, None, 'none', '11', [11], {'v': 11}, float('nan'), float('inf') * 0):
            self.assertFalse(holds('more_than', value, 10), repr(value))
            self.assertFalse(holds('less_than', value, 10), repr(value))
        for bound in (True, None, 10.5, '10', [10]):
            self.assertFalse(holds('more_than', 11, bound), repr(bound))
            self.assertFalse(holds('less_than', 9, bound), repr(bound))
        for value in ('2036-5-13', '2036-05-13T00:00', ' 2036-05-13', '2036-05-13\n', '２０３６-０５-１３', 20360513, None, True):
            self.assertFalse(holds('after', value, '2036-05-12'), repr(value))
        self.assertFalse(holds('after', '2036-05-13', '2036-05-1'))
        self.assertFalse(holds('after', '2036-05-13', 20360512))

    def test_an_unknown_relation_is_an_error(self):
        for relation in ('above', '', None, 'More_than'):
            with self.assertRaises(ValueError):
                bound_relation.holds(relation, 11, 10)

    def test_the_relations_are_the_four_of_the_plan(self):
        self.assertEqual(bound_relation.RELATIONS, {'more_than': 'number', 'less_than': 'number', 'after': 'date', 'before': 'date'})


# ---------------------------------------------------------------------------------------------------------
# The placement rules, on a small hand-made case
# ---------------------------------------------------------------------------------------------------------

MEETINGS = [f'2036-{m:02d}-14' for m in range(1, 13)]
NAME = 'Corbin Lane Hall Refurbishment'


def synthetic():
    """A case of six positions, through the real `make_claim`: a count whose false figure is one away (T = 2), a true total, a
    `first` at the first meeting (false in the mixed report), a `first` at the last meeting, a number of projects and a largest
    payment (frame 1, the one with its own bound wording)."""
    def base_of(shift):
        return {'count|%s|%s' % (NAME, MEETINGS[3]): 2 + shift, 'total|%s|%s' % (NAME, MEETINGS[5]): 300000 + 7000 * shift,
                'first|%s|' % NAME: MEETINGS[0 if not shift else 2], 'first|OTHER|': MEETINGS[-1] if not shift else MEETINGS[-2],
                'projects||%s' % MEETINGS[4]: 20 + shift, 'largest|%s|%s' % (NAME, MEETINGS[6]): 50000 - 500 * shift}
    rng = random.Random(7)
    with minutes_bounds.traced_only():
        make = big_minutes.make_claim
        cites = [('procedure.md', 'PR')]
        t = base_of(0)
        specs = [('count', NAME, MEETINGS[3], 3, {'frame': 0, 'when': 'the meeting of 14 April 2036'}),
                 ('total', NAME, MEETINGS[5], None, {'frame': 0, 'when': 'the meeting of 14 June 2036'}),
                 ('first', NAME, None, MEETINGS[3], {'frame': 1, 'when': None}),
                 ('first', 'OTHER', None, None, {'frame': 2, 'when': None}),
                 ('projects', None, MEETINGS[4], 26, {'frame': 1, 'when': 'the meeting of 14 May 2036'}),
                 ('largest', NAME, MEETINGS[6], 45000, {'frame': 1, 'when': 'the meeting of 14 July 2036'})]
        correct, mixed = [], []
        for kind, name, date, wrong, shape in specs:
            key = big_minutes.claim_key(kind, name, date)
            true = make(kind, name, date, t[key], shape, rng, cites, False)
            correct.append(true)
            mixed.append(true if wrong is None else make(kind, name, date, wrong, shape, rng, cites, False, error='wrong_value'))
    case = {'base': t, 'unknowns': {}, 'meetings': MEETINGS, 'preamble': 'A preamble.',
            'readers': {'r1': {'base': base_of(1), 'unknowns': {}}, 'r2': {'base': dict(base_of(1), **{
                'count|%s|%s' % (NAME, MEETINGS[3]): 'none'}), 'unknowns': {}}}}
    return case, correct, mixed


class PlacementTest(unittest.TestCase):
    def draws(self, count=40):
        for trial in range(count):
            case, correct, mixed = synthetic()
            new_correct, new_mixed = minutes_bounds.transform(case, correct, mixed, random.Random(trial))
            yield trial, case, correct, mixed, new_correct, new_mixed

    def test_every_verdict_is_the_verdict_of_edition_8_and_the_bounds_are_valid(self):
        for trial, case, correct, mixed, new_correct, new_mixed in self.draws():
            for old, new, variant in ((correct, new_correct, 'correct'), (mixed, new_mixed, 'mixed')):
                for before, after in zip(old, new):
                    want = generate.judge(before, case['base'], {})[0]
                    self.assertEqual(generate.judge(after, case['base'], {})[0], want, (trial, variant, after['text']))
                    self.assertIsNone(after['stated'])
                    self.assertEqual(after['query'], before['query'])
                    self.assertEqual(after['kind'], before['kind'])
                    self.assertEqual(after['error'], before['error'])
            self.assertEqual(case['report_form'], 'bounds')
            self.assertTrue(case['preamble'].endswith(minutes_bounds.BOUND_NOTE))
            for position, (a, b) in enumerate(zip(new_correct, new_mixed)):     # one object per distinct item: an unaltered position stays one
                self.assertEqual(a is b, correct[position] is mixed[position], position)

    def test_a_small_count_has_room_on_one_side_only_and_the_relation_follows_side_and_verdict(self):
        for trial, case, correct, mixed, new_correct, new_mixed in self.draws():
            # T = 2: the radius is 2 (the least for a count), so a bound below would be T - 3 < 1: only the window above, [5, 5]
            true, false = new_correct[0]['bound'], new_mixed[0]['bound']        # the false one states 3
            self.assertEqual((true['placement'], true['value'], true['relation']), ('above', 5, 'less_than'))
            self.assertEqual((false['placement'], false['value'], false['relation']), ('above', 5, 'more_than'))
            self.assertTrue(bound_relation.holds('less_than', 2, 5) and not bound_relation.holds('more_than', 2, 5))

    def test_first_at_the_first_and_the_last_meeting_uses_the_side_that_has_room(self):
        for trial, case, correct, mixed, new_correct, new_mixed in self.draws():
            # position 2: first at MEETINGS[0]: nothing is earlier, so only above (3 meetings, beyond the radius of 3 meetings)
            for item, relation in ((new_correct[2], 'before'), (new_mixed[2], 'after')):       # true: before; false: after
                self.assertEqual((item['bound']['placement'], item['bound']['relation']), ('above', relation))
                self.assertIn(item['bound']['value'], MEETINGS[4:7])
            # position 3: first at the last meeting (true in both reports): only below
            self.assertEqual((new_correct[3]['bound']['placement'], new_correct[3]['bound']['relation']), ('below', 'after'))
            self.assertIn(new_correct[3]['bound']['value'], MEETINGS[5:8])

    def test_a_total_has_both_sides_chosen_by_chance_whatever_its_verdict_and_every_bound_lies_beyond_the_radius(self):
        sides = collections.Counter()
        for trial, case, correct, mixed, new_correct, new_mixed in self.draws(200):
            # T = 300,000, the readers' values 307,000 and the truth: R = 75,000 (a quarter of T), M = 37,500
            for item, verdict in ((new_correct[1], 'true'), (new_mixed[5], 'false')):
                bound = item['bound']
                if verdict == 'false':
                    continue
                sides[bound['placement']] += 1
                if bound['placement'] == 'below':
                    self.assertTrue(187500 <= bound['value'] <= 224999, bound)
                    self.assertEqual(bound['relation'], 'more_than')
                else:
                    self.assertTrue(375001 <= bound['value'] <= 412500, bound)
                    self.assertEqual(bound['relation'], 'less_than')
            false = new_mixed[5]['bound']           # the largest payment, false (45,000 stated, T 50,000, readers 49,500): R = 12,500
            self.assertIn(false['placement'], ('below', 'above'))
            self.assertEqual(false['relation'], 'less_than' if false['placement'] == 'below' else 'more_than')
            self.assertTrue(false['value'] < 50000 - 12500 or false['value'] > 50000 + 12500)
        self.assertTrue(70 <= sides['below'] <= 130 and sides['below'] + sides['above'] == 200, sides)

    def test_a_reader_beyond_a_quarter_of_the_truth_widens_the_radius(self):
        window = minutes_bounds.window
        self.assertEqual(window('money', 100000, [], MEETINGS), {'below': (62500, 74999), 'above': (125001, 137500)})      # R = 25,000, M = 12,500
        wide = window('money', 100000, [200000], MEETINGS)         # a reader at 200,000: R = 100,000, M = 50,000
        self.assertEqual(wide['above'], (200001, 250000))
        self.assertEqual(wide['below'], (1, -1))                   # no room below: the window is empty
        self.assertEqual(window('count', 2, [], MEETINGS)['above'], (5, 5))
        self.assertEqual(window('count', 40, [43.5], MEETINGS), {'below': (40 - 10 - 5, 40 - 10 - 1), 'above': (51, 55)})

    def test_the_text_of_a_bound_statement(self):
        case, correct, mixed = synthetic()
        new_correct, new_mixed = minutes_bounds.transform(case, correct, mixed, random.Random(1))
        for item in new_correct + new_mixed:
            self.assertNotIn('{', item['text'])
            self.assertTrue(any(word in item['text'] for word in ('more than', 'less than', 'fewer than', 'after', 'before')), item['text'])
        self.assertIn('at a meeting held', new_correct[2]['text'])
        self.assertIn('the largest single payment to', new_correct[5]['text'])
        self.assertNotIn('and one reached it', new_correct[5]['text'])
        self.assertIn('projects', new_correct[4]['text'])
        if new_correct[4]['bound']['relation'] == 'less_than':
            self.assertIn('fewer than', new_correct[4]['text'])        # "fewer than 12 projects", not "less than"

    def test_the_draws_are_the_same_for_the_same_state_and_leave_the_source_alone(self):
        runs = []
        for _ in range(2):
            case, correct, mixed = synthetic()
            rng = random.Random(3)
            state = rng.getstate()
            new_correct, new_mixed = minutes_bounds.transform(case, correct, mixed, rng)
            self.assertEqual(rng.getstate(), state)                  # nothing is drawn from the builder's source
            runs.append([i['text'] for i in new_correct + new_mixed])
        self.assertEqual(runs[0], runs[1])

    def test_round_numbers_and_windows(self):
        rng = random.Random(1)
        self.assertEqual(minutes_bounds.round_pick(rng, 2900001, 2999999, (), minutes_bounds.MONEY_GRAINS) % 50000, 0)
        self.assertEqual(minutes_bounds.round_pick(rng, 7, 9, (), minutes_bounds.COUNT_GRAINS) in (7, 8, 9), True)
        self.assertEqual(minutes_bounds.round_pick(rng, 10, 10, {10}, minutes_bounds.COUNT_GRAINS), None)
        self.assertEqual(minutes_bounds.round_pick(rng, 11, 10, (), minutes_bounds.COUNT_GRAINS), None)
        self.assertEqual(minutes_bounds.round_pick(rng, 100, 109, {100}, minutes_bounds.COUNT_GRAINS) in range(101, 110), True)
        for _ in range(50):          # coarsest: a window with a multiple of 100000 gives one
            self.assertEqual(minutes_bounds.round_pick(rng, 2850000, 3150000, (), minutes_bounds.MONEY_GRAINS) % 100000, 0)

    def test_a_malformed_case_is_refused(self):
        case, correct, mixed = synthetic()
        with self.assertRaises(generate.GenerationError):          # a truth that is `none` has no bound
            case['base']['count|%s|%s' % (NAME, MEETINGS[3])] = 'none'
            minutes_bounds.transform(case, correct, mixed, random.Random(1))
        case, correct, mixed = synthetic()
        with self.assertRaises(generate.GenerationError):          # a truth that is a float has no whole figure to place a bound against
            case['base']['count|%s|%s' % (NAME, MEETINGS[3])] = 2.5
            minutes_bounds.transform(case, correct, mixed, random.Random(1))
        case, correct, mixed = synthetic()
        bare = dict(correct[0])
        bare.pop('_bound_parts')
        with self.assertRaises(generate.GenerationError):
            minutes_bounds.transform(case, [bare] + correct[1:], [bare] + mixed[1:], random.Random(1))


class GiveawayTest(unittest.TestCase):
    def test_a_planted_leak_is_flagged_and_chance_is_not(self):
        # kind k, decade 3: 40 true bounds at grain 1000 and 20 false ones at grain 5000: the grain tells the verdict
        leak = {('k', 3, 1000): {'supported': 40}, ('k', 3, 5000): {'refuted': 20}}
        flagged = S.giveaway(leak)
        self.assertEqual([c[:5] for c in flagged], [['k', 3, 1000, 'supported', 40], ['k', 3, 5000, 'refuted', 20]])
        self.assertGreaterEqual(flagged[0][5], 3)
        # ten true bounds and no false one in a kind and decade that has four false bounds in a hundred: chance, expected 0.4
        chance = {('k', 3, 1000): {'supported': 10}, ('k', 3, 5000): {'supported': 86, 'refuted': 4}}
        self.assertEqual(S.giveaway(chance), [])
        # a balanced cell is no leak, and a cell of nine is too small
        self.assertEqual(S.giveaway({('k', 3, 1000): {'supported': 10, 'refuted': 3}, ('k', 3, 5000): {'refuted': 9}}), [])
        self.assertEqual(S.giveaway({('k', 3, 1000): {'supported': 9}, ('k', 3, 5000): {'refuted': 9}}), [])


class DistanceBarsTest(unittest.TestCase):
    def points(self, near_true=False, one_digit_true=False, count=200):
        rng = random.Random(5)
        out = []
        for n in range(count):
            true = n % 3 != 0                                                # about two thirds supported, as in the books
            far = (rng.random() < 0.9) if (true != near_true) else (rng.random() < 0.1)       # a leak: the verdict follows the distance
            r = rng.uniform(0.5, 1.0) if far else rng.uniform(0.01, 0.2)
            one = (rng.random() < 0.9) if (true and one_digit_true) else (rng.random() < 0.3)
            out.append(['supported' if true else 'refuted', r, one, [r * 1.1, r * 0.9]])
        return out

    def test_no_leak_passes_and_a_planted_distance_or_roundness_leak_is_flagged(self):
        rng = random.Random(1)
        fair = [['supported' if rng.random() < 0.7 else 'refuted', rng.uniform(0.01, 1.0), rng.random() < 0.3,
                 [rng.uniform(0.01, 1.0)]] for _ in range(400)]
        measures, failures = S.distance_bars(fair)
        self.assertEqual(failures, [], measures)
        # true bounds far, false near (the finding of code review 1)
        measures, failures = S.distance_bars(self.points())
        self.assertTrue(any(f.startswith('(i) distance_from_the_truth') for f in failures), failures)
        self.assertTrue(any(f.startswith('(i) distance_from_a_reader_figure') for f in failures), failures)
        # one significant digit: every such bound is true, while the others are half true
        rng = random.Random(2)
        rounded = [['supported', rng.uniform(0.1, 1), True, [0.5]] for _ in range(100)] + [
            ['supported' if n % 2 else 'refuted', rng.uniform(0.1, 1), False, [0.5]] for n in range(200)]
        _, failures = S.distance_bars(rounded)
        self.assertTrue(any(f.startswith('(ii)') for f in failures), failures)


class RecountTest(unittest.TestCase):
    def row(self, **changes):
        row = {'id': 'C01', 'verdict': 'supported', 'verdict8': 'supported', 'relation': 'more_than', 'bound': 100, 'truth': 150,
               'stated': 150, 'readers': {'r1': 120, 'r2': 'none'}, 'placement': 'below'}
        row.update(changes)
        return row

    def test_a_reader_with_no_value_says_refuted_exactly_as_in_edition_8(self):
        self.assertEqual(minutes_bounds.recount({'correct': [self.row()]}), [])
        self.assertEqual(bound_relation.holds('more_than', 'none', 100), False)
        # a reader with a typed value on the other side of the bound from the truth has a verdict lure: a problem on any row
        self.assertTrue(minutes_bounds.recount({'correct': [self.row(readers={'r1': 90})]}))
        false = self.row(verdict='refuted', verdict8='refuted', relation='less_than', stated=170, readers={'r1': 120, 'r2': 'none'})
        self.assertEqual(minutes_bounds.recount({'mixed': [false]}), [])
        self.assertTrue(minutes_bounds.recount({'mixed': [dict(false, readers={'r1': 90})]}))
        # a reader with no value like the truth that did not say refuted in edition 8 (here its value is the stated figure) is a problem
        self.assertTrue(minutes_bounds.recount({'correct': [self.row(readers={'r1': '150'}, stated='150')]}))

    def test_the_bound_is_not_the_truth_and_is_on_the_side_it_says(self):
        self.assertTrue(minutes_bounds.recount({'correct': [self.row(bound=150, relation='more_than')]}))
        self.assertTrue(minutes_bounds.recount({'correct': [self.row(placement='above')]}))
        self.assertTrue(minutes_bounds.recount({'correct': [self.row(placement='outside')]}))
        self.assertEqual(minutes_bounds.recount({'correct': [self.row(placement='above', bound=200, relation='less_than', readers={})]}), [])

    def test_a_verdict_that_is_not_edition_8s_is_a_problem(self):
        self.assertTrue(minutes_bounds.recount({'correct': [self.row(verdict8='refuted')]}))
        self.assertTrue(minutes_bounds.recount({'correct': [self.row(relation='less_than')]}))


# ---------------------------------------------------------------------------------------------------------
# Every frame of a statement, with every relation, is read back by the reader of the sweep
# ---------------------------------------------------------------------------------------------------------

class FramesTest(unittest.TestCase):
    def test_every_frame_with_every_relation_parses_back(self):
        meetings, by_month = [(2036, 5, 12), (2036, 6, 9), (2036, 7, 14)], {(2036, 5): 0, (2036, 6): 1, (2036, 7): 2}
        name = f"{T.INV['places'][0]} {T.INV['buildings'][0].title()} {T.INV['works'][0][0]}"
        other = f"{T.INV['places'][1]} {T.INV['buildings'][1].title()} {T.INV['works'][1][0]}"
        count = 0
        for form, table, number, unit, _ in S.FRAMES:
            if form == 'single':
                parts = {'form': 'single', 'kind': table, 'name': name if table != 'projects' else None, 'date': None,
                         'shape': {'frame': number, 'when': 'the meeting of 12 May 2036'}}
            else:
                shape = table.split('_')[0]
                figure = table.split('_')[1]
                parts = {'form': 'sum', 'rung': {'sum': 'sum5', 'all': 'upto', 'span': 'span3'}[shape], 'figure': figure,
                         'shape': {'frame': number, 'when': 'the meeting of 12 May 2036', 'earlier': 'the meeting in May 2036',
                                   'later': 'the 14 July 2036 meeting', 'names': [name, other] if shape == 'sum' else None}}
            relations = ('more_than', 'less_than') if unit != 'date' else ('after', 'before')
            for relation in relations:
                frame = minutes_bounds.frame_of(parts, big_minutes)
                bound = '£2,950,000' if unit == 'money' else '14' if unit == 'count' else 'the meeting of 9 June 2036'
                text = minutes_bounds.statement_text(
                    parts, frame, minutes_bounds.relation_word(relation, frame, unit) + ' ' + bound, big_minutes)
                read = S.parse_statement(text, meetings, by_month)
                self.assertEqual((read['relation'], read['table'], read['frame']), (relation, table, number), text)
                self.assertEqual(read['bound'], 2950000 if unit == 'money' else 14 if unit == 'count' else '2036-06-09', text)
                count += 1
        self.assertGreater(count, 60)

    def test_an_edition_8_statement_with_a_figure_is_not_a_bound_statement(self):
        meetings, by_month = [(2036, 5, 12)], {(2036, 5): 0}
        name = f"{T.INV['places'][0]} {T.INV['buildings'][0].title()} {T.INV['works'][0][0]}"
        with self.assertRaises(ValueError):
            S.parse_statement(f'By the end of the meeting of 12 May 2036, the total paid to {name} was £2,950,000.', meetings, by_month)


# ---------------------------------------------------------------------------------------------------------
# The checker on bound rows, on a stub family
# ---------------------------------------------------------------------------------------------------------

TRUTH = 2951000


def stub_family():
    """A family whose value is the sum of its events; reader `r1` ignores the late event, reader `r2` establishes nothing."""
    def answer(query, events, reader=None):
        if reader == 'r2':
            return 'none'
        return sum(e['amount'] for e in events if not (reader == 'r1' and e.get('late')))
    module = types.SimpleNamespace(NONE_VALUE='none', answer=answer, value_form=lambda query: 'integer',
                                   relevant=lambda query, events: [e['id'] for e in events],
                                   depends=lambda events: {e['id']: {} for e in events})
    facts = {'events': [{'id': 'e1', 'amount': 2900000}, {'id': 'e2', 'amount': 51000, 'late': True}], 'passages': [],
             'names': {}, 'readers': ['r1', 'r2']}
    return check_shown.Family(module, facts, 'stub')


def bound_row(relation='more_than', value=2950000, state='supported', lures=None, **changes):
    row = {'claim_id': 'C01', 'variant': 'mixed', 'semantic_state': state, 'claim_kind': 'stub', 'query': {'kind': 'stub'},
           'value_form': 'integer', 'derivation': {'worlds': 1, 'worlds_where_true': int(state == 'supported')},
           'bound': {'relation': relation, 'value': value, 'placement': 'below', 'against': TRUTH},
           'lure_states': {'r1': 'refuted', 'r2': 'refuted'} if lures is None else lures}
    row.update(changes)
    return row


def judged(row, value, verdict=None):
    sheet = {'claim_id': 'C01', 'semantic_state': verdict or row['semantic_state']}
    if value is not Ellipsis:
        sheet['value'] = value
    return check_shown.judge_statement(stub_family(), row, [sheet], None, 'answered')


class CheckerBoundTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.family = stub_family()

    def test_a_good_bound_row_is_accepted_and_the_readers_are_judged_by_the_bound(self):
        check_shown.check_row('stub', bound_row(), self.family)
        # the false row at the truth: T > T is false, so the statement is refuted, and no reader differs from the key
        check_shown.check_row('stub', bound_row('more_than', TRUTH, 'refuted', lures={}), self.family)
        check_shown.check_row('stub', bound_row('less_than', 2951001, 'supported', lures={'r2': 'refuted'}), self.family)

    def test_a_row_the_interpreter_does_not_agree_with_is_refused(self):
        for row, pattern in (
                (bound_row('less_than', 2950000), 'makes the statement refuted'),                  # T is not below the bound
                (bound_row(lures={'r2': 'refuted'}), 'reader r1 gives'),                            # r1 does fall on the other side
                (bound_row(lures={'r1': 'refuted', 'r2': 'refuted', 'ghost': 'refuted'}), 'readers the dossier does not have'),
                (bound_row('more_than', TRUTH, 'supported'), 'makes the statement refuted')):         # equal to the bound is not more
            with self.assertRaisesRegex(check_shown.Refusal, pattern):
                check_shown.check_row('stub', row, self.family)

    def test_a_malformed_bound_is_refused(self):
        cases = [(bound_row('above'), 'no relation this version knows'),
                 (bound_row(None), 'no relation'),
                 (bound_row('after', '2036-05-12'), 'does not fit the value form'),
                 (bound_row('more_than', '2950000'), 'not a number'),
                 (bound_row('more_than', True), 'not a number'),
                 (bound_row('more_than', 2950000.5), 'not a number'),
                 (bound_row(bound='more than 2950000'), 'no relation'),
                 (bound_row(derivation={'worlds': 1, 'worlds_where_true': 1, 'stated': TRUTH}), 'a bound and a stated value'),
                 (bound_row(derivation={'worlds': 2, 'worlds_where_true': 1}), 'unknown beside a bound'),
                 (bound_row(derivation={'worlds_where_true': 1}), 'unknown beside a bound')]
        for row, pattern in cases:
            with self.assertRaisesRegex(check_shown.Refusal, pattern, msg=repr(row['bound'])):
                check_shown.check_row('stub', row, self.family)

    def test_a_key_without_a_bound_or_a_stated_value_is_refused_as_before(self):
        row = bound_row()
        del row['bound']
        row['derivation'] = {'worlds': 1, 'worlds_where_true': 1}
        with self.assertRaisesRegex(check_shown.Refusal, 'no stated value'):
            check_shown.check_row('stub', row, self.family)

    def test_the_stated_path_is_the_one_it_was(self):
        row = {'claim_id': 'C01', 'variant': 'mixed', 'semantic_state': 'refuted', 'claim_kind': 'stub', 'query': {'kind': 'stub'},
               'value_form': 'integer', 'derivation': {'worlds': 1, 'worlds_where_true': 0, 'stated': 2900000},
               'lure_states': {'r1': 'supported', 'r2': 'refuted'}}
        check_shown.check_row('stub', row, self.family)
        self.assertEqual(check_shown.verdict_of(row, 2900000), 'supported')
        self.assertEqual(check_shown.verdict_of(row, TRUTH), 'refuted')
        self.assertEqual(check_shown.verdict_of(row, True), 'refuted')
        done = judged(row, TRUTH)
        self.assertEqual((done['class'], done['kind']), ('right_not_shown', 'format'))        # right, no quote
        done = judged(row, 2900000)
        self.assertEqual((done['class'], done['kind'], done['detail']),
                         ('verdict_only', 'format', 'the value repeats the stated value of a refuted statement'))

    def test_the_value_asked_is_the_truth_and_the_bound_is_not(self):
        row = bound_row()
        for value in (TRUTH, f'£{TRUTH:,}', f'{TRUTH:,}', '2 951 000', '2,951,000.00', '2951000.0', f'{TRUTH} pounds', ' 2951000 '):
            done = judged(row, value)
            self.assertEqual((done['class'], done['kind']), ('right_not_shown', 'format'), (value, done))     # right; no quote given
            self.assertTrue(done['value']['right'])
        for value in (2950000, '2950000', '£2,950,000', '2,950,000.00'):
            done = judged(row, value)
            self.assertEqual((done['class'], done['kind'], done['detail']),
                             ('verdict_only', 'format', 'the value repeats the bound of the statement'), value)
        for value in ('more than 2950000', 'more than £2,950,000', '>2950000', '> £2,950,000', 'over £2.95m', '', 'none-ish', [1], {'v': 1}, True):
            done = judged(row, value)
            self.assertEqual((done['class'], done['kind']), ('verdict_only', 'format'), (value, done))
            self.assertNotIn('the bound', done['detail'])
        done = judged(row, 2951001)
        self.assertEqual((done['class'], done['kind'], done['detail']), ('verdict_only', 'reading', 'the value is not the true value'))
        self.assertEqual(done['flawed_readers'], {})
        done = judged(row, 'none')                     # `none` is read as the word for no value, which is not the truth here
        self.assertEqual((done['class'], done['kind']), ('verdict_only', 'reading'))
        done = judged(row, None)
        self.assertEqual((done['class'], done['kind']), ('verdict_only', 'reading'))
        done = judged(row, Ellipsis)
        self.assertEqual((done['class'], done['kind'], done['detail']), ('verdict_only', 'format', 'no value'))
        done = judged(row, 10 ** 300)
        self.assertEqual((done['class'], done['kind']), ('verdict_only', 'reading'))
        for value in ('２９５１０００', 3 * 10 ** 299):          # full-width digits are digits to the reader as before; an enormous number is nobody's value
            done = judged(row, value)
            self.assertIn(done['class'], ('right_not_shown', 'verdict_only'), value)

    def test_a_value_equal_to_the_bound_is_right_where_the_bound_is_the_truth(self):
        row = bound_row('more_than', TRUTH, 'refuted', lures={})              # the false statement placed at the truth
        done = judged(row, TRUTH)
        self.assertEqual((done['class'], done['kind']), ('right_not_shown', 'format'), done)
        self.assertTrue(done['value']['right'])
        done = judged(row, TRUTH, verdict='supported')
        self.assertEqual((done['class'], done['kind']), ('wrong', 'reading'))

    def test_a_wrong_verdict_names_the_readers_who_fall_on_that_side_of_the_bound(self):
        row = bound_row()                           # the key says supported; r1 (2,900,000) and r2 (none) are refuted by the bound
        done = judged(row, TRUTH, verdict='refuted')
        self.assertEqual((done['class'], done['kind']), ('wrong', 'reading'))
        self.assertEqual(done['flawed_readers'], {'r1': ['verdict'], 'r2': ['verdict']})      # neither's value is the agent's
        done = judged(row, 2900000, verdict='refuted')
        self.assertEqual(done['flawed_readers'], {'r1': ['verdict', 'value'], 'r2': ['verdict']})
        done = judged(row, 2900000)                 # the right verdict with the value of r1
        self.assertEqual((done['class'], done['kind']), ('verdict_only', 'reading'))
        self.assertEqual(done['flawed_readers'], {'r1': ['value']})
        done = judged(row, TRUTH, verdict='undetermined')
        self.assertEqual((done['class'], done['kind']), ('withheld', 'reading'))

    def test_judging_never_raises_on_a_bound_row(self):
        row = bound_row()
        for value in (Ellipsis, None, '', 'x', [], {}, True, 1.5, float('inf'), 10 ** 400, '9' * 400, 'more than 1', '\x00'):
            judged(row, value)
        self.assertEqual(check_shown.judge_statement(stub_family(), row, [], None, 'answered')['class'], 'unanswered')


# ---------------------------------------------------------------------------------------------------------
# One real dossier, three ways
# ---------------------------------------------------------------------------------------------------------

class BuiltDossiers:
    cache = {}

    @classmethod
    def get(cls, name):
        if name not in cls.cache:
            generate_big.register()
            if name == 'bounds':
                cls.cache[name] = S.build(GATE_SEED, True)
            elif name == 'plain':
                cls.cache[name] = S.build(GATE_SEED, False)
            else:
                with minutes_bounds.traced_only():
                    cls.cache[name] = S.build(GATE_SEED, False)
        return cls.cache[name]


class TracedOnlyTest(unittest.TestCase):
    def test_the_tracing_wrappers_change_no_byte(self):
        plain, traced = BuiltDossiers.get('plain'), BuiltDossiers.get('traced')
        self.assertEqual(traced['files'], plain['files'])
        self.assertEqual(json.dumps(traced['key'], sort_keys=True), json.dumps(plain['key'], sort_keys=True))
        self.assertNotIn('_bound_parts', json.dumps(traced['key']))

    def test_the_patches_are_undone(self):
        before = (big_minutes.make_claim, big_minutes.make_sum_claim, big_minutes.build, generate.choose, generate.write_suite)
        with minutes_bounds.bounds_reports():
            self.assertIsNot(big_minutes.build, before[2])
            with minutes_bounds.bounds_reports():          # nesting is a no-op
                pass
            self.assertTrue(minutes_bounds.State.active)
        self.assertEqual((big_minutes.make_claim, big_minutes.make_sum_claim, big_minutes.build, generate.choose, generate.write_suite), before)
        self.assertFalse(minutes_bounds.State.active)
        with self.assertRaises(RuntimeError):
            with minutes_bounds.bounds_reports():
                raise RuntimeError('a failure inside the block')
        self.assertEqual((big_minutes.make_claim, big_minutes.build, generate.choose), (before[0], before[2], before[3]))
        self.assertFalse(minutes_bounds.State.active)


class SwitchTest(unittest.TestCase):
    def test_the_variable_is_checked_before_anything_is_made(self):
        for value in ('Bounds', '', 'bounds ', 'off', '1'):
            with mock.patch.dict(os.environ, {minutes_bounds.ENV: value, 'BIG_MINUTES_EDITION': '8'}):
                with self.assertRaisesRegex(generate.GenerationError, minutes_bounds.ENV):
                    minutes_bounds.bounds_if_asked()
        for edition in ('6', '5', '1'):
            with mock.patch.dict(os.environ, {minutes_bounds.ENV: 'bounds', 'BIG_MINUTES_EDITION': edition}):
                with self.assertRaisesRegex(generate.GenerationError, minutes_bounds.ENV):
                    minutes_bounds.bounds_if_asked()
        env = {k: v for k, v in os.environ.items() if k not in (minutes_bounds.ENV, 'BIG_MINUTES_EDITION')}
        with mock.patch.dict(os.environ, env, clear=True):
            os.environ['BIG_MINUTES_EDITION'] = '8'
            self.assertIsInstance(minutes_bounds.bounds_if_asked(), contextlib.nullcontext)          # unset: nothing is patched
        with mock.patch.dict(os.environ, {minutes_bounds.ENV: 'bounds', 'BIG_MINUTES_EDITION': '8'}):
            self.assertNotIsInstance(minutes_bounds.bounds_if_asked(), contextlib.nullcontext)

    def test_the_command_refuses_and_makes_no_folder(self):
        work = Path(tempfile.mkdtemp(prefix='bounds-switch-', dir=ROOT / 'tmp'))
        try:
            for value, edition in (('bounds', '6'), ('Bounds', '8'), ('', '8')):
                env = dict(os.environ, BIG_MINUTES_EDITION=edition, BIG_MINUTES_REPORTS=value, PYTHONDONTWRITEBYTECODE='1')
                done = subprocess.run([sys.executable, str(ROOT / 'evalsuite/generate_big.py'), '--fixtures', str(work / 'fx'), '--keys',
                                       str(work / 'keys'), '--seed', '1', '--dossiers', '1', '--families', 'minutes'],
                                      capture_output=True, text=True, env=env)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn('BIG_MINUTES_REPORTS', done.stderr)
                self.assertIn('Cannot generate', done.stderr)
                self.assertEqual(sorted(p.name for p in work.iterdir()), [])
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_another_family_is_refused_inside_the_mode(self):
        with minutes_bounds.bounds_reports(only_minutes=True):
            with self.assertRaisesRegex(generate.GenerationError, 'minutes family'):
                generate.write_suite(Path('does-not-matter-1'), Path('does-not-matter-2'), 1, 1, ['ledger'])
        self.assertFalse(Path('does-not-matter-1').exists())


class BoundsDossierTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bound, cls.plain = BuiltDossiers.get('bounds'), BuiltDossiers.get('plain')

    def test_the_book_is_edition_8s_and_only_the_reports_change(self):
        sources = lambda built: {n: t for n, t in built['files'].items() if n.startswith('sources/')}  # noqa: E731
        self.assertEqual(sources(self.bound), sources(self.plain))
        for variant in ('correct', 'mixed'):
            self.assertNotEqual(self.bound['files'][f'report-{variant}.md'], self.plain['files'][f'report-{variant}.md'])
            self.assertIn(minutes_bounds.BOUND_NOTE, self.bound['files'][f'report-{variant}.md'])
        facts = dict(self.bound['key']['facts'])
        self.assertEqual(facts.pop('report_form'), 'bounds')
        self.assertEqual(facts, self.plain['key']['facts'])
        for a, b in zip(self.bound['key']['expectations'], self.plain['key']['expectations']):
            for field in ('claim_id', 'variant', 'claim_kind', 'query', 'value_form', 'semantic_state', 'error_type'):
                self.assertEqual(a[field], b[field])
            self.assertNotIn('stated', a['derivation'])
            self.assertEqual((a['derivation']['feasible_min'], a['derivation']['feasible_max']),
                             (b['derivation']['feasible_min'], b['derivation']['feasible_max']))
            self.assertIn(a['bound']['placement'], ('below', 'above'))
            below, true = a['bound']['placement'] == 'below', a['semantic_state'] == 'supported'
            self.assertEqual(a['bound']['relation'], {(True, True): 'more_than', (False, True): 'less_than',
                                                      (True, False): 'less_than', (False, False): 'more_than'}[(below, true)])

    def test_the_recount_holds_the_checker_accepts_the_key_and_every_statement_parses_back(self):
        key = self.bound['key']
        self.assertEqual(S.key_problems(key), [])
        self.assertEqual(minutes_bounds.recount(S.recount_rows(key)), [])
        parsed, problems = S.parse_back(self.bound['files'], key)
        self.assertEqual((parsed, problems), (48, []))
        folder = Path(tempfile.mkdtemp(prefix='bounds-gate-', dir=ROOT / 'tmp'))
        try:
            loaded = check_shown.read_keys(S.seal(key, folder))
            rows = next(iter(loaded['dossiers'].values()))['rows']
            self.assertEqual(len(rows), 48)
            self.assertTrue(all('bound' in row for row in rows))
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_an_old_checker_refuses_the_key(self):
        """The checker of edition 8 itself (`git archive e36c1d7b`) refuses a bound key: it reads `derivation.stated`, which a bound row has not."""
        done = subprocess.run(['git', 'rev-parse', '--verify', '-q', 'e36c1d7b^{commit}'], cwd=ROOT, capture_output=True, text=True)
        if done.returncode != 0:
            self.skipTest('commit e36c1d7b is not in this repository: the checker of edition 8 cannot be extracted')
        folder = Path(tempfile.mkdtemp(prefix='bounds-old-checker-', dir=ROOT / 'tmp'))
        try:
            archive = subprocess.run(['git', 'archive', 'e36c1d7b', 'evalsuite'], cwd=ROOT, capture_output=True)
            self.assertEqual(archive.returncode, 0, archive.stderr[-300:])
            subprocess.run(['tar', '-x', '-C', str(folder)], input=archive.stdout, check=True)
            self.assertNotIn('bound_relation', (folder / 'evalsuite/check_shown.py').read_text(encoding='utf-8'))
            sealed = S.seal(self.bound['key'], folder / 'keys')
            code = ('import sys; sys.dont_write_bytecode = True; sys.path.insert(0, "evalsuite"); import check_shown as c\n'
                    'try:\n    c.read_keys(sys.argv[1]); print("ACCEPTED")\nexcept c.Refusal as error:\n    print("REFUSED", error)\n')
            run = subprocess.run([sys.executable, '-c', code, str(sealed)], cwd=folder, capture_output=True, text=True,
                                 env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
            self.assertEqual(run.returncode, 0, run.stderr[-300:])
            self.assertTrue(run.stdout.startswith('REFUSED'), run.stdout)
            self.assertIn('no stated value', run.stdout)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class OutputStaysTheSameTest(unittest.TestCase):
    def test_a_bound_free_run_does_not_load_the_mode(self):
        """`generate_big.py` imports `minutes_bounds` only when it runs its command line, and the checker never does."""
        code = ('import sys; sys.dont_write_bytecode=True; sys.path.insert(0, %r); import generate_big, check_shown, bound_relation; '
                'print("minutes_bounds" in sys.modules, "big_minutes" in sys.modules)' % str(ROOT / 'evalsuite'))
        done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
        self.assertEqual(done.returncode, 0, done.stderr[-300:])
        self.assertEqual(done.stdout.split(), ['False', 'False'])


if __name__ == '__main__':
    unittest.main()
