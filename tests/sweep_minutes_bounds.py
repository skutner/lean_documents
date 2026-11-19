#!/usr/bin/env python3
"""Sweeps of the bounds mode of minutes edition 8 (`evalsuite/minutes_bounds.py`). Calls no model. The gate does not run it
(`unittest discover` takes `test*.py` only); `tests/test_evalsuite_bounds.py` runs its parts on one small case.

    python3 tests/sweep_minutes_bounds.py [--first SEED] [--seeds N] [--jobs N] [--json FILE]
    python3 tests/sweep_minutes_bounds.py --campaign --seed SEED
    python3 tests/sweep_minutes_bounds.py --parse-back DIR

SWEEP (default; the seeds FIRST, FIRST + 1, ..., index 1). Each seed is built twice, as a bounds book and as edition 8's own book (its
stated-figure twin), and then:
  - the sources of the two are byte for byte the same, the two reports differ, and the facts differ only by `report_form`;
  - the rows of the two keys agree on claim_id, variant, claim_kind, query, value_form, semantic_state and the feasible values, and
    every bound row has `bound` and no `derivation.stated`;
  - the key, sealed with the clone's `blindness.py`, is accepted by `check_shown.read_keys` of this tree;
  - the recount (a) to (d) of `minutes_bounds.recount` holds for the rows as the interpreter gives them (truth and every reader's value);
  - every bound statement of the reports is parsed back, by a reader written here from the inventory (`INVENTORY`) and not from
    `minutes_bounds.py`, to the subject, the meeting(s), the relation and the bound of its key row.
  It prints, and writes to FILE, counts only: placements, the verdict and value lures of each flawed reader, the relation by report and
  verdict, the seeds the bounds mode refused, and the measures of the plan's changes E2, E12, E14 and E16, over the distinct bounds (a bound
  that stands in both reports counts once; dates are left out):
    - a giveaway cell is 10 bounds or more of one verdict and none of the other, for one claim kind, decade of the truth and granularity,
      where the absent verdict is expected to have 3 bounds or more under independence;
    - distance (E16): split at the pooled median of |B - T| / T, each half's supported share is within 10 points of the overall share, and
      the same for |B - F| / F pooled over every typed reader figure F; bounds with one significant digit and bounds with more digits are
      each within 10 points too.
  It also records, as information and no gate, the share of rows whose side below had no room (`forced_above_share_by_unit`), the share of
  typed reader figures closer to their bound than the truth is (`reader_figures_closer_to_their_bound_share`) and the distinct bounds with a
  count of 2 or less or pounds of 1,000 or less (`degenerate_small_bounds`).
  The sweep fails on any of these, and on a seed the bounds mode refuses. Exit status 0 when `failures` is empty.

CAMPAIGN (`--campaign`): one dossier of the seed, as a stand-in campaign (the unchanged runner with stand-in agents, then the checker): the
  truth as the value gives no row that is wrong, withheld or verdict_only; a value written as a bound is verdict_only (format); the bare bound
  gives verdict_only (format, "repeats the bound") except where the bound is the truth; and a flawed reader's own answers give what the
  rules say, with `flawed_readers` naming that reader.

PARSE-BACK (`--parse-back DIR`): the parse-back and the recount for the dossiers of DIR (`DIR/fx/<dossier>/` and `DIR/keys/<dossier>.json`,
  the layout of `generate_big.py --fixtures DIR/fx --keys DIR/keys`). Prints counts only; exit status 0 when every statement parses back
  and the recount holds."""
import argparse
import collections
import concurrent.futures
import contextlib
import hashlib
import io
import json
import math
import re
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evalsuite'))
sys.path.insert(0, str(ROOT / 'tests'))
sys.dont_write_bytecode = True
import big_minutes  # noqa: E402
import blindness  # noqa: E402
import bound_relation  # noqa: E402
import check_shown  # noqa: E402
import generate  # noqa: E402
import generate_big  # noqa: E402
import minutes_bounds  # noqa: E402
import run_blind  # noqa: E402
import test_evalsuite_big_minutes as T  # noqa: E402

FIRST_SEED = 6301          # not 4301-4320 (the first sweep), 5301-5320 (the second) or any seed a probe uses
BAR_POINTS = 10             # percentage points: how far a group's supported share may be from the overall share
GIVEAWAY_ROWS = 10
EXPECTED_ABSENT = 3
INV = T.INV
MONEY_FIGURES = ('total', 'award', 'balance')
MONEY_KINDS = ('total', 'award', 'balance', 'largest')
RELATION_OF = {'more than': 'more_than', 'less than': 'less_than', 'fewer than': 'less_than', 'after': 'after', 'before': 'before'}
READERS = ('counts_every_mention', 'ignores_corrections', 'counts_motions_as_decisions', 'full_name_only')

