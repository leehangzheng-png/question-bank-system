"""Malformed historical questions need an actionable task failure, not retry advice."""
from copy import deepcopy
from io import BytesIO

import pytest

from app.services.exporters.package_exporter import PackageExporter
from app.services.exporters.render_error import ExportRenderError


@pytest.mark.parametrize('change', [{'options': None}, {'content': ''}, {'answer_status': 'invalid'}])
def test_package_validation_failure_is_classified_without_changing_rows(tmp_path, change):
    row = dict(id=1, type=1, subject_id=1, difficulty=3, content='选择题',
               options=['甲', '乙'], answer='A', answer_status='confirmed', answer_review_original=None,
               explanation=None, tags=[], images=[], subject_path=[dict(id=1,name='科目',parent_id=None,sort=0)])
    row.update(change)
    original = deepcopy(row)
    output = BytesIO()
    with pytest.raises(ExportRenderError) as error:
        PackageExporter(tmp_path).export_to_file([row], output)
    assert error.value.code == 'package_validation'
    assert '修正' in error.value.detail
    assert '重新创建' not in error.value.detail
    assert output.getvalue() == b''
    assert row == original
