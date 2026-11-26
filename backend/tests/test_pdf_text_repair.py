"""PDF 文本层高位截断复原：U+D434 这类"被砍掉 0x10000 的数学字母"必须可证伪地还原。

取证：工作日志/2026-11-10-P2根因核查/pdf_truncation_check.txt —— 试点那份
原卷版 PDF 的文本层里，664 次出现、16 个字形全部落在 U+D434..U+D6FD，
+0x10000 后均为 MATHEMATICAL ITALIC/BOLD 区字符，NFKC 归一化得到裸字母。
"""
from app.services.pdf_text_repair import restore_truncated_astral
TRUNCATED_A = chr(0xD434)   # 真实值 U+1D434 MATHEMATICAL ITALIC CAPITAL A
TRUNCATED_B = chr(0xD435)
TRUNCATED_C = chr(0xD436)
TRUNCATED_ALPHA = chr(0xD6FC)  # 真实值 U+1D6FC MATHEMATICAL ITALIC SMALL ALPHA


def test_truncated_letters_recover_to_plain_letters():
    text = f'将△{TRUNCATED_A}{TRUNCATED_B}{TRUNCATED_C}沿{TRUNCATED_B}{TRUNCATED_C}方向平移'
    repaired, count = restore_truncated_astral(text)
    assert repaired == '将△ABC沿BC方向平移'
    assert count == 5


def test_greek_letter_recovers():
    assert restore_truncated_astral(TRUNCATED_ALPHA) == ('α', 1)


def test_hangul_without_truncated_meaning_is_untouched():
    assert restore_truncated_astral('가') == ('가', 0)      # 0xAC00：+0x10000 不在数学区
    assert restore_truncated_astral(chr(0xD455)) == (chr(0xD455), 0)  # 数学区空洞，无归一形式


def test_genuine_astral_letter_is_left_alone():
    """只有被截断的码点才复原；真正的 U+1D434 原样保留（它不是噪声）。"""
    text = '𝐴'
    assert restore_truncated_astral(text) == (text, 0)


def test_counter_matches_replacements():
    text = TRUNCATED_A * 664
    repaired, count = restore_truncated_astral(text)
    assert count == 664
    assert repaired == 'A' * 664


def test_plain_text_is_unchanged():
    text = '已知 $\\frac{1}{2}$，求 x 的值．50°，a≠b，∠AOB．'
    assert restore_truncated_astral(text) == (text, 0)


def test_empty_text_is_unchanged():
    assert restore_truncated_astral('') == ('', 0)


def test_native_metadata_contract_carries_the_repair_count():
    """PDF 抽取跨进程传回，契约是 extra=forbid：新字段必须显式声明，否则整份拒绝。"""
    from app.services.pdf_process.contracts import NativeMetadata

    model = NativeMetadata.model_validate({
        'method': 'native_pdf', 'vector_image_count': 0, 'source_regions': [],
        'warnings': [], 'astral_repaired_count': 664,
    })
    assert model.astral_repaired_count == 664


def test_native_metadata_contract_defaults_to_zero():
    from app.services.pdf_process.contracts import NativeMetadata

    model = NativeMetadata.model_validate({
        'method': 'native_pdf', 'vector_image_count': 0, 'source_regions': [], 'warnings': [],
    })
    assert model.astral_repaired_count == 0
