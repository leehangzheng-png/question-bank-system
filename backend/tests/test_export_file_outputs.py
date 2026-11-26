"""Direct file sinks preserve format behavior and bound the largest file extent."""
import csv
import io
import json
import pytest
from app.exceptions import AppError
from tests.test_exporters import _sample_rows


class OnePass:
    def __init__(self, rows):
        self.rows = rows
        self.iterated = False
    def __len__(self):
        raise AssertionError('stream formats must not materialize a list')
    def __iter__(self):
        assert not self.iterated
        self.iterated = True
        yield from self.rows


def exporter(format, root):
    from app.services.exporters.csv_exporter import CsvExporter
    from app.services.exporters.json_exporter import JsonExporter
    from app.services.exporters.excel_exporter import ExcelExporter
    from app.services.exporters.word_exporter import WordExporter
    from app.services.exporters.pdf_exporter import PdfExporter
    from app.services.exporters.ppt_exporter import PptExporter
    return {'csv': CsvExporter, 'json': JsonExporter, 'xlsx': ExcelExporter,
            'docx': lambda: WordExporter(root), 'pdf': lambda: PdfExporter(root),
            'pptx': lambda: PptExporter(root)}[format]()


@pytest.mark.parametrize('format', ['csv', 'json', 'xlsx'])
def test_stream_formats_do_not_require_materialized_list(tmp_path, format):
    output = io.BytesIO()
    rows = _sample_rows()
    exporter(format, tmp_path).export_to_file(OnePass(rows), output)
    contents = output.getvalue()
    if format == 'json':
        parsed = json.loads(contents)
        assert [row['id'] for row in parsed] == [1, 2, 3]
        assert parsed[1]['answer'] is True
        assert parsed[2]['answer'] == ['2', '4']
    elif format == 'csv':
        assert contents.startswith(b'\xef\xbb\xbf')
        parsed = list(csv.reader(io.StringIO(contents.decode('utf-8-sig'))))
        assert [row[0] for row in parsed[1:]] == ['1', '2', '3']
        assert parsed[2][6] == '正确'
    else:
        import openpyxl
        workbook = openpyxl.load_workbook(io.BytesIO(contents))
        sheet = workbook.active
        assert sheet.freeze_panes == 'A2'
        assert [sheet.cell(row, 1).value for row in range(2, 5)] == [1, 2, 3]
        assert sheet['A1'].font.bold
        assert sheet['E2'].alignment.wrap_text
        assert sheet.column_dimensions['E'].width == 50
        workbook.close()


def test_budget_checks_extent_not_sum_of_overwrites():
    from app.services.exporters.budgeted_output import BudgetedOutput
    target = io.BytesIO()
    output = BudgetedOutput(target, 5)
    output.write(b'abcde')
    output.seek(0)
    output.write(b'XYZ')
    assert target.getvalue() == b'XYZde'
    output.seek(0, 2)
    with pytest.raises(AppError) as error:
        output.write(b'x')
    assert error.value.status_code == 413
    assert target.getvalue() == b'XYZde'


@pytest.mark.parametrize('format', ['docx', 'pdf', 'pptx'])
def test_documents_write_to_file_and_open(tmp_path, format):
    output = io.BytesIO()
    options = {'watermark': True, 'username': 'tester'} if format in ('pdf', 'pptx') else {}
    exporter(format, tmp_path).export_to_file(iter(_sample_rows()), output, **options)
    if format == 'docx':
        from docx import Document
        doc = Document(io.BytesIO(output.getvalue()))
        assert '1+1=?' in '\n'.join(paragraph.text for paragraph in doc.paragraphs)
    elif format == 'pptx':
        from pptx import Presentation
        presentation = Presentation(io.BytesIO(output.getvalue()))
        assert len(presentation.slides) >= 3
        text = '\n'.join(shape.text for slide in presentation.slides for shape in slide.shapes if shape.has_text_frame)
        assert '1+1=?' in text
        assert 'tester' in text
    else:
        import fitz
        with fitz.open(stream=output.getvalue(), filetype='pdf') as doc:
            assert doc.page_count >= 3
