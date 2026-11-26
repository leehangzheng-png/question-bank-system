"""语料预检器回归：容器识别与只读边界（P1 Task 1）。"""
from pathlib import Path

import pytest

from app.services import corpus_preflight

BACKEND = Path(__file__).resolve().parents[1]


def test_classify_container_matches_magic(tmp_path):
    good_docx = tmp_path / "a.docx"
    good_docx.write_bytes(b"PK\x03\x04" + b"\0" * 60)
    assert corpus_preflight.classify_container(good_docx) == ("docx", True)


def test_classify_container_flags_renamed_legacy_doc(tmp_path):
    legacy = tmp_path / "c.docx"
    legacy.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 60)
    assert corpus_preflight.classify_container(legacy) == ("doc", False)


def test_file_digest_is_stable(tmp_path):
    p = tmp_path / "d.bin"
    p.write_bytes(b"qbank")
    assert corpus_preflight.file_digest(p) == corpus_preflight.file_digest(p)


def test_preflight_never_touches_database_layer():
    source = (BACKEND / "app" / "services" / "corpus_preflight.py").read_text(encoding="utf-8")
    assert "app.database" not in source
    assert "sqlalchemy" not in source


def _probe(**over):
    """最小 DocxProbe：给后续 Task 的分类/建议用例使用。"""
    values = dict(media_count=1, media_bytes=2048, metafile_count=0, omath_total=0,
                  omath_unsupported=0, mtef_objects=0,
                  text="1、求 $x+1=3$ 的值。\nA.1 B.2 C.3\n答案：B", pages=None,
                  embeddings=0, embeddings_truncated=False)
    values.update(over)
    return corpus_preflight.DocxProbe(**values)


def _limits(max_images=100, max_upload_bytes=30 * 2**20, max_pages=100, max_session_bytes=128 * 2**20,
            max_images_ceiling=None):
    return corpus_preflight.PreflightLimits(max_upload_bytes=max_upload_bytes, max_pages=max_pages,
                                            max_images=max_images, max_session_bytes=max_session_bytes,
                                            max_images_ceiling=max_images_ceiling)


def _fake_docx(path, *, media=("a.png", "b.png", "c.wmf"), document_xml=None, app_xml=None):
    """造最小 DOCX 包：只包含预检要读的部件，避免依赖真实 Word 产物。"""
    import zipfile

    xml = document_xml or (
        '<?xml version="1.0"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"><w:body>'
        '<w:p><w:r><w:t>1、求 $x+1=3$ 的值。</w:t></w:r></w:p>'
        '<m:oMath><m:r><m:t>x</m:t></m:r></m:oMath>'
        '</w:body></w:document>'
    ).encode("utf-8")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", b"<Types/>")
        archive.writestr("word/document.xml", xml)
        for name in media:
            archive.writestr(f"word/media/{name}", b"\x89PNG" + b"\0" * 64)
        if app_xml is not None:
            archive.writestr("docProps/app.xml", app_xml)
    return path


def test_probe_docx_counts_media_and_metafile(tmp_path):
    path = _fake_docx(tmp_path / "s.docx")
    probe = corpus_preflight.probe_docx(path)
    assert probe.media_count == 3 and probe.metafile_count == 1
    assert probe.media_bytes > 0 and probe.embeddings == 0
    assert "1、" in probe.text and probe.omath_total == 1


def test_unsupported_omath_only_counts_product_rejections():
    xml = (b'<w:body xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
           b'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
           b'<m:oMath><m:r><m:t>x</m:t></m:r></m:oMath>'
           b'<m:oMath><m:boxChar/></m:oMath></w:body>')
    assert corpus_preflight.count_omath(xml) == 2
    # 只有产品 omml_math 真正抛错的那一处才计不支持（boxChar 为未处理结构）
    assert corpus_preflight.unsupported_omath(xml) == 1


def test_limits_read_from_settings_not_hardcoded():
    from app.config import settings

    limits = corpus_preflight.PreflightLimits.from_settings(settings)
    assert limits.max_images == settings.SMART_DOC_MAX_IMAGES
    assert limits.max_pages == settings.SMART_DOC_MAX_PAGES
    assert limits.max_upload_bytes == settings.SMART_DOC_MAX_UPLOAD_MB * 2**20
    assert limits.max_session_bytes == settings.SMART_DOC_SESSION_MAX_MB * 2**20


CLASSIFY = corpus_preflight.classify_docx
LEGACY = corpus_preflight.classify_legacy
SECTION = corpus_preflight.answer_section_of