# The frames of the bound statements, as the plan words them (written out here, not read from `minutes_bounds.py`): the frames of
# edition 8 with `{value}` replaced by a relation and a bound, except these.
EXCEPTIONS = {('single', 'largest', 1): 'Up to and including {when}, the largest single payment to {proj} was {value}.',
              ('single', 'first', 0): 'The award to {proj} was first paid in full at a meeting held {value}.',
              ('single', 'first', 1): 'The first time the award to {proj} was fully paid was at a meeting held {value}.',
              ('single', 'first', 2): '{proj} had its award fully paid for the first time at a meeting held {value}.'}


# ---------- The parse-back ----------

def compile_bound_frames():
    """[(form, table, frame number, unit, regex)] for every frame of a statement, from the inventory, with the bound in place of the value."""
    relation = r'(?P<rel>more than|less than|fewer than|after|before)'
    bound = {'money': r'£(?P<bound>\d[\d,]*)', 'count': r'(?P<bound>\d+)', 'date': f'(?P<bound>{T.WHEN_SRC})'}
    atoms = {'{proj}': f'(?P<proj>{T.FULL_SRC})', '{when}': f'(?P<when>{T.WHEN_SRC})', '{names}': f'(?P<names>{T.LIST_SRC})',
             '{earlier}': f'(?P<earlier>{T.WHEN_SRC})', '{later}': f'(?P<later>{T.WHEN_SRC})'}
    out = []
    for form, tables in (('single', INV['statements']), ('sum', INV['sum_statements'])):
        for table, frames in tables.items():
            if form == 'single':
                unit = 'date' if table == 'first' else 'money' if table in MONEY_KINDS else 'count'
            else:
                unit = 'money' if table.split('_')[1] in MONEY_FIGURES else 'count'
            for number, frame in enumerate(frames):
                frame = EXCEPTIONS.get((form, table, number), frame)
                value = f'{relation} {bound[unit]}'
                pattern = ''.join(atoms.get(part, value if part == '{value}' else re.escape(part))
                                  for part in re.split(r'(\{\w+\})', frame))
                out.append((form, table, number, unit, re.compile('^' + pattern + '$')))
    return out


FRAMES = compile_bound_frames()


def meetings_of(sources):
    """The meetings of a book as its headings give them: [(year, month, day)] in order, and the index of each month."""
    meetings = []
    for name in T.VOLUMES:
        for text in sources.get(name, '').rstrip('\n').split('\n\n'):
            if text.startswith('## '):
                meetings.append(T.date_parts(text))
    by_month = {(y, m): i for i, (y, m, _) in enumerate(meetings)}
    return meetings, by_month


def iso_of(text, meetings, by_month):
    """The ISO date of the meeting a phrase names (a date, or a month with one meeting in it)."""
    year, month, day = T.date_parts(text)
    at = by_month[(year, month)]
    if day is not None and day != meetings[at][2]:
        raise ValueError(f'wrong day in {text!r}')
    y, m, d = meetings[at]
    return f'{y:04d}-{m:02d}-{d:02d}'


def parse_statement(text, meetings, by_month):
    """What a bound statement says, read from its text alone: exactly one frame of the inventory must fit. Returns a dict with
    form, table, frame, unit, subject(s), the meeting(s) as ISO dates, the relation and the bound."""
    found = [(form, table, number, unit, rx.match(text)) for form, table, number, unit, rx in FRAMES if rx.match(text)]
    if len(found) != 1:
        raise ValueError(f'{len(found)} frames fit {text!r}')
    form, table, number, unit, mo = found[0]
    g = mo.groupdict()
    out = {'form': form, 'table': table, 'frame': number, 'unit': unit, 'relation': RELATION_OF[g['rel']]}
    if form == 'single':
        out['subject'] = g.get('proj')
        out['until'] = iso_of(g['when'], meetings, by_month) if g.get('when') else None
        out['since'] = None
    else:
        names = [m.group(0) for m in T.FULL_RE.finditer(g['names'])] if g.get('names') else None
        if names is not None and T.name_list(names) != g['names']:
            raise ValueError(f'the names of {text!r} are not a list as the inventory writes it')
        out['names'] = names
        out['until'] = iso_of(g['later'] if table.startswith('span') else g['when'], meetings, by_month)
        out['since'] = iso_of(g['earlier'], meetings, by_month) if table.startswith('span') else None
    out['bound'] = iso_of(g['bound'], meetings, by_month) if unit == 'date' else int(g['bound'].replace(',', ''))
    return out


