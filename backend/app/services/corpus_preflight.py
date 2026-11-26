"""语料预检：容器识别与只读剖析。

只做只读工作：不建数据库引擎、不写业务数据、不调用外部 AI。
判定复用产品既有切题与公式规则，不另造题号正则。
"""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath

from lxml import etree

from app.exceptions import BadRequestError
from app.services import question_blocks
from app.services.omml_math import omml_to_latex
from app.services.solution_sections import _HEADINGS as _SOLUTION_HEADINGS

# 魔数 → 容器类型。zip 家族靠扩展名细分（docx/pptx 同为 zip）。
CONTAINER_SIGNATURES: dict[str, bytes] = {
    "zip": b"PK\x03\x04",
    "ole": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
    "pdf": b"%PDF-",
}

# 扩展名 → 期望容器，用于识别“改名伪装”。
EXTENSION_CONTAINERS: dict[str, str] = {
    ".docx": "docx",
    ".pptx": "pptx",
    ".xlsx": "xlsx",
    ".doc": "doc",
    ".pdf": "pdf",
}


def file_digest(path: Path) -> str:
    """按 1 MiB 分块计算 SHA-256，供去重与断点续跑使用。"""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _detect_signature(head: bytes) -> str | None:
    for name, magic in CONTAINER_SIGNATURES.items():
        if head.startswith(magic):
            return name
    return None


def classify_container(path: Path) -> tuple[str, bool]:
    """按魔数判定容器类型；扩展名与魔数不一致时以魔数为准并返回 False。"""
    try:
        with path.open("rb") as stream:
            head = stream.read(8)
    except OSError:
        return "unknown", False

    signature = _detect_signature(head)
    expected = EXTENSION_CONTAINERS.get(path.suffix.lower())

    if signature == "ole":
        detected = "doc"
    elif signature == "pdf":
        detected = "pdf"
    elif signature == "zip":
        # zip 家族只有 docx/pptx/xlsx 有意义；未知扩展名按 docx 之外的 zip 处理。
        detected = expected if expected in ("docx", "pptx", "xlsx") else "zip"
    else:
        detected = "unknown"

    return detected, (expected is not None and expected == detected)


def _le_metadata_ceiling(settings, name: str) -> int | None:
    """从传入的 settings 对象读配置项的校验上限（le）。

    预检模块刻意不 import 全局 settings（见模块头与 test_preflight_never_touches_database_layer），
    所以这里只能从调用方给的对象上取；取不到就返回 None，文案退化成不提上限，
    也绝不写死数字——写死 le=100 正是 Task 7 之前那版建议文案的错。
    """
    try:
        rules = type(settings).model_fields[name].metadata
    except (AttributeError, KeyError, TypeError):
        return None
    for rule in rules:
        ceiling = getattr(rule, 'le', None)
        if ceiling is not None:
            return int(ceiling)
    return None


@dataclass(frozen=True)
class PreflightLimits:
    """导入侧预算快照，全部来自配置，禁止硬编码。"""

    max_upload_bytes: int
    max_pages: int
    max_images: int
    max_session_bytes: int
    # 配置项的校验上限（le），从传入 settings 的字段元数据读；None 表示该对象没带约束。
    max_images_ceiling: int | None = None

    @classmethod
    def from_settings(cls, settings) -> "PreflightLimits":
        return cls(
            max_upload_bytes=settings.SMART_DOC_MAX_UPLOAD_MB * 2**20,
            max_pages=settings.SMART_DOC_MAX_PAGES,
            max_images=settings.SMART_DOC_MAX_IMAGES,
            max_session_bytes=settings.SMART_DOC_SESSION_MAX_MB * 2**20,
            max_images_ceiling=_le_metadata_ceiling(settings, 'SMART_DOC_MAX_IMAGES'),
        )


@dataclass(frozen=True)
class DocxProbe:
    media_count: int
    media_bytes: int
    metafile_count: int
    omath_total: int
    omath_unsupported: int
    mtef_objects: int
    text: str
    pages: int | None
    embeddings: int
    embeddings_truncated: bool


_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_METAFILE_SUFFIXES = {".wmf", ".emf"}
_MTEF_ANALYSIS_LIMIT = 60


def _root(document):
    """接受已解析元素或原始 XML 字节，避免同一文档重复解析。"""
    return etree.fromstring(document) if isinstance(document, (bytes, bytearray, str)) else document


