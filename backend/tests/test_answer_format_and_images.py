"""答案格式规范与图片服务安全测试。"""

from tests.image_fixtures import make_image

import pytest

from app.exceptions import BadRequestError
from app.services.answer_format import (
    judge_answer,
    normalize_answer_for_write,
    to_bool,
)


# ============================================================
# 写入归一化
# ============================================================

def test_normalize_judge_variants_to_bool():
    assert normalize_answer_for_write("对", 3) is True
    assert normalize_answer_for_write("正确", 3) is True
    assert normalize_answer_for_write("false", 3) is False
    assert normalize_answer_for_write("错误", 3) is False
    assert normalize_answer_for_write(True, 3) is True


def test_normalize_single_choice_letter():
    assert normalize_answer_for_write("a", 1) == "A"
    assert normalize_answer_for_write("B. 三角形", 1) == "B"
    # 纯文本答案（如选项本身是文字）保留原文
    assert normalize_answer_for_write("以上都是", 1) == "以上都是"
    # 英文单词开头不应被误判为选项字母
    assert normalize_answer_for_write("Apple", 1) == "Apple"


def test_normalize_multi_choice_forms():
    assert normalize_answer_for_write("A,C", 2) == ["A", "C"]
    assert normalize_answer_for_write("A、C", 2) == ["A", "C"]
    assert normalize_answer_for_write("AC", 2) == ["A", "C"]
    assert normalize_answer_for_write(["a", "c"], 2) == ["A", "C"]
    assert normalize_answer_for_write("A. 苹果, B. 香蕉", 2) == ["A", "B"]


# ============================================================
# 宽容判分
# ============================================================

def test_judge_single_letter_vs_text_answer():
    """用户提交字母、库里存选项全文（旧数据）时应通过选项映射判对。"""
    options = ["巴黎", "伦敦", "纽约"]
    assert judge_answer(1, "巴黎", "A", options) is True
    assert judge_answer(1, "巴黎", "B", options) is False
    # 字母对字母
    assert judge_answer(1, "A", "a", options) is True


def test_judge_multi_hybrid_formats():
    options = ["苹果", "香蕉", "梨"]
    # 库里是字母列表，用户提交字符串
    assert judge_answer(2, ["A", "C"], "A,C", options) is True
    assert judge_answer(2, ["A", "C"], "A", options) is False
    # 库里是选项全文，用户提交字母
    assert judge_answer(2, ["苹果", "梨"], ["A", "C"], options) is True
    # 库里带选项前缀
    assert judge_answer(2, ["A. 苹果", "C. 梨"], ["A", "C"], options) is True


def test_judge_judge_question_legacy_strings():
    assert judge_answer(3, "对", True) is True
    assert judge_answer(3, "错误", False) is True
    assert judge_answer(3, True, "对") is True
    assert judge_answer(3, True, "错误") is False


def test_judge_fill_in_alternatives():
    assert judge_answer(4, "北京 | Bejing", "北京") is True
    assert judge_answer(4, "北京 | Bejing", "上海") is False
    # 未用分隔符时整体匹配
    assert judge_answer(4, "3.14", "3.14") is True
    assert judge_answer(4, "3.14", "3.15") is False


def test_judge_essay_case_insensitive():
    assert judge_answer(5, "Hello World", "hello world") is True


def test_to_bool_edge_cases():
    assert to_bool(None) is None
    assert to_bool("乱写") is None
    assert to_bool("√") is True
    assert to_bool("×") is False


# ============================================================
# 图片服务安全
# ============================================================

def test_validate_image_bytes_rejects_non_image():
    from app.services.image_service import validate_image_bytes

    assert validate_image_bytes(b"<script>alert(1)</script>" + b"x" * 32) is None
    assert validate_image_bytes(b"RIFFxxxxWAVEfmt ") is None  # WAV 容器不是 WEBP
    assert validate_image_bytes(b"") is None


def test_validate_image_bytes_accepts_known_formats():
    from app.services.image_service import validate_image_bytes

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 16
    assert validate_image_bytes(png) == "png"
    assert validate_image_bytes(jpeg) == "jpg"


def test_save_bytes_rejects_non_image_content(tmp_path, monkeypatch):
    from app.config import settings
    from app.services.image_service import ImageService

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    svc = ImageService()

    with pytest.raises(BadRequestError):
        svc.save_bytes(b"definitely not an image", question_id=1, seq=0)


def test_save_bytes_corrects_extension(tmp_path, monkeypatch):
    from app.config import settings
    from app.services.image_service import ImageService

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    svc = ImageService()

    jpeg_bytes = make_image(format="JPEG")
    rel = svc.save_bytes(jpeg_bytes, question_id=1, seq=0, ext=".png")
    assert rel.endswith(".jpg")


def test_delete_rejects_path_traversal(tmp_path, monkeypatch):
    from app.config import settings
    from app.services.image_service import ImageService

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    svc = ImageService()

    with pytest.raises(BadRequestError):
        svc.delete("../outside_secret.txt")


def test_delete_by_question_cleans_directory(tmp_path, monkeypatch):
    from app.config import settings
    from app.services.image_service import ImageService

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    svc = ImageService()

    png = make_image()
    svc.save_bytes(png, question_id=42, seq=0)
    svc.save_bytes(png, question_id=42, seq=1)

    count = svc.delete_by_question(42)
    assert count == 2
    assert not (tmp_path / "q" / "42").exists()
