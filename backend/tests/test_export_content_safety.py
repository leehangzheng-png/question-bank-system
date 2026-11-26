"""EXP-03: caller text remains literal in exported documents and spreadsheets."""

import csv
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import fitz
import pytest
from openpyxl import load_workbook

from app.services.exporters.pdf_exporter import PdfExporter
from app.services.exporters.excel_exporter import ExcelExporter
from app.services.exporters.csv_exporter import CsvExporter
from app.services.exporters.json_exporter import JsonExporter


def export_row(**changes):
    return {
        'id': 1, 'type': 5, 'difficulty': 3, 'subject_name': 'math',
        'content': 'Question', 'options': ['A. Choice'], 'answer': 'Answer',
        'explanation': 'Explanation', 'tags': [], 'images': [], 'image_count': 0,
        **changes,
    }


def pdf_text(contents):
    with fitz.open(stream=contents, filetype='pdf') as document:
        return ''.join(page.get_text() for page in document)


def test_pdf_renders_unclosed_tags_and_xml_characters_as_literal_text(tmp_path):
    data = PdfExporter(tmp_path).export(
        [export_row(content='literal <b> & 2 < 3 > 1')], watermark=False,
    )
    text = ''.join(pdf_text(data).split())
    assert 'literal<b>&2<3>1' in text


@pytest.mark.parametrize('field', ['subject_name', 'content', 'options', 'answer', 'explanation'])
@pytest.mark.parametrize('watermark', [False, True])
def test_pdf_renders_xml_literally_in_every_user_text_field(tmp_path, field, watermark):
    value = 'literal <b> & 2 < 3 > 1'
    row = export_row(**{field: [value] if field == 'options' else value})
    data = PdfExporter(tmp_path).export([row], watermark=watermark, username='tester')
    assert 'literal<b>&2<3>1' in ''.join(pdf_text(data).split())


def test_pdf_does_not_load_image_tags_from_user_text(tmp_path):
    from PIL import Image

    image_bytes = io.BytesIO()
    Image.new('RGB', (16, 16), 'red').save(image_bytes, format='PNG')
    requests = []

    class ImageServer(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.end_headers()
            self.wfile.write(image_bytes.getvalue())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), ImageServer)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f'http://127.0.0.1:{server.server_port}/image.png'
        value = f'<img src="{url}" width="16" height="16"/>'
        row = export_row(subject_name=value, content=value, options=[value],
                         answer=value, explanation=value)
        contents = PdfExporter(tmp_path).export([row], watermark=False)
        assert requests == []
        with fitz.open(stream=contents, filetype='pdf') as document:
            assert all(page.get_images() == [] for page in document)
        assert ''.join(value.split()) in ''.join(pdf_text(contents).split())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize('value', [
    '=1+1', '=HYPERLINK("https://example.invalid", "text")',
    '+SUM(1,1)', '-2', '@SUM(1,1)', ' \t=1+1',
])
def test_xlsx_preserves_all_untrusted_columns_as_literal_strings(value):
    row = export_row(subject_name=value, content=value, options=[value],
                     answer=value, explanation=value, tags=[value])
    with io.BytesIO(ExcelExporter().export([row])) as contents:
        workbook = load_workbook(contents, data_only=False)
        try:
            sheet = workbook.active
            for column in ['C', 'E', 'F', 'G', 'H', 'I']:
                cell = sheet[f'{column}2']
                assert cell.data_type == 's', f'{column}: text became a formula'
                assert cell.value == value
            assert sheet['A2'].value == 1
            assert sheet['J2'].value == 0
        finally:
            workbook.close()


@pytest.mark.parametrize(('value', 'safe_value'), [
    ('=1+1', "'=1+1"), ('+SUM(1,1)', "'+SUM(1,1)"),
    ('-2', "'-2"), ('@SUM(1,1)', "'@SUM(1,1)"),
    (' \t=1+1', "' \t=1+1"), ('\tplain', "'\tplain"),
    ('\rplain', "'\rplain"), ('\nplain', "'\nplain"),
    ('  \r=1+1', "'  \r=1+1"), ('\u00a0=1+1', "'\u00a0=1+1"),
    ('＝1+1', "'＝1+1"), ('＋1', "'＋1"), ('－2', "'－2"), ('＠SUM(1,1)', "'＠SUM(1,1)"),
    ('=1+2";,=1+2', "'=1+2\";,=1+2"),
])
def test_csv_protects_formula_prefixes_in_all_text_columns_and_keeps_json_raw(value, safe_value):
    row = export_row(subject_name=value, content=value, options=[value],
                     answer=value, explanation=value, tags=[value])
    contents = CsvExporter().export([row])
    assert contents.startswith(b'\xef\xbb\xbf')
    rows = list(csv.reader(io.StringIO(contents.decode('utf-8-sig'), newline='')))
    assert len(rows) == 2
    assert len(rows[1]) == 10
    for column in [2, 4, 5, 6, 7, 8]:
        assert rows[1][column] == safe_value
    raw = json.loads(JsonExporter().export([row]))[0]
    for field in ['subject_name', 'content', 'answer', 'explanation']:
        assert raw[field] == value
    assert raw['options'] == raw['tags'] == [value]


@pytest.mark.parametrize('value', ['1+1=?', '2 - 3', '普通文本', 'x,=1+1', "'literal", ''])
def test_csv_keeps_non_formula_text_unchanged_and_does_not_create_extra_cells(value):
    contents = CsvExporter().export([export_row(content=value)])
    rows = list(csv.reader(io.StringIO(contents.decode('utf-8-sig'), newline='')))
    assert len(rows[1]) == 10
    assert rows[1][4] == value
