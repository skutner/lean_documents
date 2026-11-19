"""Minutes edition 8 with reports that state bounds. Calls no model.

    BIG_MINUTES_EDITION=8 BIG_MINUTES_REPORTS=bounds python3 evalsuite/generate_big.py --fixtures NEW --keys NEW --seed N --dossiers 1 --families minutes

In this mode every statement of both reports gives a bound instead of a figure: "more than £2,950,000", "fewer than 14 payments",
"after the meeting of 12 May 2036". The reviewer still gives a verdict and the exact value the statement is about. The book (every
file under `sources/`), `procedure.md`, the queries and the truths are edition 8's, byte for byte; only the two reports (and the
key rows of their statements) change. Without the variable nothing here is active.

`big_minutes.py` and `generate.py` are not edited. The mode wraps four of their functions at run time, for the length of a block
(`bounds_reports`), as `generate_big.facts_in_keys` wraps `generate`'s: `make_claim` and `make_sum_claim` call the original with the
same arguments (so the same draws) and remember what a statement was made of; `build` remembers the case it returned; and `choose`
transforms the claims of the case once, after the original has chosen them, and only for that case (`preflight` also calls `choose`,
before `build` returns, and is left alone). The transform draws from a random stream of its own, seeded from the state of the
builder's source without drawing from it, so every draw edition 8 makes is edition 8's and `big_minutes.py` keeps its hash (a key's
interpreter hash is the file's).

The bound of each statement, by the verdict the statement has in edition 8 (`T` the truth, `S` the figure edition 8 stated):

    false (S != T)   `between`: the bound is drawn from the values strictly between T and S that no flawed reader has (a reader's
                     value other than T), and the relation points to S's side, so that T fails it and every reader whose value is S
                     passes it. When no such value is left the bound is T itself (`at_truth`): T > T is false, S > T is true.
    true  (S == T)   `outside`: the bound lies beyond every typed value (T and the readers' values) on the side the relation names,
                     so that T and every typed reader pass it. The relation is `more_than` (`after`) with probability
                     (k_more + 1) / (k + 2), k the false statements of the mixed report and k_more those with S > T, so that the
                     word does not tell the verdict.

How wide the window of a bound is does not tell the verdict either: each statement gets a width W drawn from one distribution for both
verdicts (a false statement's is |S - T|; a true statement's is, in this order, the width of the false statement it is paired with, or
the distance of one of its own readers' values from T (edition 8 draws the false figure of a claim from the readers' figures, see
`pick_slots3`), or the width of a false statement of the same kind and unit in the book, or a relative width |S - T| / T of a false
statement of the same unit, scaled by T; widths are never pooled across units), and the bound is the coarsest round number in a window
of that width. `State.last_sources` says which of the four gave the width of each true statement of the last case.
"""
import bisect
import contextlib
import datetime
import hashlib
import math
import os
import random
import re
from fractions import Fraction

import bound_relation
import generate

ENV = 'BIG_MINUTES_REPORTS'
MODE = 'bounds'
ATTEMPTS = 50
MONEY_GRAINS = (100000, 50000, 10000, 5000, 1000, 500, 100, 50, 10, 1)
COUNT_GRAINS = (100, 50, 10, 5, 1)
MORE = ('more_than', 'after')       # the relations that point upward; the others point downward (a sweep tallies them)
ISO_DATE = re.compile(r'\d{4}-\d{2}-\d{2}', re.ASCII)

BOUND_NOTE = (
    'Each statement below gives a bound, not a figure: it says that a sum of money or a number is more than, less than or fewer '
    'than a stated number, or that a meeting came after or before a stated meeting. These comparisons are strict: a figure equal '
    'to the stated number, or the stated meeting itself, does not satisfy them. A statement is supported when the figure the sources '
    'establish lies on the side of the bound that the statement gives, and refuted when it does not. The value asked for each '
    'statement is not the bound: it is the exact figure the statement is about (the sum, the number, or the date of the meeting), '
    'as the sources establish it, written as described above.')