def test_tight_numbering_is_structure_not_auto():
    # 探针实测产品行为：`1.2米…` 紧贴题号 → expected_questions=0（不可切题）
    text = "1.2米的绳长是3米，求另一段。\n2.3米的绳长是4米，求另一段。"
    cat = CLASSIFY(_probe(text=text), _limits())
    assert cat.value == "structure" and cat.expected_questions == 0


def test_image_over_limit_is_budget_category():
    cat = CLASSIFY(_probe(media_count=131), _limits(max_images=100))
    assert cat.value == "budget" and cat.budget_flags == ("SMART_DOC_MAX_IMAGES",)


def test_legacy_doc_is_never_auto_without_conversion():
    cat = LEGACY(Path("a.doc"), _limits())
    assert cat.value == "legacy" and cat.reason == "未经转换核验"


def test_legacy_doc_with_converted_probe_follows_product_rules():
    cat = LEGACY(Path("a.doc"), _limits(), converted_probe=_probe(media_count=131))
    assert cat.value == "budget"


def test_answer_section_detection_three_states():
    """口径与产品 solution_sections 正则一致（探针实测：裸“参考答案”不被识别）。"""
    assert SECTION("1、题目甲。【答案】B") == "inline"
    assert SECTION("1、题目甲。\n2、题目乙。\n【答案与解析】\n1.B 2.C") == "separate"
    assert SECTION("求下列各式的值。\nx+1=3") == "missing"
    assert SECTION("1、甲。\n参考答案\n1.B") == "missing"


def test_block_count_mismatch_reports_both_numbers():
    class _Blocks:
        @staticmethod
        def question_blocks(_text):
            return ["x"] * 38

        @staticmethod
        def expected_questions(_text):
            return 40

        @staticmethod
        def split_for_chunks(text):
            return [text]

    monkey = pytest.MonkeyPatch()
    monkey.setattr(corpus_preflight, "question_blocks", _Blocks, raising=False)
    try:
        cat = CLASSIFY(_probe(text="1、甲。\n2、乙。"), _limits())
        assert cat.expected_questions == 40 and cat.blocks == 38 and cat.value == "structure"
    finally:
        monkey.undo()


def test_unsupported_formula_is_structure_with_reason():
    cat = CLASSIFY(_probe(omath_unsupported=1), _limits())
    assert cat.value == "structure" and "公式" in cat.reason


def test_pdf_is_categorised_not_left_unclassified(tmp_path):
    import fitz

    path = tmp_path / "real.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "1. question text")
    doc.save(path)
    doc.close()
    cat = corpus_preflight.classify_pdf(path, _limits())
    assert cat.value in {"budget", "structure", "auto", "legacy", "unsupported"}
    assert cat.blocks == 1


def test_corrupt_pdf_is_unsupported_not_a_crash(tmp_path):
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.7" + b"\0" * 40)
    cat = corpus_preflight.classify_pdf(pdf, _limits())
    assert cat.value == "unsupported" and "无法打开" in cat.reason


Category = corpus_preflight.Category
advice_for = corpus_preflight.advice_for


def test_advice_names_the_config_item_and_number():
    cat = Category(value="budget", reason="", expected_questions=None, blocks=None,
                   answer_section="missing", budget_flags=("SMART_DOC_MAX_IMAGES",))
    text = "；".join(advice_for(cat, _probe(media_count=332), Path("x.docx")))
    assert "SMART_DOC_MAX_IMAGES" in text and "332" in text


def test_structure_advice_is_actionable_not_generic():
    cat = Category(value="structure", reason="题号期望数与实际切题块数不一致", expected_questions=40,
                   blocks=38, answer_section="inline", budget_flags=(), reason_code="numbering_mismatch")
    text = "；".join(advice_for(cat, _probe(text="1.2米……"), Path("y.docx")))
    assert "40" in text and "38" in text and "题号" in text
    assert "None" not in text and "适当" not in text and "待完善" not in text


def test_legacy_advice_mentions_conversion_and_fallback():
    text = "；".join(advice_for(corpus_preflight.classify_legacy(Path("z.doc"), _limits()),
                              None, Path("z.doc")))
    assert "转换" in text and ".docx" in text


