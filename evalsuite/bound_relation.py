"""The relations of a statement that gives a bound (minutes edition 8 with `BIG_MINUTES_REPORTS=bounds`). Standard library only.

A statement of such a report does not state a figure, it says that a figure lies on one side of a stated bound:

    more_than, less_than   a number (a sum of pounds, or a count)     strictly above or strictly below the bound
    after, before          a date written YYYY-MM-DD                  strictly later or strictly earlier than the bound

The generator (`minutes_bounds.py`, `generate_big.py`) and the checker (`check_shown.py`) both decide a statement through
`holds`, so that the key and the scoring cannot disagree on what a bound means. Both comparisons are strict: a value equal
to the bound does not satisfy the relation.
"""
import re

RELATIONS = {'more_than': 'number', 'less_than': 'number', 'after': 'date', 'before': 'date'}
_DATE = re.compile(r'\d{4}-\d{2}-\d{2}', re.ASCII)      # ASCII digits only


def holds(relation, value, bound):
    """Whether `value` stands in `relation` to `bound`. Numbers: `value` an int or a float (not a bool) and `bound` an int (not a
    bool). Dates: both strings of the form YYYY-MM-DD, compared as strings. Any other input is False (a value that is not
    established, or `none`, satisfies no bound). An unknown relation is an error: never call this on an unvalidated relation."""
    if relation not in RELATIONS:
        raise ValueError(f'Unknown bound relation: {relation!r}')
    if RELATIONS[relation] == 'number':
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if isinstance(bound, bool) or not isinstance(bound, int):
            return False
        return value > bound if relation == 'more_than' else value < bound
    if not (isinstance(value, str) and isinstance(bound, str) and _DATE.fullmatch(value) and _DATE.fullmatch(bound)):
        return False
    return value > bound if relation == 'after' else value < bound