def extract_text(document) -> str:
    """按段落顺序取 w:t 文本，与产品 Word 解析的段落语义一致。"""
    lines = []
    for paragraph in _root(document).iter(f"{{{_W}}}p"):
        pieces = [node.text or "" for node in paragraph.iter(f"{{{_W}}}t")]
        if pieces:
            lines.append("".join(pieces))
    return "\n".join(lines)


def count_omath(document) -> int:
    return len(_root(document).findall(f".//{{{_M}}}oMath"))


def unsupported_omath(document) -> int:
    """只有产品 omml_math 真正拒绝的结构才计数，不靠标签猜测。"""
    total = 0
    for element in _root(document).findall(f".//{{{_M}}}oMath"):
        try:
            omml_to_latex(element)
        except Exception:  # 产品对不支持结构抛 BadRequestError；其它异常同样不算可导入
            total += 1
    return total


def _ole_has_equation_stream(data: bytes) -> bool:
    """只探测 OLE 容器里是否存在 Equation Native 流，不对 MathType 下可转换结论。

    产品的真实路径是 word_equations.read_equation：解析失败会保留来源预览而不拒绝文件，
    因此预检不得把 OLE 对象计数当成“公式不支持”，也不得据此建议用户把公式转成图片。
    """
    import olefile

    if not data.startswith(olefile.MAGIC):
        return False
    try:
        with BytesIO(data) as buffer, olefile.OleFileIO(buffer, raise_defects=olefile.DEFECT_INCORRECT) as container:
            return container.exists(["Equation Native"])
    except Exception:  # 容器损坏同样只计数，不下结论
        return False


def probe_docx(path: Path) -> DocxProbe:
    """只读剖析 DOCX 包：图片、元文件、公式与文本，不写任何文件。"""
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        media = [name for name in names if name.startswith("word/media/")]
        media_bytes = sum(archive.getinfo(name).file_size for name in media)
        metafile_count = sum(1 for name in media
                            if PurePosixPath(name).suffix.lower() in _METAFILE_SUFFIXES)
        embeddings = [name for name in names if name.startswith("word/embeddings/")]
        document_xml = archive.read("word/document.xml")
        pages = None
        if "docProps/app.xml" in names:
            match = re.search(rb"<Pages>(\d+)</Pages>", archive.read("docProps/app.xml"))
            pages = int(match.group(1)) if match else None
        analyzed = embeddings[:_MTEF_ANALYSIS_LIMIT]
        blobs = [archive.read(name) for name in analyzed]
        document_root = etree.fromstring(document_xml)

    return DocxProbe(
        media_count=len(media),
        media_bytes=media_bytes,
        metafile_count=metafile_count,
        omath_total=count_omath(document_root),
        omath_unsupported=unsupported_omath(document_root),
        mtef_objects=sum(1 for blob in blobs if _ole_has_equation_stream(blob)),
        text=extract_text(document_root),
        pages=pages,
        embeddings=len(embeddings),
        embeddings_truncated=len(embeddings) > len(analyzed),
    )


@dataclass(frozen=True)
class Category:
    value: str
    reason: str
    expected_questions: int | None
    blocks: int | None
    answer_section: str
    budget_flags: tuple[str, ...]
    reason_code: str = ""
    pages: int | None = None


_PUNCT_TAIL = "：:。.，,、 \t"


def _heading_only(line: str) -> bool:
    """整行只是一个标题（后面没有答案正文）＝独立答案区起始行。

    复用产品 solution_sections 的标题正则对象，避免自列词表造成口径漂移。
    """
    match = _SOLUTION_HEADINGS.match(line)
    if not match:
        return False
    return not line[match.end():].strip(_PUNCT_TAIL)


def answer_section_of(text: str) -> str:
    """复用产品 solution_sections 的标题词表与匹配语义，不自列词表。"""
    lines = [line.strip() for line in (text or "").splitlines()]
    if any(line and _heading_only(line) for line in lines):
        return "separate"
    if any(line and _SOLUTION_HEADINGS.search(line) for line in lines):
        return "inline"
    return "missing"


def _budget_flags(probe: DocxProbe, limits: PreflightLimits) -> tuple[str, ...]:
    flags = []
    if probe.media_count > limits.max_images:
        flags.append("SMART_DOC_MAX_IMAGES")
    if probe.media_bytes > limits.max_session_bytes:
        flags.append("SMART_DOC_SESSION_MAX_MB")
    if probe.pages is not None and probe.pages > limits.max_pages:
        flags.append("SMART_DOC_MAX_PAGES")
    return tuple(flags)