def test_formula_rejection_advice_quotes_product_reason():
    cat = Category(value="structure", reason="OMML 公式暂不支持：1 处", expected_questions=None,
                   blocks=None, answer_section="inline", budget_flags=(), reason_code="formula_unsupported")
    text = "；".join(advice_for(cat, _probe(), Path("w.docx")))
    assert "OMML 公式暂不支持" in text and "受支持的公式结构" in text
    assert "转存为图片" not in text and "转成图片" not in text


def test_answer_missing_advice_points_to_pairing():
    cat = Category(value="auto", reason="", expected_questions=1, blocks=1,
                   answer_section="missing", budget_flags=())
    text = "；".join(advice_for(cat, _probe(), Path("v.docx")))
    assert "解析版" in text or "unknown" in text


def test_no_advice_for_auto_without_answer_hint():
    assert advice_for(Category("auto", "", 10, 10, "inline", ()), _probe(), Path("a.docx")) == []


def _entry(rel="a.docx", sha="1" * 64, size=2048, container="docx",
           category=None, probe=None, advice=(), error=None):
    return corpus_preflight.CorpusEntry(
        rel=rel, sha256=sha, size=size, container=container,
        category=category or Category("auto", "", 5, 5, "inline", ()),
        probe=probe if probe is not None else _probe(), advice=tuple(advice), error=error,
    )


def test_summary_keeps_legacy_out_of_success_rate():
    entries = [_entry(rel="ok.docx"), _entry(rel="old.doc", container="doc",
                                            category=Category("legacy", "未经转换核验", None, None, "missing", ()),
                                            probe=None)]
    summary = corpus_preflight.summarize(entries)
    assert summary["total"] == 2 and summary["verified_total"] == 1
    assert summary["categories"]["legacy"] == 1 and summary["uncategorized"] == 0
    text = corpus_preflight.render_markdown(entries, summary, Path("corpus"))
    assert "未经转换核验" in text


def test_block_mismatch_numbers_are_both_printed():
    entries = [_entry(category=Category("structure", "题号期望数与实际切题块数不一致", 40, 38, "inline", ()))]
    text = corpus_preflight.render_markdown(entries, corpus_preflight.summarize(entries), Path("c"))
    assert "40" in text and "38" in text


def test_write_jsonl_refuses_existing_without_overwrite(tmp_path):
    target = tmp_path / "report.jsonl"
    entries = [_entry()]
    corpus_preflight.write_jsonl(entries, target)
    with pytest.raises(FileExistsError):
        corpus_preflight.write_jsonl(entries, target)
    corpus_preflight.write_jsonl(entries, target, overwrite=True)
    assert '"rel": "a.docx"' in target.read_text(encoding="utf-8")


def test_fix_list_contains_file_and_action():
    entries = [_entry(rel="sub/x.docx",
                      category=Category("budget", "超出现有导入配额", None, None, "missing", ("SMART_DOC_MAX_IMAGES",)),
                      probe=_probe(media_count=332),
                      advice=("图片 332 张超 SMART_DOC_MAX_IMAGES：请管理员调配额",))]
    text = corpus_preflight.render_fix_list(entries, Path("corpus"))
    assert "sub/x.docx" in text and "SMART_DOC_MAX_IMAGES" in text and "332" in text


def test_duplicate_sha_counted_separately():
    entries = [_entry(rel="a.docx", sha="7" * 64), _entry(rel="b.docx", sha="7" * 64)]
    summary = corpus_preflight.summarize(entries)
    assert summary["duplicate_groups"] == 1
    assert summary["questions_by_blocks"] == 5


def test_product_numbering_rejection_becomes_structure_with_product_reason():
    # 探针实测：该文本被 question_blocks 抛 BadRequestError 拒绝
    cat = CLASSIFY(_probe(text="①计算 1+1。\n②计算 2+2。"), _limits())
    assert cat.value == "structure"
    assert "带圈编号" in cat.reason and "【题目N】" in cat.reason


def test_advice_quotes_the_product_rejection_verbatim():
    cat = CLASSIFY(_probe(text="①计算 1+1。\n②计算 2+2。"), _limits())
    text = "；".join(advice_for(cat, _probe(text="①计算 1+1。\n②计算 2+2。"), Path("z.docx")))
    assert "带圈编号" in text and "题号" in text


def test_summarize_counts_rejected_files_as_verified_not_unsupported():
    entries = [_entry(category=CLASSIFY(_probe(text="①甲。\n②乙。"), _limits()))]
    summary = corpus_preflight.summarize(entries)
    assert summary["categories"] == {"structure": 1}
    assert summary["verified_total"] == 1


