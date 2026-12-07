#!/usr/bin/env python3
"""Zero-dependency deterministic binary and dossier preflight scanner.

Scans a dossier `sources/` directory and produces a concise, factual inventory
exposing hidden format signals before an audit begins:
  - PDFs: page count, extractable `pdftotext` characters per page, explicit flags
    for 0-text / low-text pages requiring visual rendering, plus annotation hints.
  - DOCX: pending OOXML tracked insertions (`w:ins`) and deletions (`w:del`),
    strikethrough runs (`w:strike` / `w:dstrike`), footnotes (`word/footnotes.xml`),
    endnotes (`word/endnotes.xml`), comments (`word/comments.xml`), and non-empty
    headers/footers.
  - XLSX: hidden sheets, comments, and every formula cell (`<f>`) evaluated with
    a safe recursive `Decimal` evaluator (no `eval`) compared against its cached
    XML value (`<v>`), flagging stale caches and propagating live values across
    dependent cells.
  - Text/Markdown/tabular files: line and word counts.

Uses only the Python 3.12 standard library plus system `pdftotext` when present.
"""
from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP, ROUND_UP
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile


LOW_TEXT_CHARS = 40
MAX_ZIP_MEMBER_BYTES = 32 * 1024 * 1024
MAX_SNIPPET_CHARS = 240
MAX_PDF_SCAN_BYTES = 64 * 1024 * 1024
TEXT_SUMMARY_LIST_LIMIT = 25
REL_TOL = Decimal('1e-9')
ABS_TOL = Decimal('1e-9')

W_NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
S_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
R_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG_REL_NS = 'http://schemas.openxmlformats.org/package/2006/relationships'


def _sha256_prefix(path: Path, length: int = 12) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()[:length]


def _compact_ranges(pages: list[int]) -> str:
    if not pages:
        return ''
    nums = sorted(set(pages))
    ranges: list[str] = []
    start = prev = nums[0]
    for p in nums[1:]:
        if p == prev + 1:
            prev = p
        else:
            ranges.append(f'{start}' if start == prev else f'{start}-{prev}')
            start = prev = p
    ranges.append(f'{start}' if start == prev else f'{start}-{prev}')
    return ', '.join(ranges)


def _norm_snippet(text: str, limit: int = MAX_SNIPPET_CHARS) -> str:
    cleaned = re.sub(r'\s+', ' ', text).strip()
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + '…'