def classify_docx(probe: DocxProbe, limits: PreflightLimits) -> Category:
    """按产品规则判类别；题数无论何种类别都尽量给出，避免报告出现空洞。"""
    answer = answer_section_of(probe.text)
    flags = _budget_flags(probe, limits)

    expected = blocks = None
    reason_code = ""
    reason = ""
    try:
        expected = question_blocks.expected_questions(probe.text)
        blocks = len(question_blocks.question_blocks(probe.text))
    except BadRequestError as exc:
        # 产品自身的切题拒绝属于结构类，原文带出原因供整改；不得当作容器不支持
        reason_code, reason = "numbering_ambiguous", str(exc)

    if flags:
        return Category("budget", "超出现有导入配额", expected, blocks, answer, flags, reason_code, probe.pages)
    if reason_code == "numbering_ambiguous":
        return Category("structure", reason, expected, blocks, answer, (), reason_code, probe.pages)
    if expected == 0:
        return Category("structure", "题号无法识别（可能与数字正文紧贴）", expected, blocks, answer, (),
                        "numbering_unrecognized", probe.pages)
    if expected != blocks:
        return Category("structure", "题号期望数与实际切题块数不一致", expected, blocks, answer, (),
                        "numbering_mismatch", probe.pages)
    if probe.omath_unsupported:
        return Category("structure", f"OMML 公式暂不支持：{probe.omath_unsupported} 处", expected, blocks, answer,
                        (), "formula_unsupported", probe.pages)
    return Category("auto", "", expected, blocks, answer, (), "", probe.pages)


def merge_upload_budget(category: Category, *, size: int, limits: PreflightLimits) -> Category:
    """上传体积超限时合并 flags，不丢原因、也不抹掉题数。"""
    if size <= limits.max_upload_bytes:
        return category
    flags = tuple(dict.fromkeys((*category.budget_flags, "SMART_DOC_MAX_UPLOAD_MB")))
    return Category("budget", category.reason or "单文件超出上传配额", category.expected_questions,
                    category.blocks, category.answer_section, flags,
                    category.reason_code or "upload_budget", category.pages)


def advice_for(category: Category, probe: DocxProbe | None, path: Path,
               limits: PreflightLimits | None = None) -> list[str]:
    """按 reason_code 分派可执行动作；文案锚定产品真实拒绝原因，不打印 None。"""
    advice: list[str] = []
    media = probe.media_count if probe else 0

    if category.value == "budget":
        if "SMART_DOC_MAX_IMAGES" in category.budget_flags:
            # 数字只能来自调用方传入的 limits：预检不 import 全局 settings，也不写死。
            ceiling = f"，配置上限 le={limits.max_images_ceiling}" if limits and limits.max_images_ceiling else ''
            current = f"（当前 {limits.max_images} 张{ceiling}）" if limits else ''
            advice.append(f"图片 {media} 张超 SMART_DOC_MAX_IMAGES{current}：请压缩内嵌图片、拆分文件，"
                          "或按设计文档 §5 走配置变更审批（超过 le 的取值会被启动期校验拒绝）")
        if "SMART_DOC_MAX_PAGES" in category.budget_flags:
            advice.append(f"页数 {category.pages} 超 SMART_DOC_MAX_PAGES：请拆分文件或调配额")
        if "SMART_DOC_SESSION_MAX_MB" in category.budget_flags:
            advice.append("会话内图片字节超 SMART_DOC_SESSION_MAX_MB：请压缩图片或调配额")
        if "SMART_DOC_MAX_UPLOAD_MB" in category.budget_flags:
            size_mb = (probe.media_bytes / 2**20) if probe else 0
            advice.append(f"文件体积超 SMART_DOC_MAX_UPLOAD_MB：请压缩内嵌图片或拆分文件（当前图片合计约 {size_mb:.1f} MiB）")
        return advice

    if category.value == "legacy":
        advice.append("旧版 .doc：请用 --convert-legacy 走项目内 LibreOffice 隔离转换核验，"
                      "或在 Word 中另存为 .docx 后重新预检")
        return advice

    if category.value == "unsupported":
        advice.append(f"容器不可用（{category.reason}）：请用 Word/WPS 另存为 .docx，或重新导出 PDF 后再预检")
        return advice

    if category.value == "structure":
        if category.reason_code == "numbering_ambiguous":
            advice.append(f"原件题号需调整：{category.reason}")
            if "带圈" in category.reason:
                # 与产品真实行为逐字对齐：解析区内重新从 ① 开始的第二组枚举会被
                # 并入原题（字符全保留），那不是"会被拒绝"的形状。
                advice.append("会被并入原题（逐字保留、不新建题）的形状：解析区内重新从 ① 开始的"
                              "第二组枚举；若那其实是你想要的分题，请为每题加显式【题目N】标记。"
                              "仍然整份拒绝的形状：跳号（没有前序 ①② 就直接出行首 ③④），"
                              "以及首个圈号自带答案但块内没有（1）（2）子问标记")
            if category.expected_questions is not None and category.blocks is not None:
                advice.append(f"当前可识别题号 {category.expected_questions}、实际切块 {category.blocks}")
        elif category.reason_code == "numbering_unrecognized":
            advice.append("未识别到可用题号：请统一为“1、”“第1题”或“【题目1】”，"
                          "并在题号与数字正文之间加空格或制表符（例如“1. 2米…”而不是“1.2米…”）")
        elif category.reason_code == "numbering_mismatch":
            advice.append(f"题号期望 {category.expected_questions} 与实际切块 {category.blocks} 不一致："
                          "请检查是否有子项编号被当成题号，必要时改用【题目N】显式标记")
        elif category.reason_code == "formula_unsupported":
            advice.append(f"{category.reason}：请在 Word 中改用受支持的公式结构（产品对不认识的结构会整份拒绝，"
                          "不产生半成品导入）")
        else:
            advice.append(f"结构异常（{category.reason}）：请对照原件修正版式后重新预检")
        return advice

    if category.answer_section == "missing":
        advice.append("未见答案标记：若答案在同目录解析版中，批量时用 source_version_policy=analysis_only 或 pair_merge；"
                      "否则入库后按 answer_status=unknown 人工补全")
    if probe is not None and probe.mtef_objects and not category.reason_code:
        advice.append(f"含 {probe.mtef_objects} 个 MathType 对象：预检不下可转换结论，实际读取结果以产品链路试点为准")
    return advice