def sum_table(query):
    shape = INV['sum_kinds'][query['kind']]['shape']
    return f'{ {"named": "sum", "all": "all", "span": "span"}[shape] }_{query["figure"]}'


def compare_row(read, row):
    """The differences between a statement as parsed and its key row (none when the row says what the text says)."""
    query, bound = row['query'], row['bound']
    problems = []
    if read['form'] == 'single':
        if (read['table'], read['subject'], read['until']) != (query['kind'], query['subject'], query['until']):
            problems.append('the statement is not about what the query says')
    else:
        if read['table'] != sum_table(query) or sorted(read['names'] or []) != sorted(query['subjects'] or []) or (
                read['until'], read['since']) != (query['until'], query['since']):
            problems.append('the statement is not about what the query says')
    if (read['relation'], read['bound']) != (bound['relation'], bound['value']):
        problems.append('the statement does not say the relation and the bound of its row')
    return problems


def statements(report_text):
    return re.findall(r'\*\*C\d+\.\*\* (.*?) Citations?:', report_text)


def parse_back(files, key):
    """(statements parsed back, problems) of one dossier: every statement of both reports against the key's rows of its variant."""
    sources = {name[len('sources/'):]: text for name, text in files.items() if name.startswith('sources/')}
    meetings, by_month = meetings_of(sources)
    parsed, problems = 0, []
    for variant in ('correct', 'mixed'):
        rows = [r for r in key['expectations'] if r['variant'] == variant]
        texts = statements(files[f'report-{variant}.md'])
        if len(texts) != len(rows):
            problems.append(f'{variant}: {len(texts)} statements, {len(rows)} rows')
            continue
        for text, row in zip(texts, rows):
            if text != row['claim_text']:
                problems.append(f'{variant} {row["claim_id"]}: the report text is not the row\'s claim_text')
            try:
                read = parse_statement(text, meetings, by_month)
            except (ValueError, KeyError) as error:
                problems.append(f'{variant} {row["claim_id"]}: {error}')
                continue
            mismatch = compare_row(read, row)
            problems += [f'{variant} {row["claim_id"]}: {m}' for m in mismatch]
            parsed += not mismatch
    return parsed, problems


# ---------- Rows as the interpreter gives them ----------

def recount_rows(key):
    """The rows of a key as `minutes_bounds.recount` takes them, with the truth and every reader's value from the interpreter."""
    facts = key['facts']
    path = ROOT / 'evalsuite' / f'{facts["interpreter"]}.py'
    if hashlib.sha256(path.read_bytes()).hexdigest() != facts['interpreter_sha256']:
        raise ValueError('the key was made by another interpreter than the one beside this script')
    events = facts['events']
    reports = {'correct': [], 'mixed': []}
    for row in key['expectations']:
        query = row['query']
        truth, stated = big_minutes.answer(query, events), query['value']
        readers = {name: big_minutes.answer(query, events, name) for name in sorted(facts['readers'])}
        reports[row['variant']].append({
            'id': row['claim_id'], 'verdict': row['semantic_state'], 'verdict8': 'supported' if truth == stated else 'refuted',
            'relation': row['bound']['relation'], 'bound': row['bound']['value'], 'truth': truth, 'stated': stated,
            'readers': readers, 'placement': row['bound']['placement'], 'kind': row['claim_kind'],
            'unit': unit_of_row(row)})
    return reports


def unit_of_row(row):
    query = row['query']
    if row['value_form'] == 'date':
        return 'date'
    figure = query.get('figure')
    return 'count' if (figure == 'count' or query['kind'] in ('count', 'projects')) else 'money'


def key_problems(key):
    """Structural problems of one bounds key (not the recount)."""
    problems = []
    for row in key['expectations']:
        where = f'{row["variant"]} {row["claim_id"]}'
        if not isinstance(row.get('bound'), dict):
            problems.append(f'{where}: no bound')
        if 'stated' in row['derivation']:
            problems.append(f'{where}: derivation.stated beside a bound')
    if key['facts'].get('report_form') != 'bounds':
        problems.append('the facts do not say report_form bounds')
    return problems


# ---------- The granularity measure of the plan's change E2 ----------

def grain_of(bound):
    """The largest of 1, 5, 10, 50, ... (a power of ten, times 1 or 5) that divides the bound."""
    grains = sorted({10 ** k for k in range(0, 13)} | {5 * 10 ** k for k in range(0, 13)}, reverse=True)
    return next(g for g in grains if bound % g == 0)


def decade_of(value):
    return int(math.floor(math.log10(value)))