# The frames of edition 8 are used with `{value}` replaced by "<relation> <bound>"; these are the exceptions, whose wording does not
# take a bound: "no single payment exceeded {value}, and one reached it" says more than a bound can, and the date of the first full
# payment is the whole of what its frames say.
BOUND_FRAMES = {
    ('single', 'largest'): {1: 'Up to and including {when}, the largest single payment to {proj} was {value}.'},
    ('single', 'first'): {0: 'The award to {proj} was first paid in full at a meeting held {value}.',
                          1: 'The first time the award to {proj} was fully paid was at a meeting held {value}.',
                          2: '{proj} had its award fully paid for the first time at a meeting held {value}.'}}


class Retry(Exception):
    """This draw of the bounds stream cannot give a valid set of bounds; the next one is tried."""


class State:
    """The case the last `build` returned, which the next `choose` of that very case transforms."""
    pending = None
    active = False
    last_sources = []          # the source that gave the width of each true statement of the last case (a test and sweep read it)


# ---------- Values ----------

def settle(value):
    """A value of the flat world as `answer` gives it: `none` where nothing is established, a whole Fraction as an int."""
    if isinstance(value, str) and value in ('none', 'never'):
        return 'none'
    if isinstance(value, Fraction):
        return int(value) if value.denominator == 1 else float(value)
    return value


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def is_date(value):
    return isinstance(value, str) and ISO_DATE.fullmatch(value) is not None


def unit_of(parts):
    """`money`, `count` or `date`: what the statement is about, from what it was made of."""
    if parts['form'] == 'single':
        return 'date' if parts['kind'] == 'first' else 'count' if parts['kind'] in ('count', 'projects') else 'money'
    return 'count' if parts['figure'] == 'count' else 'money'