def classify_legacy(path: Path, limits: PreflightLimits, *,
                    converted_probe: DocxProbe | None = None) -> Category:
    """旧 .doc 未经转换核验时一律 legacy，禁止混入成功率分母。"""
    if converted_probe is None:
        return Category("legacy", "未经转换核验", None, None, "missing", ())
    return classify_docx(converted_probe, limits)


def classify_pdf(path: Path, limits: PreflightLimits) -> Category:
    """PDF 走页数配额与文本层判定，扫描件标注需 OCR 核验但不算未分类。"""
    import fitz

    try:
        with fitz.open(path) as document:
            pages = document.page_count
            text = "".join(page.get_text() for page in document)
    except Exception:  # 容器损坏的 PDF 明确归 unsupported，不让预检整体中断
        return Category("unsupported", "PDF 容器无法打开", None, None, "missing", ())
    if pages > limits.max_pages:
        return Category("budget", "页数超出导入配额", None, None, answer_section_of(text),
                        ("SMART_DOC_MAX_PAGES",), "page_budget", pages)
    if not text.strip():
        return Category("auto", "扫描件：需本地 OCR 后逐题人工核验", None, None, "missing", (),
                        "scan_ocr_needed", pages)
    counted = classify_docx(
        DocxProbe(media_count=0, media_bytes=0, metafile_count=0, omath_total=0, omath_unsupported=0,
                  mtef_objects=0, text=text, pages=pages, embeddings=0, embeddings_truncated=False),
        limits,
    )
    return counted


CATEGORY_LABELS = {
    "auto": "可自动导入（待试点核验）",
    "budget": "预算类（可调配额解决）",
    "structure": "结构类（必须改原件）",
    "legacy": "DOC待转换（未核验）",
    "unsupported": "不支持",
}

ANSWER_LABELS = {"inline": "题内答案", "separate": "独立答案区", "missing": "未见答案"}


@dataclass(frozen=True)
class CorpusEntry:
    rel: str
    sha256: str
    size: int
    container: str
    category: Category
    probe: DocxProbe | None
    advice: tuple[str, ...]
    error: str | None