def test_totals_cover_media_and_unsupported_counts():
    entries = [_entry(probe=_probe(media_count=10, media_bytes=1024, omath_unsupported=2, mtef_objects=0)),
               _entry(rel="b.docx", sha="2" * 64, probe=_probe(media_count=332, media_bytes=2048))]
    summary = corpus_preflight.summarize(entries)
    assert summary["media_total"] == 342 and summary["media_max"] == 332
    assert summary["omath_unsupported_total"] == 2
    assert summary["containers"] == {"docx": 2}


# --- 复审修复批次（C-1 / I-1 / I-2 / I-3 / I-5 / I-7）---

def test_ole_objects_never_drive_structure_category(tmp_path):
    """C-1：MathType(OLE) 计数不得当作“公式不支持”，更不能建议转图片。"""
    cat = CLASSIFY(_probe(mtef_objects=11, embeddings=11), _limits())
    assert cat.value != "structure", cat
    assert cat.reason_code != "formula_unsupported"
    text = "；".join(advice_for(cat, _probe(mtef_objects=11, embeddings=11), Path("q.docx")))
    assert "转存为图片" not in text and "转成图片" not in text
    assert "试点" in text


def test_omml_rejection_still_drives_structure(tmp_path):
    cat = CLASSIFY(_probe(omath_unsupported=2), _limits())
    assert cat.value == "structure" and cat.reason_code == "formula_unsupported"


def test_circled_ambiguity_advice_has_no_none_and_no_whitespace_hint():
    """I-1：产品拒绝原文自带改法，不能再套“加空格/制表符”模板，也不得打印 None。"""
    cat = CLASSIFY(_probe(text="①计算 1+1。\n②计算 2+2。"), _limits())
    assert cat.reason_code == "numbering_ambiguous"
    text = "；".join(advice_for(cat, _probe(text="①计算 1+1。\n②计算 2+2。"), Path("z.docx")))
    assert "None" not in text
    assert "空格" not in text and "制表符" not in text
    assert "带圈编号" in text


def test_absorbed_circled_run_is_auto_not_structure():
    """Task 4 之后：解析区里单调续行的圈号不再是结构问题（预检不含第二套判据）。"""
    text = ('【例1】下列说法：①甲对；②乙对。\n【答案】A\n'
            '【详解】解：①甲对，因为整数包含0；\n②乙对，因为分数分正负。\n')
    cat = CLASSIFY(_probe(text=text), _limits())
    assert cat.value == "auto" and cat.budget_flags == ()


def test_circled_advice_names_the_rejected_shapes_not_the_absorbed_one():
    """建议文案区分"会被并入原题"与"仍整份拒绝"，不得把吸收掉的形状说成会被拒。"""
    text = '【例1】判断。\n【详解】解：①甲；②乙；③丙；\n②后面没有答案的行。\n'
    cat = CLASSIFY(_probe(text=text), _limits())
    assert cat.value == "structure" and cat.reason_code == "numbering_ambiguous"
    advice = "；".join(advice_for(cat, _probe(text=text), Path("z.docx")))
    assert "带圈编号" in advice
    assert "跳号" in advice and "子问标记" in advice
    assert "并入原题" in advice
    assert "【题目N】" in advice


def test_circled_advice_describes_the_shapes_that_actually_reject():
    """建议必须与产品真实行为一致：解析区内 ① 重启会被并入原题（逐字保留），
    不是"会被拒绝"；真正仍拒绝的是跳号与"首圈号自带答案且块内无子问标记"。"""
    text = '【例1】判断。\n【详解】解：①甲；②乙；\n④跳号出现的编号。\n'
    cat = CLASSIFY(_probe(text=text), _limits())
    assert cat.reason_code == "numbering_ambiguous"
    advice = "；".join(advice_for(cat, _probe(text=text), Path("z.docx")))
    assert "跳号" in advice
    assert "并入原题" in advice
    assert "【题目N】" in advice
    assert "剩余拒绝只有两种排版：同一题内圈号重启" not in advice


def test_tight_numbering_advice_keeps_whitespace_hint():
    cat = CLASSIFY(_probe(text="1.2米的绳长是3米，求另一段。"), _limits())
    assert cat.reason_code == "numbering_unrecognized"
    text = "；".join(advice_for(cat, _probe(text="1.2米的绳长是3米，求另一段。"), Path("z.docx")))
    assert "空格" in text or "制表符" in text