def round_pick(rng, low, high, avoid, grains):
    """One integer of [low, high] that is not in `avoid`: drawn uniformly among the multiples of the coarsest grain that has any
    (the coarsest round number available). None when no integer is left."""
    if low > high:
        return None
    for grain in grains:
        first = -(-low // grain) * grain
        options = [m for m in range(first, high + 1, grain) if m not in avoid]
        if options:
            return rng.choice(options)
    return None


def typed(unit, value):
    return is_date(value) if unit == 'date' else is_number(value)


# ---------- The relation and the window, as functions of numbers ----------

def false_window(unit, truth, stated, others, meetings):
    """(relation, candidates, avoid) of a false statement: the relation points to `stated`'s side of `truth`."""
    up = stated > truth
    if unit == 'date':
        low, high = sorted((truth, stated))
        between = [m for m in meetings if low < m < high and m not in others]
        return ('after' if up else 'before'), between, None
    low, high = sorted((truth, stated))
    return ('more_than' if up else 'less_than'), (max(low + 1, 1), high - 1), others


def width_of(unit, truth, other, meetings):
    """How far `other` is from `truth`: in the integers, or in meetings."""
    if unit == 'date':
        return abs(bisect.bisect_left(meetings, other) - bisect.bisect_left(meetings, truth))
    return abs(other - truth)


def true_bound(rng, unit, relation, values, width, meetings):
    """The bound of a true statement for `relation`, or None when this relation has no room: beyond every value of `values` (typed),
    in a window of width `width` (width - 1 integers or meetings next to the values, at least one)."""
    room = max(width - 1, 1)
    if unit == 'date':
        if relation == 'after':
            at = bisect.bisect_left(meetings, min(values))
            options = [meetings[i] for i in range(max(at - room, 0), at)]
        else:
            at = bisect.bisect_right(meetings, max(values))
            options = [meetings[i] for i in range(at, min(at + room, len(meetings)))]
        return rng.choice(options) if options else None
    if relation == 'more_than':
        top = math.ceil(min(values)) - 1
        return round_pick(rng, max(top - room + 1, 1), top, (), MONEY_GRAINS if unit == 'money' else COUNT_GRAINS)
    bottom = math.floor(max(values)) + 1
    return round_pick(rng, bottom, bottom + room - 1, (), MONEY_GRAINS if unit == 'money' else COUNT_GRAINS)


# ---------- What a set of bounds must satisfy ----------

def recount(reports):
    """The problems of a set of bounds, as strings (none when it is valid). `reports` is {name: [row]}, a row a dict with
    `verdict` (the key's), `verdict8` (edition 8's: whether the truth is the stated figure), `relation`, `bound`, `truth`,
    `stated`, `readers` ({name: value}), `placement` and `id`. The tests, from the statements of the plan:
    (a) every verdict under the bound is the verdict of edition 8; (b) a false statement keeps every reader that is lured in edition 8
    (a reader whose value is the stated figure passes the bound); (c) no reader whose value is typed like the truth is lured on a true
    statement, and a reader whose value is not typed like the truth (`none`) says refuted on a true statement exactly as it does in
    edition 8 (it is not the truth); (d) the bound is no reader's value other than the truth, and is the truth only at placement
    `at_truth`. (The plan's test (e), a quarter of the true statements for each direction, is dropped: it contradicts the relation
    probability in a book whose false statements all point one way.)"""
    problems = []
    for name, rows in reports.items():
        for row in rows:
            relation, bound, truth = row['relation'], row['bound'], row['truth']
            verdict = 'supported' if bound_relation.holds(relation, truth, bound) else 'refuted'
            if verdict != row['verdict'] or verdict != row['verdict8']:
                problems.append(f'{name} {row["id"]}: (a) the bound gives {verdict}, edition 8 {row["verdict8"]}')
            for reader, value in row['readers'].items():
                passes = bound_relation.holds(relation, value, bound)
                if row['verdict'] == 'refuted' and value == row['stated'] and not isinstance(value, bool) and not passes:
                    problems.append(f'{name} {row["id"]}: (b) the lured reader {reader} falls on the true side')
                if row['verdict'] == 'supported' and not passes and (is_date(value) if relation in ('after', 'before')
                                                                      else is_number(value)):
                    problems.append(f'{name} {row["id"]}: (c) the reader {reader} is lured on a true statement')
                if row['verdict'] == 'supported' and not (is_date(value) if relation in ('after', 'before') else is_number(value)) and (
                        passes or value == row['stated']):
                    problems.append(f'{name} {row["id"]}: (c) the reader {reader} has no value like the truth and does not say refuted')
                if value != truth and value == bound and not isinstance(value, bool):
                    problems.append(f'{name} {row["id"]}: (d) the bound is the value of the reader {reader}')
            if bound == truth and row['placement'] != 'at_truth':
                problems.append(f'{name} {row["id"]}: (d) the bound is the truth at placement {row["placement"]}')
            if row['placement'] == 'at_truth' and bound != truth:
                problems.append(f'{name} {row["id"]}: (d) at_truth, and the bound is not the truth')
    return problems


# ---------- The statement ----------

def relation_word(relation, frame, unit):
    if relation == 'more_than':
        return 'more than'
    if relation in ('after', 'before'):
        return relation
    # "fewer than 5 payments", "less than £5,000", "was less than 5"
    return 'fewer than' if unit == 'count' and re.search(r'\{value\}\s+(?:payments|projects)\b', frame) else 'less than'


def frame_of(parts, big_minutes):
    """The frame text of a statement as edition 8 wrote it (or its bound exception), and its table key."""
    if parts['form'] == 'single':
        key = ('single', parts['kind'])
        table = big_minutes.STATEMENTS[parts['kind']]
    else:
        key = ('sum', f'{big_minutes.SUM_FRAME[big_minutes.SUM_KINDS[parts["rung"]]["shape"]]}_{parts["figure"]}')
        table = big_minutes.SUM_STATEMENTS[key[1]]
    frame = parts['shape']['frame']
    return BOUND_FRAMES.get(key, {}).get(frame, table[frame])


def statement_text(parts, frame, phrase, big_minutes):
    shape = parts['shape']
    if parts['form'] == 'single':
        return frame.format(proj=parts['name'], when=shape['when'], value=phrase)
    return frame.format(names=big_minutes.name_list(shape['names']) if shape['names'] else '', when=shape['when'],
                        earlier=shape['earlier'], later=shape['later'], value=phrase)


def bound_text(rng, unit, bound, big_minutes):
    if unit == 'money':
        return f'£{bound:,}'
    if unit == 'count':
        return str(bound)
    return big_minutes.when_text(rng, datetime.date.fromisoformat(bound))


# ---------- The transform ----------

def describe(case, item, meetings):
    """What the transform needs to know of one claim: its parts, unit, the truth, the figure stated, and the readers' values."""
    parts = item.get('_bound_parts')
    if parts is None:
        raise generate.GenerationError(f'The bounds mode did not see how the statement was made: {item["text"]}')
    unit = unit_of(parts)
    truth, stated = settle(item['quantity'](case['base'])), item['stated']
    if not typed(unit, truth) or (unit != 'date' and truth < 1) or (unit == 'date' and truth not in meetings):
        raise generate.GenerationError(f'The truth of a statement is not a value a bound can be placed on: {truth!r} ({item["text"]})')
    if not typed(unit, stated) or (unit == 'date' and stated not in meetings):
        raise generate.GenerationError(f'The figure stated is not a value a bound can be placed on: {stated!r} ({item["text"]})')
    readers = {name: settle(item['quantity'](reader['base'])) for name, reader in sorted(case['readers'].items())}
    return {'parts': parts, 'unit': unit, 'truth': truth, 'stated': stated, 'readers': readers,
            'typed': {name: value for name, value in readers.items() if typed(unit, value)}, 'false': stated != truth}


def place(case, pairs, rng, meetings, big_minutes):
    """One set of bounds, drawn from `rng`: {id(item): (new item, row)}. `pairs` is [(correct item, mixed item)] by position."""
    info = {}
    for correct, mixed in pairs:
        for item in (correct, mixed):
            if id(item) not in info:
                info[id(item)] = describe(case, item, meetings)
    falses = [(item, info[id(item)]) for _, item in pairs if info[id(item)]['false']]
    if not falses:
        raise generate.GenerationError('The mixed report holds no false statement: there is nothing to place the bounds against')
    k, k_more = len(falses), sum(d['stated'] > d['truth'] for _, d in falses)
    p_more = (k_more + 1) / (k + 2)
    widths = {id(item): width_of(d['unit'], d['truth'], d['stated'], meetings) for item, d in falses}
    done = {}

    def valid(d, value):
        """A figure edition 8 may state as a flawed reader's: a whole number that is not the truth (at least 2 for a count), or a date."""
        if value == d['truth']:
            return False
        if d['unit'] == 'date':
            return True
        return isinstance(value, int) and not isinstance(value, bool) and value >= (2 if d['unit'] == 'count' else 1)

    def width_of_true(item):
        """(width, source) of a true statement that has no false statement at its position, from the sources in the order of the plan."""
        d = info[id(item)]
        near = [width_of(d['unit'], d['truth'], v, meetings) for v in d['typed'].values() if valid(d, v)]
        if near:
            return rng.choice(near), 'readers'
        near = [widths[id(f)] for f, e in falses if f['kind'] == item['kind'] and e['unit'] == d['unit']]
        if near:
            return rng.choice(near), 'kind_unit'
        same = [(f, e) for f, e in falses if e['unit'] == d['unit']]
        if not same:
            raise generate.GenerationError(f'No false statement of the unit {d["unit"]} to take a width from for: {item["text"]}')
        if d['unit'] == 'date':          # meetings, not a scale: the widths of the same unit as they are
            return rng.choice([widths[id(f)] for f, _ in same]), 'unit_dates'
        ratio = rng.choice([widths[id(f)] / e['truth'] for f, e in same])
        return max(1, round(ratio * d['truth'])), 'relative'

    def make(item, relation, bound, placement, d):
        frame = frame_of(d['parts'], big_minutes)
        text = statement_text(d['parts'], frame,
                              relation_word(relation, frame, d['unit']) + ' ' + bound_text(rng, d['unit'], bound, big_minutes),
                              big_minutes)
        quantity = item['quantity']
        new = generate.claim(item['kind'], text,
                             lambda world, quantity=quantity, relation=relation, bound=bound:
                             bound_relation.holds(relation, settle(quantity(world)), bound),
                             item['cites'], quantity=quantity, stated=None, error=item['error'])
        new.update({'query': item['query'], 'second_passage': item['second_passage'],
                    'bound': {'relation': relation, 'value': bound, 'placement': placement, 'against': d['stated']}})
        return new, {'relation': relation, 'bound': bound, 'placement': placement, 'truth': d['truth'], 'stated': d['stated'],
                     'readers': d['readers'], 'verdict': 'refuted' if d['false'] else 'supported', 'verdict8': 'refuted' if d['false'] else 'supported'}

    def one(item, width, source=None):
        d = info[id(item)]
        if d['false']:
            relation, window, others = false_window(d['unit'], d['truth'], d['stated'], set(
                v for v in d['typed'].values() if v != d['truth']), meetings)
            if d['unit'] == 'date':
                bound = rng.choice(window) if window else None
            else:
                bound = round_pick(rng, window[0], window[1], others, MONEY_GRAINS if d['unit'] == 'money' else COUNT_GRAINS)
            if bound is None:
                bound, placement = d['truth'], 'at_truth'
            else:
                placement = 'between'
            return make(item, relation, bound, placement, d)
        values = [d['truth']] + list(d['typed'].values())
        names = ('more_than', 'less_than') if d['unit'] != 'date' else ('after', 'before')
        order = names if rng.random() < p_more else names[::-1]
        for relation in order:
            bound = true_bound(rng, d['unit'], relation, values, width, meetings)
            if bound is not None:
                made = make(item, relation, bound, 'outside', d)
                made[1]['width_source'] = source
                return made
        raise Retry(f'no room for a bound on a true statement of {item["text"]}')

    for position, (correct, mixed) in enumerate(pairs):
        for item in (correct, mixed):
            if id(item) in done:
                continue
            if info[id(item)]['false']:
                done[id(item)] = one(item, None)
            elif mixed is not correct and item is correct:
                done[id(item)] = one(item, widths[id(mixed)], 'paired')     # paired with the false statement of its position
            else:
                width, source = width_of_true(item)
                done[id(item)] = one(item, width, source)
    return done


def transform(case, correct, mixed, main_rng):
    """The two reports of a case as bound statements: (correct, mixed). Draws nothing from `main_rng`."""
    import big_minutes
    meetings = sorted(case['meetings'])
    pairs = list(zip(correct, mixed))
    seed = hashlib.sha256(repr(main_rng.getstate()).encode()).hexdigest()
    last = None
    for attempt in range(ATTEMPTS):
        rng = random.Random('minutes-bounds-1:%s:%d' % (seed, attempt))
        try:
            done = place(case, pairs, rng, meetings, big_minutes)
        except Retry as error:
            last = str(error)
            continue
        reports = {name: [dict(done[id(item)][1], id=f'C{n:02d}') for n, item in enumerate(items, 1)]
                   for name, items in (('correct', correct), ('mixed', mixed))}
        problems = recount(reports)
        if not problems:
            State.last_sources = [row['width_source'] for row in (done[id(i)][1] for i in {id(i): i for i in correct + mixed}.values())
                                  if row.get('width_source')]
            case['preamble'] = case['preamble'] + '\n\n' + BOUND_NOTE
            case['report_form'] = MODE
            return [done[id(item)][0] for item in correct], [done[id(item)][0] for item in mixed]
        last = problems[0]
    raise generate.GenerationError(f'The bounds mode found no valid set of bounds in {ATTEMPTS} draws ({last})')


# ---------- Run-time wrapping ----------

def mode_asked():
    """True when BIG_MINUTES_REPORTS asks for bounds, False when it is not set; an error for anything else, and for bounds under
    another edition than 8."""
    raw = os.environ.get(ENV)
    if raw is None:
        return False
    if raw != MODE:
        raise generate.GenerationError(f'{ENV} must be {MODE} (or not set), not {raw!r}')
    import big_minutes
    if big_minutes.current_edition() != 8:
        raise generate.GenerationError(f'{ENV}={MODE} needs {big_minutes.EDITION_VARIABLE}=8')
    return True


def _stash(big_minutes):
    """The replacements of `make_claim`, `make_sum_claim` and `build` that remember how statements were made and the case built."""
    make_claim, make_sum_claim, build = big_minutes.make_claim, big_minutes.make_sum_claim, big_minutes.build

    def stash_claim(kind, name, date, value, shape, rng, cites, linked, error=None):
        item = make_claim(kind, name, date, value, shape, rng, cites, linked, error)
        item['_bound_parts'] = {'form': 'single', 'kind': kind, 'name': name, 'date': date, 'shape': dict(shape)}
        return item

    def stash_sum_claim(query, value, shape, rng, cites, names, error=None):
        item = make_sum_claim(query, value, shape, rng, cites, names, error)
        item['_bound_parts'] = {'form': 'sum', 'rung': query['kind'], 'figure': query['figure'],
                                'shape': dict(shape, names=list(shape['names']) if shape['names'] else None)}
        return item

    def stash_build(rng):
        State.pending = None
        case = build(rng)
        State.pending = case
        return case
    return {'make_claim': stash_claim, 'make_sum_claim': stash_sum_claim, 'build': stash_build}


@contextlib.contextmanager
def _patched(owner, replacements):
    saved = {name: getattr(owner, name) for name in replacements}
    for name, function in replacements.items():
        setattr(owner, name, function)
    try:
        yield
    finally:
        for name, function in saved.items():
            setattr(owner, name, function)


@contextlib.contextmanager
def traced_only():
    """A test hook: only the wrappers that remember how statements were made, so that a test can show they change no byte."""
    import big_minutes
    with _patched(big_minutes, _stash(big_minutes)):
        yield


@contextlib.contextmanager
def bounds_reports(only_minutes=False):
    """For the length of the block, the claims of a minutes case are bound statements (see the module's docstring). With `only_minutes`
    a dossier of another family, or at another scale, is refused before any folder is made. Nesting is a no-op."""
    import big_minutes
    if State.active:
        yield
        return
    original_choose, original_suite = generate.choose, generate.write_suite

    def choose(case, rng):
        correct, mixed = original_choose(case, rng)
        if case is State.pending:
            State.pending = None
            correct, mixed = transform(case, correct, mixed, rng)
        return correct, mixed

    def write_suite(fixtures, keys, seed, dossiers, families, scale=1):
        if scale != 1 or any(name != 'minutes' for name in families):
            raise generate.GenerationError(f'{ENV}={MODE} is for the minutes family at scale 1 only')
        return original_suite(fixtures, keys, seed, dossiers, families, scale)
    generate_replacements = {'choose': choose}
    if only_minutes:
        generate_replacements['write_suite'] = write_suite
    State.active, State.pending = True, None
    try:
        with _patched(big_minutes, _stash(big_minutes)), _patched(generate, generate_replacements):
            yield
    finally:
        State.active, State.pending = False, None


def bounds_if_asked():
    """`bounds_reports()` when BIG_MINUTES_REPORTS=bounds under edition 8; a block that changes nothing when it is not set; an error
    otherwise (checked before anything is made)."""
    if not mode_asked():
        return contextlib.nullcontext()
    return bounds_reports(only_minutes=True)