def summarize(entries: list[CorpusEntry]) -> dict:
    """聚合口径：三档核验状态分开统计，未核验旧 DOC 不进入分母。"""
    categories: dict[str, int] = {}
    containers: dict[str, int] = {}
    seen: dict[str, int] = {}
    first_index: dict[str, int] = {}
    for index, entry in enumerate(entries):
        seen[entry.sha256] = seen.get(entry.sha256, 0) + 1
        first_index.setdefault(entry.sha256, index)

    media_total = media_max = 0
    metafile_total = ole_total = 0
    omath_unsupported = 0
    by_blocks = by_expected = 0
    counted = 0
    tiers = {"docx_native": 0, "doc_converted": 0, "doc_unverified": 0}
    for index, entry in enumerate(entries):
        categories[entry.category.value] = categories.get(entry.category.value, 0) + 1
        containers[entry.container] = containers.get(entry.container, 0) + 1
        if entry.probe is not None:
            media_total += entry.probe.media_count
            media_max = max(media_max, entry.probe.media_count)
            metafile_total += entry.probe.metafile_count
            ole_total += entry.probe.embeddings
            omath_unsupported += entry.probe.omath_unsupported

        if entry.container == "doc":
            tiers["doc_unverified" if entry.category.value == "legacy" else "doc_converted"] += 1
        elif entry.container == "docx":
            tiers["docx_native"] += 1

        if entry.category.value in ("legacy", "unsupported") or entry.error:
            continue
        if first_index[entry.sha256] != index:
            continue          # 同内容只在首个出现处计数，避免题数虚高
        if entry.category.blocks is not None or entry.category.expected_questions is not None:
            counted += 1
        if entry.category.blocks is not None:
            by_blocks += entry.category.blocks
        if entry.category.expected_questions is not None:
            by_expected += entry.category.expected_questions

    return {
        "total": len(entries),
        "verified_total": sum(1 for e in entries
                              if e.category.value not in ("legacy", "unsupported") and not e.error),
        "categories": categories,
        "containers": containers,
        "tiers": tiers,
        "duplicate_groups": sum(1 for count in seen.values() if count > 1),
        "media_total": media_total,
        "media_max": media_max,
        "metafile_total": metafile_total,
        "ole_total": ole_total,
        "omath_unsupported_total": omath_unsupported,
        "questions_by_blocks": by_blocks,
        "questions_by_expected": by_expected,
        "questions_coverage": counted,
        "uncategorized": sum(1 for e in entries if e.category.value not in CATEGORY_LABELS),
    }