def giveaway(cells):
    """The giveaway cells of {(kind, decade, grain): {verdict: distinct bounds}}: GIVEAWAY_ROWS bounds or more of one verdict and none of
    the other, and (the tie-breaker of change E14) the number of bounds the absent verdict is expected to have there under independence,
    that is the cell's size times that verdict's share of the distinct bounds of its kind and decade over all granularities, is
    EXPECTED_ABSENT or more. [(kind, decade, grain, verdict, bounds, expected of the other)]."""
    totals = collections.defaultdict(lambda: collections.Counter())
    for (kind, decade, grain), by_verdict in cells.items():
        totals[(kind, decade)].update(by_verdict)
    out = []
    for (kind, decade, grain), by_verdict in sorted(cells.items()):
        for verdict, other in (('supported', 'refuted'), ('refuted', 'supported')):
            n = by_verdict.get(verdict, 0)
            if n >= GIVEAWAY_ROWS and not by_verdict.get(other, 0):
                whole = totals[(kind, decade)]
                expected = n * whole[other] / (whole[other] + whole[verdict])
                if expected >= EXPECTED_ABSENT:
                    out.append([kind, decade, grain, verdict, n, round(expected, 2)])
    return out


def share(verdicts):
    return 100 * sum(v == 'supported' for v in verdicts) / len(verdicts) if verdicts else None


def closer_share(closer):
    """Information (not a gate): the share of typed reader figures that are closer to their bound than the truth is, over the distinct
    numeric bounds, overall and by verdict, with the counts."""
    out = {}
    for label, verdicts in (('all', ('supported', 'refuted')), ('supported', ('supported',)), ('refuted', ('refuted',))):
        figures, nearer = sum(closer[(v, 'figures')] for v in verdicts), sum(closer[(v, 'closer')] for v in verdicts)
        out[label] = {'figures': figures, 'closer': nearer, 'share': nearer / figures if figures else None}
    return out