def test_budget_advice_states_configuration_ceiling_and_still_counts_questions():
    """I-2（Task 7 后重写）：建议必须带上**当前生效**的上限与其校验上限，
    并且预算件仍要给出题数。旧文案写死 le=100，配额批下来后就成了假话，
    所以这里同时钉两件事：数字来自传入的 limits，且旧字面量必须消失。"""
    # 332 张只在“上限低于 332”时才是预算件；这里用 300/600 这对数字，
    # 保证文案里出现的必须是传入值，而不是任何写死的旧默认。
    cat = CLASSIFY(_probe(media_count=332, text="1、求 x+1=3 的值。\n答案：B\n2、求 x-1=2 的值。\n答案：C"),
                   _limits(max_images=300))
    assert cat.value == "budget"
    assert cat.expected_questions == 2 and cat.blocks == 2
    with_ceiling = "；".join(advice_for(cat, _probe(media_count=332), Path("z.docx"),
                                   _limits(max_images=300, max_images_ceiling=600)))
    assert "332" in with_ceiling and "300" in with_ceiling
    assert "配置上限 le=600" in with_ceiling and "审批" in with_ceiling
    assert "le=100" not in with_ceiling
    # 没传 limits 时也必须点名配置项与图片数，而不是编一个数字出来
    without = "；".join(advice_for(cat, _probe(media_count=332), Path("z.docx")))
    assert "SMART_DOC_MAX_IMAGES" in without and "332" in without and "le=100" not in without


def test_upload_over_limit_merges_flags_and_has_advice():
    """I-2：上传超限必须合并而非替换 flags，并且要有可执行建议。"""
    probe = _probe(media_count=131)
    cat = CLASSIFY(probe, _limits(max_images=100))
    merged = corpus_preflight.merge_upload_budget(cat, size=40 * 2**20, limits=_limits(max_upload_bytes=30 * 2**20))
    assert set(merged.budget_flags) == {"SMART_DOC_MAX_IMAGES", "SMART_DOC_MAX_UPLOAD_MB"}
    text = "；".join(advice_for(merged, probe, Path("big.docx")))
    assert "SMART_DOC_MAX_UPLOAD_MB" in text


def test_pdf_pages_are_not_question_blocks(tmp_path):
    """I-3：PDF 页数不得塞进 blocks（题数）字段。"""
    import fitz

    path = tmp_path / "many.pdf"
    doc = fitz.open()
    for _ in range(3):
        doc.new_page()
    doc.save(path)
    doc.close()
    cat = corpus_preflight.classify_pdf(path, _limits(max_pages=2))
    assert cat.value == "budget"
    assert cat.blocks is None
    assert cat.pages == 3

    text = corpus_preflight.render_markdown(
        [_entry(rel="many.pdf", container="pdf", category=cat, probe=None)],
        corpus_preflight.summarize([_entry(rel="many.pdf", container="pdf", category=cat, probe=None)]),
        Path("corpus"))
    assert "实块 3" not in text


def test_answer_section_uses_product_heading_set():
    """I-5：答案章节判定必须复用产品词表，包括产品不识别裸“参考答案”这一事实。"""
    assert corpus_preflight.answer_section_of("【正确答案】B") == "inline"
    assert corpus_preflight.answer_section_of("正确答案：B") == "inline"
    assert corpus_preflight.answer_section_of("【正确答案】\n1.B 2.C") == "separate"
    assert corpus_preflight.answer_section_of("【点睛】\n易错点提示") == "separate"
    assert corpus_preflight.answer_section_of("参考答案及解析：\n1.B") == "separate"
    assert corpus_preflight.answer_section_of("参考答案\n1.B") == "missing"
    assert corpus_preflight.answer_section_of("只有题干") == "missing"


def test_jsonl_and_markdown_carry_metafile_and_ole_columns():
    """I-7：WMF/EMF 与 OLE 计数是试点第二大拒绝来源，必须出现在两个产物里。"""
    entry = _entry(probe=_probe(media_count=12, metafile_count=5, embeddings=7, mtef_objects=7))
    entries = [entry]
    summary = corpus_preflight.summarize(entries)
    text = corpus_preflight.render_markdown(entries, summary, Path("c"))
    assert "WMF/EMF" in text and "5" in text
    assert "OLE" in text and "7" in text
    assert summary["metafile_total"] == 5 and summary["ole_total"] == 7
    row = corpus_preflight.entry_to_dict(entry)
    assert row["metafile"] == 5 and row["embeddings"] == 7 and row["mtef_objects"] == 7
