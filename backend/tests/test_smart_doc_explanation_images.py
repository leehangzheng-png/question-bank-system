"""解析图片必须经历标记恢复、预览、局部编号和永久保存的完整链路。"""
import io
import json

import pytest
from docx import Document
from fastapi import UploadFile
from sqlalchemy import select

from app.api import imports as imports_api
from app.api.images import image_response
from app.api.questions import get_question
from app.exceptions import BadRequestError
from app.models.image_asset import ImageAsset
from app.models.import_record import ImportRecord
from app.models.question import Question
from app.models.smart_doc_session import SmartDocSession
from app.services import backup_service as backup_module
from app.services.smart_parse_service import SmartParseService
from tests.image_fixtures import make_image
from tests.test_smart_doc_commit_integrity import smart_doc_env, _owner


@pytest.mark.asyncio
@pytest.mark.parametrize("explanation", [None, "", "解析见[附图4]，重复[附图4]"])
async def test_ai_restores_image_markers_in_explanation(monkeypatch, explanation):
    parser = SmartParseService()
    monkeypatch.setattr(SmartParseService, "_api_key", property(lambda _: "test-key"))

    async def llm(text):
        assert "[附图4]" in text
        return json.dumps([{
            "type": 5, "content": "题干[附图1]", "options": None,
            "answer": "已知", "explanation": explanation,
        }], ensure_ascii=False)

    monkeypatch.setattr(parser, "_call_llm", llm)
    source_explanation = (explanation or '').replace('[附图4]', '{{img:4}}')
    result = await parser.parse(f"1. 题干{{{{img:1}}}}\n【答案】已知\n【解析】{source_explanation}")
    question = result["questions"][0]
    assert question["content_full"] == "题干{{img:1}}"
    assert question["explanation"] == (explanation or "").replace("[附图4]", "{{img:4}}")


def test_localization_includes_explanation_and_reuses_cross_field_images():
    localized = imports_api._localize_question_image_references({
        "content_full": "题干{{img:3}}", "options": ["A. {{img:1}}"],
        "explanation": "解析{{img:4}}，再看{{img:3}}与{{img:4}}",
    })
    assert localized[-1] == [3, 1, 4]
    content, options, explanation, answer, indices = localized
    assert content == "题干{{img:0}}"
    assert options == ["A. {{img:1}}"]
    assert explanation == "解析{{img:2}}，再看{{img:0}}与{{img:2}}"