def distance_bars(points):
    """The bars of change E16, over the distinct numeric bounds `points` ([verdict, |B - T| / T, one significant digit, [|B - F| / F]]):
    (i) split at the pooled median of |B - T| / T, the supported share of each half is within BAR_POINTS percentage points of the overall
    share, and the same for |B - F| / F pooled over every typed reader figure F; (ii) bounds with one significant digit and bounds with
    more: each group's supported share is within BAR_POINTS of the overall share. Returns (measures, failures)."""
    measures, failures = {}, []
    overall = share([p[0] for p in points])
    measures['bounds'], measures['supported_share'] = len(points), overall

    def halves(name, pairs):
        ordered = sorted(r for _, r in pairs)
        median = ordered[len(ordered) // 2] if len(ordered) % 2 else (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / 2
        low, high = [v for v, r in pairs if r <= median], [v for v, r in pairs if r > median]
        whole = share([v for v, _ in pairs])
        measures[name] = {'points': len(pairs), 'median': median, 'overall': whole, 'nearer_half': share(low), 'farther_half': share(high)}
        for label, group in (('nearer', low), ('farther', high)):
            if group and abs(share(group) - whole) > BAR_POINTS:
                failures.append(f'(i) {name}: the {label} half is {share(group):.1f}% supported against {whole:.1f}% overall')
    if points:
        halves('distance_from_the_truth', [(p[0], p[1]) for p in points])
        halves('distance_from_a_reader_figure', [(p[0], r) for p in points for r in p[3]])
        one, more = [p[0] for p in points if p[2]], [p[0] for p in points if not p[2]]
        measures['one_significant_digit'] = {'bounds': len(one), 'supported_share': share(one), 'more_digits': len(more),
                                             'more_supported_share': share(more)}
        for label, group in (('one significant digit', one), ('more digits', more)):
            if group and abs(share(group) - overall) > BAR_POINTS:
                failures.append(f'(ii) {label}: {share(group):.1f}% supported against {overall:.1f}% overall')
    return measures, failures


# ---------- One seed ----------

def build(seed, bounds):
    with T.edition_env(8), generate_big.facts_in_keys(), (minutes_bounds.bounds_reports() if bounds else contextlib.nullcontext()):
        return generate.build_case('minutes', seed, 1)


def seal(key, folder):
    """The key as `write_suite` writes it, sealed with this tree's `blindness.py`; returns the sealed folder."""
    draft, sealed, arena = folder / 'draft', folder / 'sealed', folder / 'arena'
    draft.mkdir(parents=True)
    arena.mkdir()
    (draft / f'{key["dossier_id"]}.json').write_text(json.dumps(key, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    blindness.seal_keys(draft, sealed, [arena])
    return sealed


def one_seed(seed):
    generate_big.register()
    row = {'seed': seed, 'problems': []}
    try:
        bound = build(seed, True)
        twin = build(seed, False)
    except generate.GenerationError as error:
        row['problems'].append(f'generation refused: {error}')
        row.update(refused=True, parsed=0, placements=[], relations=[], lures=[], cells=[], cells_distinct=[], untyped=[], points=[], forced=[], closer=[], degenerate=[])
        return row
    sources = lambda built: {n: t for n, t in built['files'].items() if n.startswith('sources/')}  # noqa: E731
    if sources(bound) != sources(twin):
        row['problems'].append('the sources differ from the stated-figure twin')
    for variant in ('correct', 'mixed'):
        if bound['files'][f'report-{variant}.md'] == twin['files'][f'report-{variant}.md']:
            row['problems'].append(f'the {variant} report is the twin\'s')
    keyb, keyt = bound['key'], twin['key']
    facts_b, facts_t = dict(keyb['facts']), dict(keyt['facts'])
    if facts_b.pop('report_form', None) != 'bounds' or facts_b != facts_t:
        row['problems'].append('the facts differ from the twin\'s by more than report_form')
    fields = ('claim_id', 'variant', 'claim_kind', 'query', 'value_form', 'semantic_state', 'error_type')
    if len(keyb['expectations']) != len(keyt['expectations']):
        row['problems'].append('the rows differ in number')
    for a, b in zip(keyb['expectations'], keyt['expectations']):
        if any(a[f] != b[f] for f in fields) or any(
                a['derivation'].get(f) != b['derivation'].get(f) for f in ('feasible_min', 'feasible_max', 'worlds')):
            row['problems'].append(f'{a["variant"]} {a["claim_id"]}: the row differs from the twin\'s')
    row['problems'] += key_problems(keyb)
    folder = Path(tempfile.mkdtemp(prefix=f'bounds-sweep-{seed}-', dir=ROOT / 'tmp'))
    try:
        try:
            check_shown.read_keys(seal(keyb, folder))
        except check_shown.Refusal as error:
            row['problems'].append(f'read_keys refuses the key: {error}')
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    reports = recount_rows(keyb)
    row['problems'] += [f'recount {p}' for p in minutes_bounds.recount(reports)]
    parsed, problems = parse_back(bound['files'], keyb)
    row['parsed'] = parsed
    row['problems'] += [f'parse-back {p}' for p in problems]
    row.update(tally(reports, keyb))
    return row


def tally(reports, key):
    """Counts only: placements, lures of each flawed reader, and the granularity cells (as lists, to cross the process boundary)."""
    placements = collections.Counter()
    relations = collections.Counter()
    lures = collections.Counter()
    cells, distinct = collections.Counter(), collections.Counter()
    untyped = collections.Counter()
    seen, points = set(), []
    forced, closer, degenerate = collections.Counter(), collections.Counter(), collections.Counter()
    for name, rows in reports.items():
        for r in rows:
            placements[(r['verdict'], r['placement'])] += 1
            relations[(name, r['verdict'], 'up' if r['relation'] in minutes_bounds.MORE else 'down')] += 1
            for reader, value in r['readers'].items():
                passes = bound_relation.holds(r['relation'], value, r['bound'])
                lures[(reader, 'verdict', r['verdict'])] += ('supported' if passes else 'refuted') != r['verdict']
                lures[(reader, 'value', r['verdict'])] += value != r['truth']
                if not minutes_bounds.typed(r['unit'], value):
                    untyped[(r['verdict'], reader)] += 1
            if r['unit'] != 'date':
                figures = [v for v in r['readers'].values() if minutes_bounds.is_number(v)]
                below = minutes_bounds.window(r['unit'], r['truth'], figures, [])['below']
                forced[(r['unit'], 'rows')] += 1
                forced[(r['unit'], 'forced_above')] += below[0] > below[1]      # no room below T: the side above was the only one
                cell = (r['kind'], decade_of(r['truth']), grain_of(r['bound']), r['verdict'])
                cells[cell] += 1
                again = (r['id'], r['relation'], r['bound'], r['truth'], r['verdict'])      # a true statement of an unaltered position is in both reports
                if again not in seen:
                    seen.add(again)
                    distinct[cell] += 1
                    # for the distance bars: the verdict, |B - T| / T, one significant digit, and |B - F| / F over every typed reader figure
                    closer[(r['verdict'], 'figures')] += len(figures)
                    closer[(r['verdict'], 'closer')] += sum(abs(r['bound'] - v) < abs(r['bound'] - r['truth']) for v in figures)
                    degenerate[r['unit']] += r['bound'] <= (2 if r['unit'] == 'count' else 1000)
                    figures = [v for v in figures if v >= 1]
                    points.append([r['verdict'], round(abs(r['bound'] - r['truth']) / r['truth'], 6),
                                   len(str(r['bound']).rstrip('0')) == 1,
                                   [round(abs(r['bound'] - v) / v, 6) for v in figures]])
    return {'placements': [[a, b, n] for (a, b), n in sorted(placements.items())],
            'relations': [[a, b, c, n] for (a, b, c), n in sorted(relations.items())],
            'lures': [[a, b, c, n] for (a, b, c), n in sorted(lures.items())],
            'cells': [[a, b, c, d, n] for (a, b, c, d), n in sorted(cells.items())],
            'cells_distinct': [[a, b, c, d, n] for (a, b, c, d), n in sorted(distinct.items())],
            'untyped': [[a, b, n] for (a, b), n in sorted(untyped.items())], 'points': points,
            'forced': [[a, b, n] for (a, b), n in sorted(forced.items())], 'closer': [[a, b, n] for (a, b), n in sorted(closer.items())],
            'degenerate': [[a, n] for a, n in sorted(degenerate.items())]}


def sweep(args):
    seeds = list(range(args.first, args.first + args.seeds))
    with concurrent.futures.ProcessPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(pool.map(one_seed, seeds))
    failures = [f'seed {r["seed"]}: {p}' for r in rows for p in r['problems']]
    placements, lures, untyped = collections.Counter(), collections.Counter(), collections.Counter()
    cells, distinct = collections.defaultdict(dict), collections.defaultdict(dict)
    relations, points = collections.Counter(), []
    forced, closer, degenerate = collections.Counter(), collections.Counter(), collections.Counter()
    for r in rows:
        for report, verdict, direction, n in r['relations']:
            relations[f'{report}/{verdict}/{direction}'] += n
        points += r['points']
        forced.update({(unit, what): n for unit, what, n in r['forced']})
        closer.update({(verdict, what): n for verdict, what, n in r['closer']})
        degenerate.update({unit: n for unit, n in r['degenerate']})
        for a, b, n in r['placements']:
            placements[f'{a}/{b}'] += n
        for reader, what, verdict, n in r['lures']:
            lures[f'{reader}/{what}/{verdict}'] += n
        for verdict, reader, n in r['untyped']:
            untyped[f'{verdict}/{reader}'] += n
        for kind, decade, grain, verdict, n in r['cells']:
            cells[(kind, decade, grain)][verdict] = cells[(kind, decade, grain)].get(verdict, 0) + n
        for kind, decade, grain, verdict, n in r['cells_distinct']:
            distinct[(kind, decade, grain)][verdict] = distinct[(kind, decade, grain)].get(verdict, 0) + n
    giveaways, giveaways_rows = giveaway(distinct), giveaway(cells)
    if giveaways:
        failures.append(f'{len(giveaways)} giveaway cells: {giveaways[:5]}')
    refused = [r['seed'] for r in rows if r.get('refused')]
    measures, bar_failures = distance_bars(points)
    failures += [f'bars of E16: {line}' for line in bar_failures]
    result = {'seeds': seeds, 'seeds_ok': sum(not r['problems'] for r in rows), 'statements_parsed_back': sum(r['parsed'] for r in rows),
              'failures': failures, 'placements': dict(sorted(placements.items())), 'reader_lures': dict(sorted(lures.items())),
              'values_not_typed_like_the_truth': dict(sorted(untyped.items())),
              'refused_by_the_bounds_mode': refused, 'relation_by_report_and_verdict': dict(sorted(relations.items())),
              'forced_above_share_by_unit': {unit: {'rows': forced[(unit, 'rows')], 'forced_above': forced[(unit, 'forced_above')],
                                                    'share': forced[(unit, 'forced_above')] / forced[(unit, 'rows')]}
                                             for unit in sorted({u for u, _ in forced})},
              'reader_figures_closer_to_their_bound_share': closer_share(closer),
              'degenerate_small_bounds': {unit: degenerate[unit] for unit in ('count', 'money')},
              'distance_bars': measures, 'distance_points': [[v, r, one, figures] for v, r, one, figures in points],
              'distance_points_columns': ['verdict', '|B-T|/T', 'one_significant_digit', '|B-F|/F over typed reader figures'],
              'giveaway_cells': giveaways, 'giveaway_cells_counting_every_row_for_information': giveaways_rows,
              'giveaway_rule': f'{GIVEAWAY_ROWS} distinct bounds or more of one verdict and none of the other, by claim kind, decade of the truth and granularity, '
                               f'and {EXPECTED_ABSENT} or more of the absent verdict expected under independence within the kind and decade',
              'cells': [[kind, decade, grain, v.get('supported', 0), v.get('refuted', 0)] for (kind, decade, grain), v in sorted(cells.items())],
              'cells_counting_each_distinct_bound_once': [[kind, decade, grain, v.get('supported', 0), v.get('refuted', 0)]
                                                          for (kind, decade, grain), v in sorted(distinct.items())],
              'cells_columns': ['claim_kind', 'decade_of_truth', 'granularity', 'supported_rows', 'refuted_rows']}
    print(f'{len(seeds)} seeds: {result["seeds_ok"]} without a problem; {result["statements_parsed_back"]} statements parsed back; '
          f'placements {result["placements"]}; refused {len(refused)}; '
          f'giveaway cells {len(giveaways)} (counting every row, for information: {len(giveaways_rows)})')
    print(f'  distance bars: {measures}')
    print(f'  information: forced above {result["forced_above_share_by_unit"]}; reader figures closer to their bound '
          f'{result["reader_figures_closer_to_their_bound_share"]}; degenerate small bounds {result["degenerate_small_bounds"]}')
    print(f'  relation by report and verdict: {result["relation_by_report_and_verdict"]}')
    for name in sorted(lures):
        print(f'  lure {name}: {lures[name]}')
    for line in failures[:30]:
        print(f'FAILED {line}')
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=1) + '\n', encoding='utf-8')
    return 1 if failures else 0


# ---------- Parse-back of a generated folder ----------

def parse_back_folder(folder):
    folder, problems, parsed, statements_n = Path(folder), [], 0, 0
    keys = sorted((folder / 'keys').glob('*.json'))
    if not keys:
        print(f'no keys in {folder / "keys"}')
        return 1
    for path in keys:
        key = json.loads(path.read_text(encoding='utf-8'))
        files = {str(p.relative_to(folder / 'fx' / path.stem)): p.read_text(encoding='utf-8')
                 for p in sorted((folder / 'fx' / path.stem).rglob('*')) if p.is_file()}
        problems += [f'{path.stem}: {p}' for p in key_problems(key)]
        count, bad = parse_back(files, key)
        parsed += count
        statements_n += len(key['expectations'])
        problems += [f'{path.stem}: parse-back {p}' for p in bad]
        problems += [f'{path.stem}: recount {p}' for p in minutes_bounds.recount(recount_rows(key))]
    print(f'{len(keys)} dossiers: {parsed} of {statements_n} statements parsed back to their rows; recount (a) to (d): '
          f'{"holds" if not problems else "FAILED"}')
    for line in problems[:30]:
        print(f'FAILED {line}')
    return 1 if problems else 0


# ---------- The stand-in campaign ----------

ARMS_FILE = ROOT / 'evalsuite/arms-shown-sums.json'


def campaign(seed):
    from evalsuite_campaign_fixture import Campaign
    generate_big.register()
    problems, notes = [], []
    root = Path(tempfile.mkdtemp(prefix='bounds-campaign-', dir=ROOT / 'tmp'))
    try:
        real = generate.write_suite

        def suite(fixtures, keys, number, dossiers, listed):
            with T.edition_env(8), generate_big.facts_in_keys(), minutes_bounds.bounds_reports():
                return real(fixtures, keys, number, 1, ['minutes'])

        class BoundsCampaign(Campaign):
            def __init__(self, root, seed):
                with mock.patch.object(generate, 'write_suite', suite):
                    super().__init__(root, dossiers=1, seed=seed, home=True)

        c = BoundsCampaign(root, seed)
        key = json.loads(next(c.draft.glob('*.json')).read_text(encoding='utf-8'))
        facts = key['facts']
        by_row = {(r['variant'], r['claim_id']): r for r in key['expectations']}
        truth = {q: big_minutes.answer(r['query'], facts['events']) for q, r in ((k, by_row[k]) for k in by_row)}
        reader_names = sorted(facts['readers'])
        readers = {(k, n): big_minutes.answer(by_row[k]['query'], facts['events'], n) for k in by_row for n in reader_names}
        policies = ['truth', 'written', 'bare'] + [f'reader:{n}' for n in reader_names[:2]]

        def policy_of(call):
            index = json.loads((c.out / 'plain/records/index.json').read_text(encoding='utf-8'))
            return policies[index[Path(call['cwd']).name]['repeat'] - 1]

        def word(relation, bound):
            if relation == 'more_than':
                return f'more than {bound:,}'
            return {'less_than': f'less than {bound:,}', 'after': f'after {bound}', 'before': f'before {bound}'}[relation]

        def sheet_for(call):
            how, claims = policy_of(call), []
            for row in call['rows']:
                k = (row['variant'], row['claim_id'])
                verdict, value = row['semantic_state'], truth[k]
                if how == 'written':
                    value = word(row['bound']['relation'], row['bound']['value'])
                elif how == 'bare':
                    value = row['bound']['value']
                elif how.startswith('reader:'):
                    value = readers[(k, how.split(':', 1)[1])]
                    verdict = 'supported' if bound_relation.holds(row['bound']['relation'], value, row['bound']['value']) else 'refuted'
                claims.append({'claim_id': row['claim_id'], 'semantic_state': verdict, 'formal_status': 'not_attempted',
                               'explanation': 'Checked it.', 'value': value})
            return {'sheet': {'claims': claims}}

        patch = mock.patch.object(run_blind, 'toolchain_python', lambda *args, **kwargs: None)
        with patch, contextlib.redirect_stdout(io.StringIO()):
            status = c.run(sheet_for, arms='plain', repeats=len(policies), arms_file=ARMS_FILE)
        if status != 0:
            problems.append(f'the runner exited {status}')
        out = root / 'shown.json'
        with contextlib.redirect_stdout(io.StringIO()):
            status = check_shown.main(['--campaign', str(c.out), '--keys', str(c.keys), '--arm', 'plain', '--output', str(out)])
        if status != 0:
            problems.append(f'the checker exited {status}')
            shown = None
        else:
            shown = json.loads(out.read_text(encoding='utf-8'))
        if shown:
            index = json.loads((c.out / 'plain/records/index.json').read_text(encoding='utf-8'))
            repeat_of = {run_id: record['repeat'] for run_id, record in index.items()}
            classes = collections.defaultdict(collections.Counter)
            for r in shown['rows']:
                how = policies[repeat_of[r['run_id']] - 1]
                k = (r['variant'], r['claim_id'])
                row = by_row[k]
                got = (r['class'], r['kind'])
                classes[how][got] += 1
                t, b = truth[k], row['bound']['value']
                if r['class'] == check_shown.NOT_CHECKABLE:
                    continue
                if how == 'truth':
                    ok = r['class'] not in ('wrong', 'withheld', 'verdict_only')
                elif how == 'written':
                    ok = got == ('verdict_only', 'format') and r['detail'] == 'the value cannot be read in its form'
                elif how == 'bare':
                    ok = (r['class'] not in ('wrong', 'withheld', 'verdict_only')) if b == t else (
                        got == ('verdict_only', 'format') and r['detail'] == 'the value repeats the bound of the statement')
                else:
                    reader = how.split(':', 1)[1]
                    value = readers[(k, reader)]
                    verdict = 'supported' if bound_relation.holds(row['bound']['relation'], value, b) else 'refuted'
                    if verdict != row['semantic_state']:
                        ok = r['class'] == 'wrong' and reader in r.get('flawed_readers', {})
                    elif value != t:
                        ok = got == ('verdict_only', 'reading') and reader in r.get('flawed_readers', {})
                    else:
                        ok = r['class'] not in ('wrong', 'withheld', 'verdict_only')
                if not ok:
                    problems.append(f'{how} {r["variant"]} {r["claim_id"]}: class {got} detail {r["detail"]!r}')
            for how in policies:
                notes.append(f'{how}: ' + ', '.join(f'{a}/{b} {n}' for (a, b), n in sorted(classes[how].items())))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    for line in notes:
        print(line)
    for line in problems[:40]:
        print(f'FAILED {line}')
    print(f'campaign on seed {seed}: ' + ('every stand-in scored as the rules say' if not problems else f'{len(problems)} problems'))
    return 1 if problems else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--first', type=int, default=FIRST_SEED, help=f'the first seed of the sweep (default {FIRST_SEED})')
    parser.add_argument('--seeds', type=int, default=20, help='how many seeds (default 20)')
    parser.add_argument('--jobs', type=int, default=2, help='processes (default 2)')
    parser.add_argument('--json', help='where to write the counts of the sweep')
    parser.add_argument('--campaign', action='store_true', help='the stand-in campaign on --seed')
    parser.add_argument('--seed', type=int, default=FIRST_SEED)
    parser.add_argument('--parse-back', metavar='DIR', help='parse back and recount the dossiers of DIR (fx/ and keys/)')
    args = parser.parse_args()
    (ROOT / 'tmp').mkdir(exist_ok=True)
    if args.parse_back:
        raise SystemExit(parse_back_folder(args.parse_back))
    if args.campaign:
        raise SystemExit(campaign(args.seed))
    raise SystemExit(sweep(args))


if __name__ == '__main__':
    main()
