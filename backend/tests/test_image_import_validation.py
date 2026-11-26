"""坏图必须先于导入查重拒绝，即使历史资产字节完全相同。"""

import pytest

from app.models.question import Question
from app.services.parsers.base_parser import ParsedQuestion
from tests.test_import_image_dedup import import_env


@pytest.mark.asyncio
async def test_invalid_decoding_is_not_silently_skipped_as_legacy_duplicate(import_env, tmp_path):
    service, maker, uploads, set_questions = import_env
    bad = b"\x89PNG\r\n\x1a\ninvalid"
    row = ParsedQuestion(type=5, subject_id=1, row_index=1,
                         content="历史坏图题 {{img:0}}", answer="答案", images=[bad])
    path = uploads / "q" / "1" / "legacy.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(bad)
    async with maker() as session:
        session.add(Question(type=5, subject_id=1, content=row.content, answer=row.answer,
                             images=["q/1/legacy.png"], content_hash=Question.compute_hash(
                                 row.content, row.type, row.options, row.answer)))
        await session.commit()
    set_questions([row])
    source = tmp_path / "legacy.docx"
    preview = await service.preview(source, "docx")
    result = await service.confirm(source, "docx", ["row_1"])
    assert preview["duplicate_count"] == 0
    assert (result["success"], result["fail"], result["duplicates_skipped"]) == (0, 1, 0)
    assert "第 1 张图片" in result["errors"][0]["reason"]
    assert path.read_bytes() == bad