@pytest.mark.asyncio
@pytest.mark.parametrize('picture_kind', ['modern', 'legacy_object', 'wmf_object', 'emf_object'])
@pytest.mark.parametrize('numbering_kind', ['typed', 'style_linked'])
async def test_docx_explanation_images_survive_preview_confirm_retry_and_detail(
    smart_doc_env, monkeypatch, picture_kind, numbering_kind,
):
    maker, upload_root, _prepare_session = smart_doc_env
    images = [make_image(color=color) for color in ("red", "green", "blue", "yellow", "purple")]
    document = Document()
    metafile_kind = picture_kind.split('_')[0] if picture_kind in ('wmf_object', 'emf_object') else None
    picture_index = 0
    if metafile_kind:
        import sys
        from PIL import Image
        if sys.platform != 'win32' or not hasattr(Image.core, 'drawwmf'):
            pytest.skip('Requires Windows native metafile renderer')
    if numbering_kind == 'style_linked':
        from tests.test_document_numbering import _definition, _level
        from tests.test_word_numbering_style_links import _style, _linked
        _definition(document, _level())
        _style(document, 'QuestionNumbering', 42)
        _linked(document)

    def add_question(text):
        if numbering_kind == 'style_linked':
            from tests.test_document_numbering import _number
            _number(document.add_paragraph(text[3:]), num_id=43)
        else:
            document.add_paragraph(text)

    def add_picture(data):
        nonlocal picture_index
        if metafile_kind:
            from PIL import Image
            from docx.oxml import parse_xml
            from docx.opc.constants import RELATIONSHIP_TYPE as RT
            from docx.opc.packuri import PackURI
            from docx.opc.part import Part
            from tests.metafile_fixtures import wmf_line, emf_line
            from tests.test_word_legacy_objects import NS, _object
            source = (wmf_line(width=100 + picture_index * 10) if metafile_kind == 'wmf'
                      else emf_line(frame_width=2540 + picture_index * 254))
            part = Part(PackURI(f'/word/media/preview-{picture_index}.{metafile_kind}'),
                        'image/x-' + metafile_kind, source, document.part.package)
            rid = document.part.relate_to(part, RT.IMAGE)
            document.add_paragraph().add_run()._r.append(parse_xml(f'<root {NS}>{_object(rid)}</root>')[0])
            if metafile_kind == 'emf':
                expected = io.BytesIO()
                with Image.open(io.BytesIO(source), formats=['WMF']) as image:
                    image.load(dpi=144)
                    image.convert('RGB').save(expected, format='PNG')
                images[picture_index] = expected.getvalue()
            picture_index += 1
            return
        shape = document.add_picture(io.BytesIO(data))
        if picture_kind == 'legacy_object':
            from docx.oxml import parse_xml
            from docx.oxml.ns import qn, nsdecls
            drawing = shape._inline.getparent()
            rid = drawing.find('.//' + qn('a:blip')).get(qn('r:embed'))
            preview = parse_xml(f'<w:object {nsdecls("w", "r")}'
                ' xmlns:v="urn:schemas-microsoft-com:vml"'
                ' xmlns:o="urn:schemas-microsoft-com:office:office">'
                f'<v:shape><v:imagedata r:id="{rid}"/></v:shape>'
                '<o:OLEObject ProgID="Equation.3" Type="Embed"/></w:object>')
            drawing.getparent().replace(drawing, preview)
    document.add_paragraph("文档标识图，仅作为资料封面")
    add_picture(images[0])
    add_question("1. 选择正确的描述")
    add_picture(images[1])
    document.add_paragraph("A. 如下图 B. 文字选项\n答案：A")
    add_picture(images[2])
    document.add_paragraph("解析：结合下图与{{img:1}}说明")
    add_picture(images[3])
    add_question("2. 简答题，说明规律\n答案：规律\n解析：见下图和{{img:3}}")
    add_picture(images[4])
    source = io.BytesIO()
    document.save(source)
    source.seek(0)

    monkeypatch.setattr(SmartParseService, "_api_key", property(lambda _: "test-key"))

    async def llm(text):
        for index in range(5):
            assert f"[附图{index}]" in text
        return json.dumps([
            {"type": 1, "content": "选择正确的描述[附图1]",
             "options": ["A. 如下图[附图2]", "B. 文字选项"], "answer": "A",
             "explanation": "结合下图与[附图1]说明[附图3]", "uncertain": False},
            {"type": 5, "content": "简答题，说明规律", "options": None, "answer": "规律",
             "explanation": "见下图和[附图3][附图4]", "uncertain": False},
        ], ensure_ascii=False)

    from app.services.smart_parse_service import smart_parse_service
    monkeypatch.setattr(smart_parse_service, "_call_llm", llm)
    preview = await imports_api.smart_doc_import(
        UploadFile(file=source, filename="解析图样本.docx"), _owner(),
    )
    session_id = preview.data["session_id"]
    urls = preview.data["image_urls"]
    assert preview.data["image_count"] == 5
    if metafile_kind == 'wmf':
        # WMF native conversion without a physical frame crops this fixture's
        # line to the full canvas. That decoder is not a correctness oracle.
        # Verify known source coordinates, then snapshot each preview before
        # confirmation: permanent assets must retain these exact PNG bytes.
        for index in range(5):
            width = 100 + index * 10
            images[index] = (upload_root / 'smart_doc' / session_id / f'img_{index}.png').read_bytes()
            with Image.open(io.BytesIO(images[index])) as image:
                size = ((width * 144 + 99) // 100, 72)
                assert image.size == size
                ink = image.convert('L').point(lambda value: 255 if value < 180 else 0)
                expected = (10 * size[0] / width, 5 * size[1] / 50,
                            (width-10) * size[0] / width, 45 * size[1] / 50)
                assert ink.getbbox() is not None
                # Exclusive bbox edge plus native pen/coordinate quantization.
                assert all(abs(actual - coordinate) <= 2 for actual, coordinate in zip(ink.getbbox(), expected))
    assert preview.data["questions"][0]["image_urls"] == [urls[1], urls[2], urls[3]]
    assert preview.data["questions"][1]["image_urls"] == [urls[3], urls[4]]
    if picture_kind != 'modern':
        assert preview.data['extraction']['legacy_image_indices'] == list(range(5))
        assert all(question['uncertain'] for question in preview.data['questions'])
    if metafile_kind:
        assert preview.data['extraction']['metafile_image_indices'] == list(range(5))

    # Worker 重启后从持久会话确认；反序选择不能改变每题自己的图片编号。
    imports_api._smart_doc_sessions.clear()
    from tests.document_review_fixtures import reviewed_doc_body
    body = await reviewed_doc_body(session_id,indices=[2,1])
    confirmed = await imports_api.smart_doc_confirm(body, _owner())
    retried = await imports_api.smart_doc_confirm(body, _owner())
    assert retried.data.import_id == confirmed.data.import_id
    assert confirmed.data.success == 2
    assert not (upload_root / "smart_doc" / session_id).exists()

    async with maker() as db:
        questions = (await db.execute(select(Question).order_by(Question.id))).scalars().all()
        records = (await db.execute(select(ImportRecord))).scalars().all()
        assets = (await db.execute(select(ImageAsset))).scalars().all()
        assert len(questions) == 2
        assert len(records) == 1
        assert len(assets) == 5
        expected = [
            ("简答题，说明规律", None, "见下图和{{img:0}}{{img:1}}", [images[3], images[4]]),
            ("选择正确的描述{{img:0}}", ["A. 如下图{{img:1}}", "B. 文字选项"],
             "结合下图与{{img:0}}说明{{img:2}}", [images[1], images[2], images[3]]),
        ]
        for question, (content, options, explanation, expected_images) in zip(questions, expected):
            detail = (await get_question(question.id, db)).data
            assert detail.content == content
            assert detail.options == options
            assert detail.explanation == explanation
            assert len(detail.images) == len(expected_images)
            for path, image_bytes in zip(detail.images, expected_images):
                assert (upload_root / path).read_bytes() == image_bytes
                response = await image_response(path, db, _owner())
                assert b"".join([chunk async for chunk in response.body_iterator]) == image_bytes


@pytest.mark.asyncio
async def test_missing_explanation_image_rejected_before_claim_backup_or_writes(smart_doc_env):
    maker, upload_root, prepare_session = smart_doc_env
    await prepare_session("missing-explanation", with_image=False)
    async with maker() as db:
        draft = await db.get(SmartDocSession, "missing-explanation")
        draft.questions = [{**draft.questions[0], "explanation": "只在解析中出现{{img:4}}"}]
        await db.commit()

    with pytest.raises(BadRequestError, match="图片不存在.*img:4"):
        await imports_api.smart_doc_confirm(imports_api.SmartDocConfirmRequest(
            session_id="missing-explanation", selected_indices=[1], subject_id=1,
        ), _owner())

    backup_module.backup_service.create.assert_not_awaited()
    assert not (upload_root / "q").exists()
    async with maker() as db:
        assert (await db.get(SmartDocSession, "missing-explanation")).status == "ready"
        for model in (Question, ImportRecord, ImageAsset):
            assert (await db.execute(select(model))).scalars().all() == []
