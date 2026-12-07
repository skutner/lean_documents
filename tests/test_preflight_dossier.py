"""Offline unit tests for `preflight_dossier.py` (stdlib-only PDF/DOCX/XLSX binary signals)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'skills' / 'evidence-to-proof-review' / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import preflight_dossier as pf  # noqa: E402


def _make_docx(path: Path, body_xml: str, footnotes_xml: str | None = None, comments_xml: str | None = None) -> None:
    doc = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{body_xml}</w:body></w:document>'
    )
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('word/document.xml', doc)
        if footnotes_xml is not None:
            zf.writestr('word/footnotes.xml', footnotes_xml)
        if comments_xml is not None:
            zf.writestr('word/comments.xml', comments_xml)


def _make_xlsx(path: Path, sheets: dict[str, tuple[str, str]], shared_strings: list[str] | None = None,
               comments: dict[str, str] | None = None) -> None:
    wb_sheets = []
    rels = []
    for idx, (name, (state, _)) in enumerate(sheets.items(), 1):
        st_attr = f' state="{state}"' if state != 'visible' else ''
        wb_sheets.append(f'<sheet name="{name}" sheetId="{idx}"{st_attr} r:id="rId{idx}"/>')
        rels.append(
            f'<Relationship Id="rId{idx}" '
            f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{idx}.xml"/>'
        )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets>{"".join(wb_sheets)}</sheets></workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'{"".join(rels)}</Relationships>'
    )
    with zipfile.ZipFile(path, 'w') as zf:
        zf.writestr('xl/workbook.xml', wb_xml)
        zf.writestr('xl/_rels/workbook.xml.rels', rels_xml)
        if shared_strings is not None:
            items = ''.join(f'<si><t>{s}</t></si>' for s in shared_strings)
            zf.writestr(
                'xl/sharedStrings.xml',
                f'<?xml version="1.0"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">{items}</sst>',
            )
        for idx, (_, (_, sdata)) in enumerate(sheets.items(), 1):
            zf.writestr(
                f'xl/worksheets/sheet{idx}.xml',
                '<?xml version="1.0"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f'<sheetData>{sdata}</sheetData></worksheet>',
            )
        for part, xml in (comments or {}).items():
            zf.writestr(part, xml)


def _make_minimal_two_page_pdf(path: Path) -> None:
    """Minimal valid 2-page PDF: page 1 has extractable text; page 2 is blank/0-text."""
    objs = [
        b'1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n',
        b'2 0 obj\n<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>\nendobj\n',
        b'3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>\nendobj\n',
        b'4 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 7 0 R >>\nendobj\n',
        b'5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n',
        b'6 0 obj\n<< /Length 79 >>\nstream\nBT /F1 12 Tf 72 720 Td (Page one holds more than forty extractable characters of prose.) Tj ET\nendstream\nendobj\n',
        b'7 0 obj\n<< /Length 0 >>\nstream\n\nendstream\nendobj\n',
    ]
    out = bytearray(b'%PDF-1.4\n')
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n'.encode())
    for off in offsets[1:]:
        out.extend(f'{off:010d} 00000 n \n'.encode())
    out.extend(f'trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n'.encode())
    path.write_bytes(bytes(out))


class PreflightDossierTests(unittest.TestCase):
    def test_docx_detects_tracked_changes_strikethrough_footnotes_and_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'agreement.docx'
            body = (
                '<w:p>'
                '<w:r><w:t>Cap is </w:t></w:r>'
                '<w:del w:id="1" w:author="Counsel" w:date="2026-01-01"><w:r><w:delText>100</w:delText></w:r></w:del>'
                '<w:ins w:id="2" w:author="Counsel" w:date="2026-01-02"><w:r><w:t>250</w:t></w:r></w:ins>'
                '<w:r><w:rPr><w:strike/></w:rPr><w:t>obsolete clause</w:t></w:r>'
                '<w:r><w:rPr><w:strike w:val="false"/></w:rPr><w:t>active clause</w:t></w:r>'
                '</w:p>'
            )
            fn = (
                '<?xml version="1.0"?>'
                '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:footnote w:type="separator" w:id="-1"><w:p/></w:footnote>'
                '<w:footnote w:id="1"><w:p><w:r><w:t>Subject to regulatory sign-off.</w:t></w:r></w:p></w:footnote>'
                '</w:footnotes>'
            )
            cm = (
                '<?xml version="1.0"?>'
                '<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:comment w:id="1" w:author="Reviewer"><w:p><w:r><w:t>Not yet accepted.</w:t></w:r></w:p></w:comment>'
                '</w:comments>'
            )
            _make_docx(p, body, footnotes_xml=fn, comments_xml=cm)
            res = pf.inspect_docx(p)
            self.assertEqual([x['text'] for x in res['deletions']], ['100'])
            self.assertEqual([x['text'] for x in res['insertions']], ['250'])
            self.assertEqual([x['text'] for x in res['strikethroughs']], ['obsolete clause'])
            self.assertEqual([x['text'] for x in res['footnotes']], ['Subject to regulatory sign-off.'])
            self.assertEqual([x['text'] for x in res['comments']], ['Not yet accepted.'])
            self.assertIn('DOCX_TRACKED_CHANGES', res['flags'])
            self.assertIn('DOCX_FOOTNOTES', res['flags'])
            self.assertIn('DOCX_COMMENTS', res['flags'])

    def test_xlsx_detects_stale_cache_propagates_dependencies_and_supports_functions(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'model.xlsx'
            shared = ['Revenue', 'Cost A', 'Cost B', 'Net', 'Margin', 'Status', 'Total Range', 'Rounded']
            s1 = (
                '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"><v>1000</v></c></row>'
                '<row r="2"><c r="A2" t="s"><v>1</v></c><c r="B2"><v>250</v></c></row>'
                '<row r="3"><c r="A3" t="s"><v>2</v></c><c r="B3"><v>150</v></c></row>'
                '<row r="4"><c r="A4" t="s"><v>3</v></c><c r="B4"><f>B1-B2-B3</f><v>750</v></c></row>'
                '<row r="5"><c r="A5" t="s"><v>4</v></c><c r="B5"><f>B4/B1</f><v>0.75</v></c></row>'
                '<row r="6"><c r="A6" t="s"><v>5</v></c><c r="B6"><f>IF(B5&gt;=0.7,"PASS","FAIL")</f><v>PASS</v></c></row>'
                '<row r="7"><c r="A7" t="s"><v>6</v></c><c r="B7"><f>SUM(B2:B3)+MAX(10,MIN(20,5))</f><v>410</v></c></row>'
                '<row r="8"><c r="A8" t="s"><v>7</v></c><c r="B8"><f>ROUND(B4/7,2)</f><v>85.71</v></c></row>'
                '<row r="9"><c r="B9"><f>VLOOKUP(1,A1:B2,2,FALSE)</f><v>1000</v></c></row>'
            )
            s2 = '<row r="1"><c r="A1"><f>Summary!B4*2</f><v>1500</v></c></row>'
            _make_xlsx(p, {'Summary': ('visible', s1), 'HiddenCheck': ('hidden', s2)}, shared_strings=shared)
            res = pf.inspect_xlsx(p)
            self.assertEqual(res['formula_count'], 7)
            self.assertEqual(len(res['hidden_sheets']), 1)
            by_cell = {(m['sheet'], m['cell']): m for m in res['stale_cache_mismatches']}
            self.assertIn(('Summary', 'B4'), by_cell)
            self.assertEqual(by_cell[('Summary', 'B4')]['cached'], '750')
            self.assertEqual(by_cell[('Summary', 'B4')]['computed'], '600')
            self.assertEqual(by_cell[('Summary', 'B4')]['diff'], '-150')
            self.assertEqual(by_cell[('Summary', 'B4')]['label'], 'Net')
            # Propagated live value into B5, B6, and cross-sheet HiddenCheck!A1
            self.assertEqual(by_cell[('Summary', 'B5')]['computed'], '0.6')
            self.assertEqual(by_cell[('Summary', 'B6')]['computed'], 'FAIL')
            self.assertEqual(by_cell[('HiddenCheck', 'A1')]['computed'], '1200')
            # Fresh accurate formulas are NOT flagged as mismatches
            self.assertNotIn(('Summary', 'B7'), by_cell)
            self.assertNotIn(('Summary', 'B8'), by_cell)
            # Unsupported function reported cleanly without crashing
            self.assertEqual(len(res['unevaluated_formulas']), 1)
            self.assertEqual(res['unevaluated_formulas'][0]['cell'], 'B9')

    @unittest.skipUnless(shutil.which('pdftotext'), 'requires pdftotext')
    def test_pdf_flags_zero_text_interior_page_and_cli_machine_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'sources'
            src.mkdir()
            _make_minimal_two_page_pdf(src / 'packet.pdf')
            (src / 'memo.md').write_text('# Memo\nOne two three four.\n', encoding='utf-8')
            out_md = root / 'preflight.md'
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS / 'preflight_dossier.py'), str(src), '--out', str(out_md), '--machine'],
                capture_output=True, text=True, check=True,
            )
            data = json.loads(proc.stdout)
            self.assertEqual(data['summary']['pdfs'], 1)
            self.assertEqual(data['summary']['pdfs_with_zero_text_pages'], 1)
            self.assertEqual(data['pdfs'][0]['pages'], 2)
            self.assertEqual(data['pdfs'][0]['zero_text_pages'], [2])
            self.assertIn('VISUAL_RENDER_REQUIRED_ZERO_TEXT', data['pdfs'][0]['flags'])
            md = out_md.read_text(encoding='utf-8')
            self.assertIn('packet.pdf', md)
            self.assertIn('0 extractable chars', md)


if __name__ == '__main__':
    unittest.main()