def _safe_read_zip_member(zf: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_ZIP_MEMBER_BYTES:
        return None
    data = zf.read(info)
    return data if len(data) <= MAX_ZIP_MEMBER_BYTES else None


# ---------- PDF inspection ----------

def _pdf_page_count_pdfinfo(path: Path) -> int | None:
    pdfinfo = shutil.which('pdfinfo')
    if not pdfinfo:
        return None
    try:
        res = subprocess.run([pdfinfo, str(path)], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    m = re.search(r'(?m)^Pages:\s+(\d+)\s*$', res.stdout)
    return int(m.group(1)) if m else None


def _pdf_embedded_image_pages(path: Path, *, min_dim: int = 16) -> list[dict]:
    """Return per-page counts of embedded raster images via Poppler `pdfimages -list`."""
    pdfimages = shutil.which('pdfimages')
    if not pdfimages:
        return []
    try:
        res = subprocess.run([pdfimages, '-list', str(path)], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []
    by_page: dict[int, list[str]] = {}
    for line in res.stdout.splitlines()[2:]:
        parts = line.split()
        if len(parts) < 5 or not parts[0].isdigit():
            continue
        if parts[2] != 'image':
            continue
        try:
            page = int(parts[0])
            w, h = int(parts[3]), int(parts[4])
        except ValueError:
            continue
        if max(w, h) < min_dim:
            continue
        by_page.setdefault(page, []).append(f'{w}x{h}')
    return [{'page': p, 'count': len(dims), 'sizes': dims[:6]} for p, dims in sorted(by_page.items())]


def inspect_pdf(path: Path, *, low_text_threshold: int = LOW_TEXT_CHARS) -> dict:
    info: dict = {
        'pages': None,
        'total_non_ws_chars': None,
        'zero_text_pages': [],
        'low_text_pages': [],
        'embedded_image_pages': [],
        'per_page_chars': [],
        'annotations_hint': [],
        'flags': [],
        'error': None,
    }
    page_count = _pdf_page_count_pdfinfo(path)
    pdftotext = shutil.which('pdftotext')
    if not pdftotext:
        info['pages'] = page_count
        info['error'] = 'pdftotext not found on PATH'
        info['flags'].append('PDFTOTEXT_UNAVAILABLE')
        return info

    try:
        res = subprocess.run(
            [pdftotext, str(path), '-'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        info['pages'] = page_count
        info['error'] = f'pdftotext failed: {exc}'
        info['flags'].append('PDFTOTEXT_ERROR')
        return info

    if res.returncode != 0:
        info['pages'] = page_count
        info['error'] = res.stderr.decode('utf-8', errors='replace').strip()[:200] or f'exit {res.returncode}'
        info['flags'].append('PDFTOTEXT_ERROR')
        return info

    text = res.stdout.decode('utf-8', errors='replace')
    raw_pages = text.split('\x0c')
    # pdftotext emits a trailing form-feed after the last page.
    if raw_pages and raw_pages[-1] == '':
        raw_pages.pop()
    if page_count is None:
        page_count = len(raw_pages)
    elif len(raw_pages) < page_count:
        raw_pages.extend([''] * (page_count - len(raw_pages)))

    per_page = [len(re.sub(r'\s+', '', page_text)) for page_text in raw_pages]
    zero_pages = [idx + 1 for idx, cnt in enumerate(per_page) if cnt == 0]
    low_pages = [idx + 1 for idx, cnt in enumerate(per_page) if 0 < cnt < low_text_threshold]

    info['pages'] = page_count
    info['total_non_ws_chars'] = sum(per_page)
    info['zero_text_pages'] = zero_pages
    info['low_text_pages'] = low_pages
    info['per_page_chars'] = per_page if len(per_page) <= 30 else []
    if zero_pages:
        info['flags'].append('VISUAL_RENDER_REQUIRED_ZERO_TEXT')
    if low_pages:
        info['flags'].append('VISUAL_RENDER_RECOMMENDED_LOW_TEXT')

    # Embedded raster images on text-bearing pages (e.g. stamped riders, scanned addenda, tables as images)
    img_entries = _pdf_embedded_image_pages(path)
    zero_set = set(zero_pages)
    text_page_imgs = [e for e in img_entries if e['page'] not in zero_set]
    info['embedded_image_pages'] = text_page_imgs
    if text_page_imgs:
        info['flags'].append('PDF_EMBEDDED_IMAGES_ON_TEXT_PAGES')

    # Lightweight raw-byte scan for strikeout / sticky-note / free-text annotations.
    try:
        if path.stat().st_size <= MAX_PDF_SCAN_BYTES:
            raw = path.read_bytes()
            for label, pat in (
                ('StrikeOut', rb'/Subtype\s*/StrikeOut\b'),
                ('TextNote', rb'/Subtype\s*/Text\b'),
                ('FreeText', rb'/Subtype\s*/FreeText\b'),
                ('Highlight', rb'/Subtype\s*/Highlight\b'),
                ('Ink', rb'/Subtype\s*/Ink\b'),
            ):
                hits = len(re.findall(pat, raw))
                if hits:
                    info['annotations_hint'].append(f'{label}:{hits}')
            if info['annotations_hint']:
                info['flags'].append('PDF_ANNOTATIONS_PRESENT')
    except OSError:
        pass

    return info


# ---------- DOCX inspection ----------

def _xml_text(elem: ET.Element, tag_names: set[str] | None = None) -> str:
    parts: list[str] = []
    for node in elem.iter():
        if tag_names is None:
            if node.tag in (f'{{{W_NS}}}t', f'{{{W_NS}}}delText'):
                if node.text:
                    parts.append(node.text)
            elif node.tag == f'{{{W_NS}}}tab':
                parts.append(' ')
            elif node.tag in (f'{{{W_NS}}}br', f'{{{W_NS}}}cr'):
                parts.append(' ')
        else:
            if node.tag in tag_names and node.text:
                parts.append(node.text)
    return ''.join(parts)


def _is_enabled_w_bool(elem: ET.Element | None) -> bool:
    if elem is None:
        return False
    val = elem.attrib.get(f'{{{W_NS}}}val', 'true').strip().lower()
    return val not in ('0', 'false', 'off', 'none')


def inspect_docx(path: Path) -> dict:
    info: dict = {
        'insertions': [],
        'deletions': [],
        'strikethroughs': [],
        'footnotes': [],
        'endnotes': [],
        'comments': [],
        'headers_footers': [],
        'flags': [],
        'error': None,
    }
    try:
        with zipfile.ZipFile(path, 'r') as zf:
            names = set(zf.namelist())
            xml_targets = ['word/document.xml'] + sorted(
                n for n in names if re.fullmatch(r'word/(?:header|footer)\d+\.xml', n)
            )
            for member in xml_targets:
                raw = _safe_read_zip_member(zf, member)
                if raw is None:
                    continue
                try:
                    root = ET.fromstring(raw)
                except ET.ParseError as exc:
                    info['error'] = f'{member}: XML parse error: {exc}'
                    continue

                if member != 'word/document.xml':
                    hf_text = _norm_snippet(_xml_text(root))
                    if hf_text:
                        info['headers_footers'].append({'part': member, 'text': hf_text})

                paragraphs = list(root.iter(f'{{{W_NS}}}p'))
                for p_idx, para in enumerate(paragraphs, 1):
                    for ins in para.iter(f'{{{W_NS}}}ins'):
                        snippet = _norm_snippet(_xml_text(ins))
                        if snippet:
                            info['insertions'].append({
                                'part': member,
                                'paragraph': p_idx,
                                'id': ins.attrib.get(f'{{{W_NS}}}id', ''),
                                'author': ins.attrib.get(f'{{{W_NS}}}author', ''),
                                'date': ins.attrib.get(f'{{{W_NS}}}date', ''),
                                'text': snippet,
                            })
                    for dele in para.iter(f'{{{W_NS}}}del'):
                        snippet = _norm_snippet(_xml_text(dele))
                        if snippet:
                            info['deletions'].append({
                                'part': member,
                                'paragraph': p_idx,
                                'id': dele.attrib.get(f'{{{W_NS}}}id', ''),
                                'author': dele.attrib.get(f'{{{W_NS}}}author', ''),
                                'date': dele.attrib.get(f'{{{W_NS}}}date', ''),
                                'text': snippet,
                            })
                    # Track strikethrough runs outside w:del
                    del_runs = {r for d in para.iter(f'{{{W_NS}}}del') for r in d.iter(f'{{{W_NS}}}r')}
                    for run in para.iter(f'{{{W_NS}}}r'):
                        if run in del_runs:
                            continue
                        rpr = run.find(f'{{{W_NS}}}rPr')
                        if rpr is not None and (
                            _is_enabled_w_bool(rpr.find(f'{{{W_NS}}}strike'))
                            or _is_enabled_w_bool(rpr.find(f'{{{W_NS}}}dstrike'))
                        ):
                            snippet = _norm_snippet(_xml_text(run))
                            if snippet:
                                info['strikethroughs'].append({
                                    'part': member,
                                    'paragraph': p_idx,
                                    'text': snippet,
                                })

            for key, member, item_tag in (
                ('footnotes', 'word/footnotes.xml', f'{{{W_NS}}}footnote'),
                ('endnotes', 'word/endnotes.xml', f'{{{W_NS}}}endnote'),
                ('comments', 'word/comments.xml', f'{{{W_NS}}}comment'),
            ):
                raw = _safe_read_zip_member(zf, member)
                if raw is None:
                    continue
                try:
                    root = ET.fromstring(raw)
                except ET.ParseError:
                    continue
                for elem in root.findall(item_tag):
                    nid = elem.attrib.get(f'{{{W_NS}}}id', '')
                    ntype = elem.attrib.get(f'{{{W_NS}}}type', '')
                    if ntype in ('separator', 'continuationSeparator', 'continuationNotice'):
                        continue
                    snippet = _norm_snippet(_xml_text(elem))
                    if not snippet and nid in ('-1', '0'):
                        continue
                    if snippet:
                        entry = {'id': nid, 'text': snippet}
                        if key == 'comments':
                            entry['author'] = elem.attrib.get(f'{{{W_NS}}}author', '')
                            entry['date'] = elem.attrib.get(f'{{{W_NS}}}date', '')
                        info[key].append(entry)
    except (zipfile.BadZipFile, OSError) as exc:
        info['error'] = f'Failed to read DOCX zip: {exc}'
        info['flags'].append('DOCX_READ_ERROR')
        return info

    if info['insertions'] or info['deletions']:
        info['flags'].append('DOCX_TRACKED_CHANGES')
    if info['strikethroughs']:
        info['flags'].append('DOCX_STRIKETHROUGH')
    if info['footnotes']:
        info['flags'].append('DOCX_FOOTNOTES')
    if info['endnotes']:
        info['flags'].append('DOCX_ENDNOTES')
    if info['comments']:
        info['flags'].append('DOCX_COMMENTS')
    return info


# ---------- Safe XLSX Decimal formula evaluator ----------

_CELL_REF_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d+)$")
_TOKEN_RE = re.compile(
    r"""
    \s*(?:
      (?P<STRING>"(?:""|[^"])*") |
      (?P<QREF>'(?:''|[^'])*'!\$?[A-Za-z]{1,3}\$?\d+(?::\$?[A-Za-z]{1,3}\$?\d+)?) |
      (?P<SREF>[A-Za-z0-9_.]+!\$?[A-Za-z]{1,3}\$?\d+(?::\$?[A-Za-z]{1,3}\$?\d+)?) |
      (?P<RANGE>\$?[A-Za-z]{1,3}\$?\d+:\$?[A-Za-z]{1,3}\$?\d+) |
      (?P<NUMBER>(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?) |
      (?P<OP><>|<=|>=|[+\-*/^=<>(),]) |
      (?P<IDENT>\$?[A-Za-z_][A-Za-z0-9_.$]*) |
      (?P<BAD>.)
    )
    """,
    re.VERBOSE,
)


class _FormulaError(Exception):
    pass


def _col_to_num(col: str) -> int:
    n = 0
    for ch in col.upper():
        n = n * 26 + (ord(ch) - ord('A') + 1)
    return n


def _num_to_col(n: int) -> str:
    chars: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord('A') + rem))
    return ''.join(reversed(chars))


def _split_coord(coord: str) -> tuple[int, int]:
    m = _CELL_REF_RE.fullmatch(coord.strip())
    if not m:
        raise _FormulaError(f'bad coord {coord!r}')
    return _col_to_num(m.group(1)), int(m.group(2))


def _norm_coord(coord: str) -> str:
    c, r = _split_coord(coord)
    return f'{_num_to_col(c)}{r}'


def _parse_decimal(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    s = raw.strip()
    if not s:
        return None
    try:
        val = Decimal(s)
        return val if val.is_finite() else None
    except InvalidOperation:
        return None


def _fmt_decimal(val: Decimal | bool | str | None) -> str:
    if val is None:
        return ''
    if isinstance(val, bool):
        return 'TRUE' if val else 'FALSE'
    if isinstance(val, str):
        return val
    q = val.normalize()
    if q == 0:
        return '0'
    # Avoid scientific notation for ordinary human-scale numbers
    txt = format(q, 'f')
    if '.' in txt:
        txt = txt.rstrip('0').rstrip('.')
    return txt


def _to_number(val: object) -> Decimal:
    if val is None:
        return Decimal(0)
    if isinstance(val, bool):
        return Decimal(1 if val else 0)
    if isinstance(val, Decimal):
        return val
    if isinstance(val, str):
        d = _parse_decimal(val)
        if d is not None:
            return d
        if val == '':
            return Decimal(0)
    raise _FormulaError(f'non-numeric operand: {val!r}')


def _to_bool(val: object) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, Decimal):
        return val != 0
    if val is None:
        return False
    raise _FormulaError(f'non-boolean operand: {val!r}')


class _WorkbookEvaluator:
    def __init__(self, sheets: dict[str, dict[str, dict]]):
        self.sheets = sheets
        self.sheet_lookup = {name.lower(): name for name in sheets}
        self.cache: dict[tuple[str, str], tuple[bool, object, str | None]] = {}
        self.active: set[tuple[str, str]] = set()

    def _resolve_sheet(self, raw_sheet: str) -> str:
        s = raw_sheet.strip()
        if s.startswith("'") and s.endswith("'"):
            s = s[1:-1].replace("''", "'")
        resolved = self.sheet_lookup.get(s.lower())
        if resolved is None:
            raise _FormulaError(f'unknown sheet {raw_sheet!r}')
        return resolved

    def eval_cell(self, sheet: str, coord: str) -> tuple[bool, object, str | None]:
        key = (sheet, _norm_coord(coord))
        if key in self.cache:
            return self.cache[key]
        if key in self.active:
            return False, None, 'circular reference'
        cell = self.sheets.get(sheet, {}).get(key[1])
        if cell is None:
            return True, None, None
        formula = cell.get('formula')
        if formula is None:
            return True, cell.get('value'), None
        self.active.add(key)
        try:
            val = self._eval_formula(sheet, formula)
            res = (True, val, None)
        except _FormulaError as exc:
            res = (False, None, str(exc))
        except (InvalidOperation, ZeroDivisionError, OverflowError, ValueError) as exc:
            res = (False, None, f'arithmetic error: {exc}')
        finally:
            self.active.remove(key)
        self.cache[key] = res
        return res

    def _expand_range(self, sheet: str, ref_range: str) -> list[object]:
        if '!' in ref_range:
            s_part, r_part = ref_range.rsplit('!', 1)
            target_sheet = self._resolve_sheet(s_part)
        else:
            target_sheet = sheet
            r_part = ref_range
        start, end = r_part.split(':', 1)
        c1, r1 = _split_coord(start)
        c2, r2 = _split_coord(end)
        if c1 > c2:
            c1, c2 = c2, c1
        if r1 > r2:
            r1, r2 = r2, r1
        if (c2 - c1 + 1) * (r2 - r1 + 1) > 10000:
            raise _FormulaError(f'range too large: {ref_range}')
        vals: list[object] = []
        for r in range(r1, r2 + 1):
            for c in range(c1, c2 + 1):
                ok, v, err = self.eval_cell(target_sheet, f'{_num_to_col(c)}{r}')
                if not ok:
                    raise _FormulaError(err or 'dependency unevaluated')
                vals.append(v)
        return vals

    def _eval_formula(self, sheet: str, formula: str) -> object:
        expr = formula.strip()
        if expr.startswith('='):
            expr = expr[1:].strip()
        if not expr:
            raise _FormulaError('empty formula')
        tokens: list[tuple[str, str]] = []
        pos = 0
        while pos < len(expr):
            m = _TOKEN_RE.match(expr, pos)
            if not m:
                raise _FormulaError(f'unexpected syntax at {pos}')
            pos = m.end()
            kind = m.lastgroup
            if kind is None:
                continue
            val = m.group(kind)
            if kind == 'BAD':
                raise _FormulaError(f'unsupported token {val!r}')
            tokens.append((kind, val))
        if not tokens:
            raise _FormulaError('empty formula')
        parser = _FormulaParser(self, sheet, tokens)
        result = parser.parse_comparison()
        if parser.pos != len(tokens):
            raise _FormulaError(f'trailing token {tokens[parser.pos][1]!r}')
        return result


class _FormulaParser:
    def __init__(self, ev: _WorkbookEvaluator, sheet: str, tokens: list[tuple[str, str]]):
        self.ev = ev
        self.sheet = sheet
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def consume(self) -> tuple[str, str]:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def parse_comparison(self) -> object:
        left = self.parse_additive()
        while (tok := self.peek()) and tok[0] == 'OP' and tok[1] in ('=', '<>', '<', '<=', '>', '>='):
            op = self.consume()[1]
            right = self.parse_additive()
            if isinstance(left, str) and isinstance(right, str):
                a, b = left.lower(), right.lower()
            elif isinstance(left, bool) and isinstance(right, bool):
                a, b = left, right
            else:
                a, b = _to_number(left), _to_number(right)
            if op == '=':
                left = a == b
            elif op == '<>':
                left = a != b
            elif op == '<':
                left = a < b
            elif op == '<=':
                left = a <= b
            elif op == '>':
                left = a > b
            else:
                left = a >= b
        return left

    def parse_additive(self) -> object:
        left = self.parse_multiplicative()
        while (tok := self.peek()) and tok[0] == 'OP' and tok[1] in ('+', '-'):
            op = self.consume()[1]
            right = self.parse_multiplicative()
            a, b = _to_number(left), _to_number(right)
            left = a + b if op == '+' else a - b
        return left

    def parse_multiplicative(self) -> object:
        left = self.parse_power()
        while (tok := self.peek()) and tok[0] == 'OP' and tok[1] in ('*', '/'):
            op = self.consume()[1]
            right = self.parse_power()
            a, b = _to_number(left), _to_number(right)
            if op == '*':
                left = a * b
            else:
                if b == 0:
                    raise _FormulaError('division by zero')
                left = a / b
        return left

    def parse_power(self) -> object:
        left = self.parse_unary()
        if (tok := self.peek()) and tok[0] == 'OP' and tok[1] == '^':
            self.consume()
            right = self.parse_power()
            a, b = _to_number(left), _to_number(right)
            if b == int(b) and abs(int(b)) <= 1000:
                return a ** int(b)
            return Decimal(str(float(a) ** float(b)))
        return left

    def parse_unary(self) -> object:
        tok = self.peek()
        if tok and tok[0] == 'OP' and tok[1] in ('+', '-'):
            op = self.consume()[1]
            val = _to_number(self.parse_unary())
            return -val if op == '-' else val
        return self.parse_primary()

    def parse_primary(self) -> object:
        tok = self.peek()
        if tok is None:
            raise _FormulaError('unexpected end of formula')
        kind, val = tok
        if kind == 'NUMBER':
            self.consume()
            d = _parse_decimal(val)
            if d is None:
                raise _FormulaError(f'invalid number {val!r}')
            return d
        if kind == 'STRING':
            self.consume()
            return val[1:-1].replace('""', '"')
        if kind == 'OP' and val == '(':
            self.consume()
            inner = self.parse_comparison()
            if self.peek() != ('OP', ')'):
                raise _FormulaError('missing closing paren')
            self.consume()
            return inner
        if kind in ('QREF', 'SREF'):
            self.consume()
            if ':' in val:
                raise _FormulaError(f'unexpected range outside function: {val}')
            s_part, c_part = val.rsplit('!', 1)
            target_sheet = self.ev._resolve_sheet(s_part)
            ok, v, err = self.ev.eval_cell(target_sheet, c_part)
            if not ok:
                raise _FormulaError(err or 'dependency unevaluated')
            return v
        if kind == 'RANGE':
            raise _FormulaError(f'unexpected range outside function: {val}')
        if kind == 'IDENT':
            self.consume()
            if self.peek() == ('OP', '('):
                return self._parse_call(val.upper())
            up = val.upper()
            if up == 'TRUE':
                return True
            if up == 'FALSE':
                return False
            if _CELL_REF_RE.fullmatch(val):
                ok, v, err = self.ev.eval_cell(self.sheet, val)
                if not ok:
                    raise _FormulaError(err or 'dependency unevaluated')
                return v
            raise _FormulaError(f'unsupported identifier {val!r}')
        raise _FormulaError(f'unexpected token {val!r}')

    def _parse_arg_raw(self) -> tuple[bool, object]:
        tok = self.peek()
        if tok and ((tok[0] == 'RANGE') or (tok[0] in ('QREF', 'SREF') and ':' in tok[1])):
            nxt = self.tokens[self.pos + 1] if self.pos + 1 < len(self.tokens) else None
            if nxt is None or (nxt[0] == 'OP' and nxt[1] in (',', ')')):
                self.consume()
                return True, self.ev._expand_range(self.sheet, tok[1])
        return False, self.parse_comparison()

    def _parse_call(self, name: str) -> object:
        self.consume()  # '('
        if name.startswith('_XLFN.'):
            name = name[6:]
        # Lazy short-circuit for IF and IFERROR
        if name == 'IF':
            if self.peek() == ('OP', ')'):
                raise _FormulaError('IF requires arguments')
            cond = _to_bool(self.parse_comparison())
            if self.peek() != ('OP', ','):
                raise _FormulaError('IF missing true branch')
            self.consume()
            if cond:
                res = self.parse_comparison()
                if self.peek() == ('OP', ','):
                    self.consume()
                    self._skip_arg()
            else:
                self._skip_arg()
                if self.peek() == ('OP', ','):
                    self.consume()
                    res = self.parse_comparison()
                else:
                    res = False
            if self.peek() != ('OP', ')'):
                raise _FormulaError('IF missing closing paren')
            self.consume()
            return res

        if name == 'IFERROR':
            try:
                res = self.parse_comparison()
                if self.peek() != ('OP', ','):
                    raise _FormulaError('IFERROR missing fallback')
                self.consume()
                self._skip_arg()
                if self.peek() != ('OP', ')'):
                    raise _FormulaError('IFERROR missing closing paren')
                self.consume()
                return res
            except _FormulaError:
                self._skip_to_comma()
                if self.peek() != ('OP', ','):
                    raise _FormulaError('IFERROR missing fallback')
                self.consume()
                fb = self.parse_comparison()
                if self.peek() != ('OP', ')'):
                    raise _FormulaError('IFERROR missing closing paren')
                self.consume()
                return fb

        args: list[tuple[bool, object]] = []
        if self.peek() != ('OP', ')'):
            while True:
                args.append(self._parse_arg_raw())
                if self.peek() == ('OP', ','):
                    self.consume()
                    continue
                break
        if self.peek() != ('OP', ')'):
            raise _FormulaError(f'{name}: missing closing paren')
        self.consume()

        def numeric_items() -> list[Decimal]:
            out: list[Decimal] = []
            for is_rng, item in args:
                if is_rng:
                    for v in item:  # type: ignore[union-attr]
                        if isinstance(v, Decimal):
                            out.append(v)
                else:
                    if item is not None:
                        out.append(_to_number(item))
            return out

        def scalar_arg(i: int) -> object:
            is_rng, item = args[i]
            if is_rng:
                raise _FormulaError(f'{name}: expected scalar argument')
            return item

        if name == 'SUM':
            return sum(numeric_items(), Decimal(0))
        if name in ('AVERAGE', 'AVG'):
            nums = numeric_items()
            if not nums:
                raise _FormulaError('AVERAGE of empty range')
            return sum(nums, Decimal(0)) / Decimal(len(nums))
        if name == 'MIN':
            nums = numeric_items()
            return min(nums) if nums else Decimal(0)
        if name == 'MAX':
            nums = numeric_items()
            return max(nums) if nums else Decimal(0)
        if name == 'MEDIAN':
            nums = numeric_items()
            if not nums:
                raise _FormulaError('MEDIAN of empty range')
            return Decimal(str(statistics.median(nums)))
        if name == 'COUNT':
            return Decimal(len(numeric_items()))
        if name == 'COUNTA':
            cnt = 0
            for is_rng, item in args:
                if is_rng:
                    cnt += sum(1 for v in item if v is not None and v != '')  # type: ignore[union-attr]
                elif item is not None and item != '':
                    cnt += 1
            return Decimal(cnt)
        if name == 'PRODUCT':
            nums = numeric_items()
            acc = Decimal(1)
            for x in nums:
                acc *= x
            return acc
        if name == 'SUMPRODUCT':
            if not args:
                raise _FormulaError('SUMPRODUCT requires arguments')
            vecs = [item if is_rng else [item] for is_rng, item in args]
            length = len(vecs[0])  # type: ignore[arg-type]
            if any(len(v) != length for v in vecs):  # type: ignore[arg-type]
                raise _FormulaError('SUMPRODUCT length mismatch')
            total = Decimal(0)
            for i in range(length):
                prod = Decimal(1)
                for v in vecs:
                    elem = v[i]  # type: ignore[index]
                    prod *= elem if isinstance(elem, Decimal) else (Decimal(1 if elem else 0) if isinstance(elem, bool) else Decimal(0))
                total += prod
            return total
        if name == 'ABS' and len(args) == 1:
            return abs(_to_number(scalar_arg(0)))
        if name == 'SQRT' and len(args) == 1:
            x = _to_number(scalar_arg(0))
            if x < 0:
                raise _FormulaError('SQRT of negative')
            return x.sqrt()
        if name == 'POWER' and len(args) == 2:
            a, b = _to_number(scalar_arg(0)), _to_number(scalar_arg(1))
            return a ** int(b) if b == int(b) and abs(int(b)) <= 1000 else Decimal(str(float(a) ** float(b)))
        if name in ('ROUND', 'ROUNDUP', 'ROUNDDOWN') and len(args) == 2:
            x = _to_number(scalar_arg(0))
            digits = int(_to_number(scalar_arg(1)))
            mode = ROUND_HALF_UP if name == 'ROUND' else (ROUND_UP if name == 'ROUNDUP' else ROUND_DOWN)
            quant = Decimal(10) ** (-digits)
            return x.quantize(quant, rounding=mode)
        if name == 'INT' and len(args) == 1:
            return _to_number(scalar_arg(0)).to_integral_value(rounding=ROUND_FLOOR)
        if name in ('FLOOR', 'CEILING') and len(args) == 2:
            x, sig = _to_number(scalar_arg(0)), _to_number(scalar_arg(1))
            if sig == 0:
                return Decimal(0)
            q = (x / sig).to_integral_value(rounding=ROUND_FLOOR if name == 'FLOOR' else ROUND_CEILING)
            return q * sig
        if name == 'AND':
            vals = []
            for is_rng, item in args:
                seq = item if is_rng else [item]
                for v in seq:  # type: ignore[union-attr]
                    if v is not None:
                        vals.append(_to_bool(v))
            return all(vals)
        if name == 'OR':
            vals = []
            for is_rng, item in args:
                seq = item if is_rng else [item]
                for v in seq:  # type: ignore[union-attr]
                    if v is not None:
                        vals.append(_to_bool(v))
            return any(vals)
        if name == 'NOT' and len(args) == 1:
            return not _to_bool(scalar_arg(0))
        raise _FormulaError(f'unsupported function {name}')

    def _skip_arg(self) -> None:
        depth = 0
        while (tok := self.peek()) is not None:
            if tok == ('OP', '('):
                depth += 1
            elif tok == ('OP', ')'):
                if depth == 0:
                    return
                depth -= 1
            elif tok == ('OP', ',') and depth == 0:
                return
            self.consume()

    def _skip_to_comma(self) -> None:
        self._skip_arg()


def _values_match(computed: object, cached: object) -> bool:
    if isinstance(computed, bool) and isinstance(cached, bool):
        return computed == cached
    if isinstance(computed, Decimal) and isinstance(cached, Decimal):
        diff = abs(computed - cached)
        scale = max(abs(computed), abs(cached))
        return diff <= max(ABS_TOL, REL_TOL * scale)
    if isinstance(computed, str) and isinstance(cached, str):
        return computed == cached
    return False


def _load_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    raw = _safe_read_zip_member(zf, 'xl/sharedStrings.xml')
    if raw is None:
        return []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []
    strings: list[str] = []
    for si in root.findall(f'{{{S_NS}}}si'):
        parts = [t.text or '' for t in si.iter(f'{{{S_NS}}}t')]
        strings.append(''.join(parts))
    return strings


def _workbook_sheets(zf: zipfile.ZipFile) -> list[tuple[str, str, str]]:
    """Return list of (sheet_name, zip_path, state)."""
    wb_raw = _safe_read_zip_member(zf, 'xl/workbook.xml')
    if wb_raw is None:
        return []
    rels_raw = _safe_read_zip_member(zf, 'xl/_rels/workbook.xml.rels')
    rid_map: dict[str, str] = {}
    if rels_raw is not None:
        try:
            rroot = ET.fromstring(rels_raw)
            for rel in rroot.findall(f'{{{PKG_REL_NS}}}Relationship'):
                rid = rel.attrib.get('Id', '')
                target = rel.attrib.get('Target', '').lstrip('/')
                if target and not target.startswith('xl/'):
                    target = 'xl/' + target
                if rid and target:
                    rid_map[rid] = target
        except ET.ParseError:
            pass
    root = ET.fromstring(wb_raw)
    result: list[tuple[str, str, str]] = []
    sheets_el = root.find(f'{{{S_NS}}}sheets')
    if sheets_el is None:
        return []
    for idx, sh in enumerate(sheets_el.findall(f'{{{S_NS}}}sheet'), 1):
        name = sh.attrib.get('name', f'Sheet{idx}')
        rid = sh.attrib.get(f'{{{R_NS}}}id', '')
        state = sh.attrib.get('state', 'visible')
        target = rid_map.get(rid, f'xl/worksheets/sheet{idx}.xml')
        result.append((name, target, state))
    return result


def inspect_xlsx(path: Path) -> dict:
    info: dict = {
        'sheets': [],
        'hidden_sheets': [],
        'formula_count': 0,
        'stale_cache_mismatches': [],
        'unevaluated_formulas': [],
        'missing_cache_formulas': [],
        'comments': [],
        'flags': [],
        'error': None,
    }
    try:
        with zipfile.ZipFile(path, 'r') as zf:
            shared = _load_shared_strings(zf)
            sheet_defs = _workbook_sheets(zf)
            parsed_sheets: dict[str, dict[str, dict]] = {}
            formula_order: list[tuple[str, str]] = []

            for name, target, state in sheet_defs:
                info['sheets'].append({'name': name, 'state': state})
                if state != 'visible':
                    info['hidden_sheets'].append({'name': name, 'state': state})
                raw = _safe_read_zip_member(zf, target)
                cells: dict[str, dict] = {}
                if raw is not None:
                    try:
                        sroot = ET.fromstring(raw)
                        for c_el in sroot.iter(f'{{{S_NS}}}c'):
                            ref = c_el.attrib.get('r')
                            if not ref or not _CELL_REF_RE.fullmatch(ref):
                                continue
                            coord = _norm_coord(ref)
                            ctype = c_el.attrib.get('t', '')
                            f_el = c_el.find(f'{{{S_NS}}}f')
                            v_el = c_el.find(f'{{{S_NS}}}v')
                            is_el = c_el.find(f'{{{S_NS}}}is')
                            raw_v = v_el.text if v_el is not None else None

                            parsed_v: object = None
                            if ctype == 's' and raw_v is not None and raw_v.strip().isdigit():
                                si = int(raw_v.strip())
                                parsed_v = shared[si] if 0 <= si < len(shared) else raw_v
                            elif ctype == 'inlineStr' and is_el is not None:
                                parsed_v = ''.join(t.text or '' for t in is_el.iter(f'{{{S_NS}}}t'))
                            elif ctype == 'b' and raw_v is not None:
                                parsed_v = raw_v.strip() in ('1', 'true', 'TRUE')
                            elif ctype == 'str':
                                parsed_v = raw_v or ''
                            elif ctype == 'e':
                                parsed_v = raw_v or '#ERR'
                            elif raw_v is not None:
                                d = _parse_decimal(raw_v)
                                parsed_v = d if d is not None else raw_v

                            formula_text: str | None = None
                            if f_el is not None:
                                formula_text = (f_el.text or '').strip()
                                ftype = f_el.attrib.get('t', '')
                                if not formula_text and ftype == 'shared':
                                    formula_text = '__SHARED_CHILD__'
                                formula_order.append((name, coord))

                            cells[coord] = {
                                'formula': formula_text,
                                'value': parsed_v,
                                'raw_v': raw_v,
                                'type': ctype,
                            }
                    except ET.ParseError as exc:
                        info['error'] = f'{target}: XML parse error: {exc}'
                parsed_sheets[name] = cells

            for member in sorted(zf.namelist()):
                if re.fullmatch(r'xl/comments\d*\.xml', member):
                    raw = _safe_read_zip_member(zf, member)
                    if raw is None:
                        continue
                    try:
                        croot = ET.fromstring(raw)
                        for cm in croot.iter(f'{{{S_NS}}}comment'):
                            ref = cm.attrib.get('ref', '')
                            txt = _norm_snippet(''.join(t.text or '' for t in cm.iter(f'{{{S_NS}}}t')))
                            if txt:
                                info['comments'].append({'part': member, 'ref': ref, 'text': txt})
                    except ET.ParseError:
                        pass

            evaluator = _WorkbookEvaluator(parsed_sheets)
            info['formula_count'] = len(formula_order)
            for sname, coord in formula_order:
                cell = parsed_sheets[sname][coord]
                formula = cell['formula']
                col, row = _split_coord(coord)
                label = ''
                for prev_c in range(col - 1, 0, -1):
                    cand = parsed_sheets[sname].get(f'{_num_to_col(prev_c)}{row}')
                    if cand and isinstance(cand.get('value'), str) and cand['value'].strip():
                        label = _norm_snippet(cand['value'], 60)
                        break
                if formula == '__SHARED_CHILD__':
                    info['unevaluated_formulas'].append({
                        'sheet': sname, 'cell': coord, 'label': label,
                        'formula': '(shared formula child)', 'cached': _fmt_decimal(cell['value']),
                        'reason': 'shared formula reference requires parent expansion',
                    })
                    continue
                ok, computed, err = evaluator.eval_cell(sname, coord)
                cached = cell['value']
                if not ok:
                    info['unevaluated_formulas'].append({
                        'sheet': sname, 'cell': coord, 'label': label,
                        'formula': formula, 'cached': _fmt_decimal(cached), 'reason': err or 'unevaluated',
                    })
                elif cached is None and cell['raw_v'] is None:
                    info['missing_cache_formulas'].append({
                        'sheet': sname, 'cell': coord, 'label': label,
                        'formula': formula, 'computed': _fmt_decimal(computed),
                    })
                elif not _values_match(computed, cached):
                    diff_str = ''
                    if isinstance(computed, Decimal) and isinstance(cached, Decimal):
                        diff_str = _fmt_decimal(computed - cached)
                    info['stale_cache_mismatches'].append({
                        'sheet': sname, 'cell': coord, 'label': label,
                        'formula': formula,
                        'cached': _fmt_decimal(cached),
                        'computed': _fmt_decimal(computed),
                        'diff': diff_str,
                    })
    except (zipfile.BadZipFile, OSError) as exc:
        info['error'] = f'Failed to read XLSX zip: {exc}'
        info['flags'].append('XLSX_READ_ERROR')
        return info

    if info['stale_cache_mismatches']:
        info['flags'].append('XLSX_STALE_CACHE_MISMATCH')
    if info['hidden_sheets']:
        info['flags'].append('XLSX_HIDDEN_SHEETS')
    if info['comments']:
        info['flags'].append('XLSX_COMMENTS')
    if info['missing_cache_formulas']:
        info['flags'].append('XLSX_MISSING_CACHE')
    if info['unevaluated_formulas']:
        info['flags'].append('XLSX_UNEVALUATED_FORMULAS')
    return info


# ---------- Dossier scanning & formatting ----------

def scan_sources(sources_dir: Path, *, low_text_threshold: int = LOW_TEXT_CHARS) -> dict:
    root = Path(sources_dir).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f'Sources directory not found: {sources_dir}')

    pdfs: list[dict] = []
    docx_files: list[dict] = []
    xlsx_files: list[dict] = []
    text_files: list[dict] = []
    other_files: list[dict] = []
    action_items: list[str] = []

    for path in sorted(root.rglob('*')):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        ext = path.suffix.lower()
        size = path.stat().st_size
        base = {'path': rel, 'bytes': size, 'sha256_12': _sha256_prefix(path)}

        if ext == '.pdf':
            detail = inspect_pdf(path, low_text_threshold=low_text_threshold)
            entry = {**base, **detail}
            pdfs.append(entry)
            if detail['zero_text_pages']:
                rng = _compact_ranges(detail['zero_text_pages'])
                action_items.append(
                    f'PDF `{rel}`: {len(detail["zero_text_pages"])}/{detail["pages"]} page(s) have 0 extractable chars '
                    f'(pages {rng}) — render visually (e.g. `pdftoppm -png -r 150`).'
                )
            elif detail['low_text_pages']:
                rng = _compact_ranges(detail['low_text_pages'])
                action_items.append(
                    f'PDF `{rel}`: {len(detail["low_text_pages"])}/{detail["pages"]} page(s) have <{low_text_threshold} '
                    f'extractable chars (pages {rng}) — verify visually.'
                )
            if detail['embedded_image_pages']:
                ipages = [e['page'] for e in detail['embedded_image_pages']]
                rng = _compact_ranges(ipages)
                dims = ', '.join(f'p.{e["page"]}({"/".join(e["sizes"][:2])})' for e in detail['embedded_image_pages'][:6])
                if len(detail['embedded_image_pages']) > 6:
                    dims += ', …'
                action_items.append(
                    f'PDF `{rel}`: {len(ipages)} text-bearing page(s) contain embedded raster image(s) '
                    f'(pages {rng}: {dims}) — render visually with `pdftoppm` (`pdftotext` skips image text!).'
                )
            if detail['annotations_hint']:
                action_items.append(f'PDF `{rel}`: contains annotations ({", ".join(detail["annotations_hint"])}).')
        elif ext == '.docx':
            detail = inspect_docx(path)
            entry = {**base, **detail}
            docx_files.append(entry)
            if detail['insertions'] or detail['deletions']:
                action_items.append(
                    f'DOCX `{rel}`: {len(detail["insertions"])} pending insertion(s) (`w:ins`), '
                    f'{len(detail["deletions"])} pending deletion(s) (`w:del`).'
                )
            if detail['strikethroughs']:
                action_items.append(f'DOCX `{rel}`: {len(detail["strikethroughs"])} strikethrough run(s).')
            if detail['footnotes']:
                action_items.append(f'DOCX `{rel}`: {len(detail["footnotes"])} footnote(s) in `word/footnotes.xml`.')
            if detail['endnotes']:
                action_items.append(f'DOCX `{rel}`: {len(detail["endnotes"])} endnote(s) in `word/endnotes.xml`.')
            if detail['comments']:
                action_items.append(f'DOCX `{rel}`: {len(detail["comments"])} comment(s) in `word/comments.xml`.')
        elif ext == '.xlsx':
            detail = inspect_xlsx(path)
            entry = {**base, **detail}
            xlsx_files.append(entry)
            if detail['stale_cache_mismatches']:
                action_items.append(
                    f'XLSX `{rel}`: {len(detail["stale_cache_mismatches"])} STALE CACHED VALUE mismatch(es) '
                    f'where live `<f>` formula != cached `<v>` — use recomputed values, NOT cached `<v>`!'
                )
            if detail['hidden_sheets']:
                action_items.append(
                    f'XLSX `{rel}`: {len(detail["hidden_sheets"])} hidden sheet(s) '
                    f'({", ".join(h["name"] for h in detail["hidden_sheets"])}).'
                )
            if detail['comments']:
                action_items.append(f'XLSX `{rel}`: {len(detail["comments"])} cell comment(s).')
            if detail['unevaluated_formulas']:
                action_items.append(
                    f'XLSX `{rel}`: {len(detail["unevaluated_formulas"])} formula cell(s) not evaluated by stdlib evaluator — inspect manually.'
                )
        elif ext in ('.md', '.txt', '.csv', '.tsv', '.json', '.jsonl', '.xml', '.html', '.yaml', '.yml'):
            try:
                txt = path.read_text(encoding='utf-8', errors='replace')
                lines = txt.count('\n') + (1 if txt and not txt.endswith('\n') else 0)
                words = len(txt.split())
            except OSError:
                lines, words = 0, 0
            text_files.append({**base, 'lines': lines, 'words': words})
        else:
            other_files.append({**base, 'ext': ext})

    return {
        'schema_version': 1,
        'sources_dir': str(root),
        'summary': {
            'total_files': len(pdfs) + len(docx_files) + len(xlsx_files) + len(text_files) + len(other_files),
            'pdfs': len(pdfs),
            'pdfs_with_zero_text_pages': sum(1 for p in pdfs if p['zero_text_pages']),
            'total_zero_text_pdf_pages': sum(len(p['zero_text_pages']) for p in pdfs),
            'docx': len(docx_files),
            'docx_with_signals': sum(1 for d in docx_files if d['flags']),
            'xlsx': len(xlsx_files),
            'xlsx_stale_cache_cells': sum(len(x['stale_cache_mismatches']) for x in xlsx_files),
            'text_files': len(text_files),
            'text_total_words': sum(t['words'] for t in text_files),
            'other_files': len(other_files),
            'action_item_count': len(action_items),
        },
        'action_items': action_items,
        'pdfs': pdfs,
        'docx': docx_files,
        'xlsx': xlsx_files,
        'text_files': text_files,
        'other_files': other_files,
    }


def render_markdown(report: dict) -> str:
    s = report['summary']
    lines = [
        '# Dossier Preflight Report',
        '',
        f'- **Total files:** {s["total_files"]} '
        f'(PDF: {s["pdfs"]}, DOCX: {s["docx"]}, XLSX: {s["xlsx"]}, text/data: {s["text_files"]}, other: {s["other_files"]})',
        f'- **Binary attention items:** {s["action_item_count"]}',
    ]
    if s['text_files']:
        lines.append(f'- **Text/data total words:** {s["text_total_words"]:,}')
    lines.append('')

    if report['action_items']:
        lines.append('## Required Binary Attention Items')
        lines.append('')
        # Keep summary concise when > 30 opaque raster PDFs exist
        zero_pdfs = [p for p in report['pdfs'] if p['zero_text_pages'] and len(p['zero_text_pages']) == p['pages']]
        if len(zero_pdfs) > 20:
            total_zpages = sum(len(p['zero_text_pages']) for p in zero_pdfs)
            lines.append(
                f'- **Pure-raster PDF batch:** {len(zero_pdfs)} PDFs ({total_zpages} total pages) have 0 extractable '
                f'`pdftotext` chars on every page (`{zero_pdfs[0]["path"]}` … `{zero_pdfs[-1]["path"]}`) — render with `pdftoppm`.'
            )
            zero_names = {p['path'] for p in zero_pdfs}
            for item in report['action_items']:
                if not any(f'PDF `{name}`:' in item for name in zero_names):
                    lines.append(f'- {item}')
        else:
            for item in report['action_items']:
                lines.append(f'- {item}')
        lines.append('')

    if report['xlsx']:
        lines.append('## XLSX Spreadsheets')
        lines.append('')
        for x in report['xlsx']:
            lines.append(
                f'### `{x["path"]}` ({len(x["sheets"])} sheet(s), {x["formula_count"]} formula(s), '
                f'flags: {", ".join(x["flags"]) or "none"})'
            )
            if x['error']:
                lines.append(f'- Error: {x["error"]}')
            if x['hidden_sheets']:
                lines.append('- Hidden sheets: ' + ', '.join(f'`{h["name"]}` ({h["state"]})' for h in x['hidden_sheets']))
            if x['stale_cache_mismatches']:
                lines.append('')
                lines.append('| Sheet | Cell | Row label | Formula (`<f>`) | Cached (`<v>`) | Recomputed | Diff |')
                lines.append('| --- | --- | --- | --- | ---: | ---: | ---: |')
                for m in x['stale_cache_mismatches']:
                    lbl = m['label'].replace('|', '\\|')
                    fml = m['formula'].replace('|', '\\|')
                    lines.append(
                        f'| {m["sheet"]} | `{m["cell"]}` | {lbl} | `={fml}` | {m["cached"]} | **{m["computed"]}** | {m["diff"]} |'
                    )
            if x['missing_cache_formulas']:
                lines.append('')
                lines.append(f'- Formulas without cached `<v>` ({len(x["missing_cache_formulas"])}): ' +
                             ', '.join(f'`{m["sheet"]}!{m["cell"]}={m["computed"]}`' for m in x['missing_cache_formulas'][:15]))
            if x['unevaluated_formulas']:
                lines.append('')
                lines.append(f'- Unevaluated formulas ({len(x["unevaluated_formulas"])}):')
                for u in x['unevaluated_formulas'][:15]:
                    lines.append(f'  - `{u["sheet"]}!{u["cell"]}` (`={u["formula"]}`, cached=`{u["cached"]}`): {u["reason"]}')
            if x['comments']:
                lines.append('')
                for cm in x['comments'][:20]:
                    lines.append(f'- Comment `{cm["ref"]}` ({cm["part"]}): {cm["text"]}')
            lines.append('')

    if report['docx']:
        lines.append('## DOCX Documents')
        lines.append('')
        for d in report['docx']:
            lines.append(f'### `{d["path"]}` (flags: {", ".join(d["flags"]) or "none"})')
            if d['error']:
                lines.append(f'- Error: {d["error"]}')
            for kind, key in (('Pending deletion (`w:del`)', 'deletions'), ('Pending insertion (`w:ins`)', 'insertions')):
                for item in d[key][:30]:
                    meta = f' author={item["author"]!r}' if item['author'] else ''
                    meta += f' date={item["date"]}' if item['date'] else ''
                    lines.append(f'- {kind} [{item["part"]} P{item["paragraph"]}{meta}]: "{item["text"]}"')
            for item in d['strikethroughs'][:20]:
                lines.append(f'- Strikethrough [{item["part"]} P{item["paragraph"]}]: "{item["text"]}"')
            for item in d['footnotes'][:30]:
                lines.append(f'- Footnote `id={item["id"]}` (`word/footnotes.xml`): "{item["text"]}"')
            for item in d['endnotes'][:20]:
                lines.append(f'- Endnote `id={item["id"]}` (`word/endnotes.xml`): "{item["text"]}"')
            for item in d['comments'][:20]:
                lines.append(f'- Comment `id={item["id"]}` ({item.get("author", "")}): "{item["text"]}"')
            lines.append('')

    if report['pdfs']:
        lines.append('## PDF Documents')
        lines.append('')
        if len(report['pdfs']) <= 45:
            lines.append('| File | Pages | Non-WS chars | 0-text pages | Low-text pages | Embedded-image pages | Flags |')
            lines.append('| --- | ---: | ---: | --- | --- | --- | --- |')
            for p in report['pdfs']:
                zr = _compact_ranges(p['zero_text_pages']) or '—'
                lr = _compact_ranges(p['low_text_pages']) or '—'
                ir = _compact_ranges([e['page'] for e in p.get('embedded_image_pages', [])]) or '—'
                fl = ', '.join(p['flags']) or 'text-ok'
                ch = 'err' if p['total_non_ws_chars'] is None else f'{p["total_non_ws_chars"]:,}'
                lines.append(f'| `{p["path"]}` | {p["pages"] or "?"} | {ch} | {zr} | {lr} | {ir} | {fl} |')
        else:
            all_zero = [p for p in report['pdfs'] if p['zero_text_pages'] and len(p['zero_text_pages']) == p['pages']]
            partial = [p for p in report['pdfs'] if p['zero_text_pages'] and len(p['zero_text_pages']) != p['pages']]
            text_ok = [p for p in report['pdfs'] if not p['zero_text_pages']]
            lines.append(f'- Total PDFs: {len(report["pdfs"])} (all-raster 0-text: {len(all_zero)}, mixed raster/text: {len(partial)}, text-extractable: {len(text_ok)})')
            if partial:
                for p in partial[:30]:
                    lines.append(f'  - Mixed `{p["path"]}`: 0-text pages {_compact_ranges(p["zero_text_pages"])} of {p["pages"]}')
            if all_zero:
                lines.append(f'  - All-raster PDFs: `{all_zero[0]["path"]}` … `{all_zero[-1]["path"]}` ({sum(p["pages"] or 0 for p in all_zero)} pages total)')
        lines.append('')

    if report['text_files']:
        lines.append('## Text / Data Files')
        lines.append('')
        if len(report['text_files']) <= TEXT_SUMMARY_LIST_LIMIT:
            for t in report['text_files']:
                lines.append(f'- `{t["path"]}` ({t["lines"]} lines, {t["words"]:,} words)')
        else:
            lines.append(
                f'- {len(report["text_files"])} files totaling {s["text_total_words"]:,} words '
                f'(`{report["text_files"][0]["path"]}` … `{report["text_files"][-1]["path"]}`).'
            )
        lines.append('')

    if report['other_files']:
        lines.append('## Other Files')
        lines.append('')
        for o in report['other_files'][:30]:
            lines.append(f'- `{o["path"]}` ({o["bytes"]:,} bytes)')
        lines.append('')

    return '\n'.join(lines).rstrip() + '\n'


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description='Deterministic binary and dossier preflight scanner.')
    ap.add_argument('sources', type=Path, help='Path to the dossier sources/ directory.')
    ap.add_argument('--out', type=Path, default=None, help='Optional output Markdown path (e.g. work/preflight-report.md).')
    ap.add_argument('--json-out', type=Path, default=None, help='Optional output JSON path.')
    ap.add_argument('--machine', action='store_true', help='Print JSON report to stdout instead of Markdown.')
    ap.add_argument('--low-text-chars', type=int, default=LOW_TEXT_CHARS, help='Threshold for low-text PDF pages.')
    args = ap.parse_args(argv)

    report = scan_sources(args.sources, low_text_threshold=args.low_text_chars)
    md = render_markdown(report)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding='utf-8')
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    if args.machine:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    elif args.out is None:
        print(md, end='')
    else:
        s = report['summary']
        print(f'Wrote {args.out} ({s["total_files"]} files, {s["action_item_count"]} binary attention item(s)).')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