def entry_to_dict(entry: CorpusEntry, limits: PreflightLimits | None = None) -> dict:
    payload = {
        "rel": entry.rel, "sha256": entry.sha256, "size": entry.size, "container": entry.container,
        "category": entry.category.value, "reason": entry.category.reason,
        "reason_code": entry.category.reason_code,
        "expected_questions": entry.category.expected_questions, "blocks": entry.category.blocks,
        "answer_section": entry.category.answer_section, "budget_flags": list(entry.category.budget_flags),
        "media": entry.probe.media_count if entry.probe else None,
        "metafile": entry.probe.metafile_count if entry.probe else None,
        "embeddings": entry.probe.embeddings if entry.probe else None,
        "mtef_objects": entry.probe.mtef_objects if entry.probe else None,
        "embeddings_truncated": entry.probe.embeddings_truncated if entry.probe else None,
        "omath": entry.probe.omath_total if entry.probe else None,
        "omath_unsupported": entry.probe.omath_unsupported if entry.probe else None,
        "pages": entry.probe.pages if entry.probe else entry.category.pages,
        "advice": list(entry.advice), "error": entry.error,
    }
    if limits is not None:
        payload["limits"] = {"max_images": limits.max_images, "max_pages": limits.max_pages,
                             "max_upload_mb": limits.max_upload_bytes // 2**20,
                             "max_session_mb": limits.max_session_bytes // 2**20}
    return payload


def _numbers(category: Category) -> str:
    parts = []
    if category.expected_questions is not None:
        parts.append(f"期望 {category.expected_questions}")
    if category.blocks is not None:
        parts.append(f"切块 {category.blocks}")
    return " / ".join(parts) if parts else "-"


def render_markdown(entries: list[CorpusEntry], summary: dict, corpus: Path, *,
                    limits: PreflightLimits | None = None) -> str:
    """报告自带口径标注：三档核验状态、上限快照、MathType 计数含义，单读 report.md 也不误导。"""
    tiers = summary["tiers"]
    lines = [
        "# 学科语料预检报告",
        "",
        f"- 语料目录：`{corpus}`",
        f"- 文件总数：{summary['total']}",
        f"- 核验档位：DOCX 原生已核验 {tiers['docx_native']} 份 / DOC 转换后已核验 {tiers['doc_converted']} 份 / "
        f"DOC 未核验 {tiers['doc_unverified']} 份",
        f"- **只有前两档进入成功率分母**；DOC 未核验 {tiers['doc_unverified']} 份禁止计入成功率与题数",
        f"- 重复内容组：{summary['duplicate_groups']}；未分类：{summary['uncategorized']}",
    ]
    if limits is not None:
        lines.append(f"- 预检采用的配置上限：图片 {limits.max_images} 张/份、页数 {limits.max_pages}、"
                     f"上传 {limits.max_upload_bytes // 2**20} MiB、会话图片 {limits.max_session_bytes // 2**20} MiB"
                     "（预算类表示超这些上限，上限变更本身需按设计文档审批）")
    lines += [
        f"- 图片合计 {summary['media_total']}（单份最大 {summary['media_max']}）；"
        f"WMF/EMF {summary['metafile_total']} 张；OLE 对象 {summary['ole_total']} 个；OMML 不支持 {summary['omath_unsupported_total']} 处",
        "- **MathType(OLE) 计数不表示不可转换**：预检只探测容器内是否存在 Equation Native 流，"
        "产品对该路径解析失败时保留来源预览而不拒绝文件，可读数需走试点",
        f"- 题数估计：按实际切块 **{summary['questions_by_blocks']}**、按题号期望 **{summary['questions_by_expected']}**；"
        f"该估计只覆盖 {summary['questions_coverage']} 份产出题数件，不是全部已核验件",
        "",
        "## 类别分布",
        "",
        "| 类别 | 份数 |",
        "|---|---|",
    ]
    for value, count in sorted(summary["categories"].items(), key=lambda kv: -kv[1]):
        lines.append(f"| {CATEGORY_LABELS.get(value, value)} | {count} |")

    lines += ["", "## 逐件明细", "",
              "| 文件 | 容器 | 类别 | 题数 | 答案 | 图片 | WMF/EMF | OLE | 说明 |",
              "|---|---|---|---|---|---|---|---|---|"]
    for entry in entries:
        probe = entry.probe
        lines.append(
            f"| `{entry.rel}` | {entry.container} | {CATEGORY_LABELS.get(entry.category.value, entry.category.value)} "
            f"| {_numbers(entry.category)} "
            f"| {ANSWER_LABELS.get(entry.category.answer_section, entry.category.answer_section)} "
            f"| {probe.media_count if probe else '-'} "
            f"| {probe.metafile_count if probe else '-'} "
            f"| {probe.embeddings if probe else '-'} "
            f"| {entry.category.reason or entry.error or ''} |")
    return "\n".join(lines) + "\n"


def render_fix_list(entries: list[CorpusEntry], corpus: Path) -> str:
    """整改清单：分节区分“必须改原件 / 需审批的配额 / 需转换核验 / 容器不可用”。"""
    buckets: dict[str, list[CorpusEntry]] = {}
    for entry in entries:
        if entry.advice or entry.error:
            buckets.setdefault(entry.category.value, []).append(entry)

    order = [("structure", "必须改原件（结构类）"), ("budget", "需审批的配置上限（预算类）"),
             ("legacy", "需转换核验（旧 DOC）"), ("auto", "提示（答案或 MathType 待核验）"),
             ("unsupported", "容器不可用")]
    total = sum(len(items) for items in buckets.values())
    lines = ["# 原件整改与配额调整清单", "", f"- 语料目录：`{corpus}`", f"- 需要动作：{total} 份", ""]
    for value, title in order:
        items = buckets.get(value) or []
        if not items:
            continue
        lines += [f"## {title}（{len(items)} 份）", ""]
        for entry in items:
            lines.append(f"### {entry.rel}")
            if entry.error:
                lines.append(f"- 剖析异常：{entry.error}")
            for item in entry.advice:
                lines.append(f"- 动作：{item}")
            lines.append("")
    return "\n".join(lines) + "\n"


def write_jsonl(entries: list[CorpusEntry], out: Path, *, overwrite: bool = False,
                limits: PreflightLimits | None = None) -> None:
    if out.exists() and not overwrite:
        raise FileExistsError(f"预检报告已存在，需显式覆盖：{out}")
    payload = "".join(json.dumps(entry_to_dict(entry, limits), ensure_ascii=False) + "\n" for entry in entries)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(payload, encoding="utf-8")
