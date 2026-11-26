"""OMML 弧记号与三种结构：⌢/⏜ 弧、sPre 前置上下标、borderBox 边框。

语料实测（工作日志/2026-11-10-P2根因核查/omml_tags.json）：⌢ 375 次、sPre 36 次、
borderBox 30 次、⏜ 15 次，全部因"暂不支持"整份拒绝导入。
"""
import pytest
from docx.oxml import parse_xml

from app.exceptions import BadRequestError
from app.services.omml_math import omml_to_latex
from tests.test_document_recognition import MATH


def math(xml: str) -> str:
    return omml_to_latex(parse_xml(f'<m:oMath {MATH}>{xml}</m:oMath>'))


def acc(char: str, body: str = '<m:r><m:t>AB</m:t></m:r>') -> str:
    return (f'<m:acc><m:accPr><m:chr m:val="{char}"/></m:accPr>'
            f'<m:e>{body}</m:e></m:acc>')


def group(char: str, pos: str, body: str = '<m:r><m:t>AB</m:t></m:r>') -> str:
    return (f'<m:groupChr><m:groupChrPr><m:chr m:val="{char}"/>'
            f'<m:pos m:val="{pos}"/><m:vertJc/></m:groupChrPr>'
            f'<m:e>{body}</m:e></m:groupChr>')


def s_pre(sub: str, sup: str, base: str = 'x') -> str:
    def slot(name, value):
        return (f'<m:{name}><m:r><m:t>{value}</m:t></m:r></m:{name}>'
                if value else f'<m:{name}/>')
    return ('<m:sPre><m:sPrePr/>'
            + f'<m:e><m:r><m:t>{base}</m:t></m:r></m:e>'
            + slot('sub', sub) + slot('sup', sup) + '</m:sPre>')


def test_acc_arc_maps_to_overset_frown():
    assert math(acc('⌢')) == r'\overset{\frown}{AB}'


def test_group_chr_top_arc_maps_to_overset_frown():
    assert math(group('⏜', 'top')) == r'\overset{\frown}{AB}'


def test_acc_keeps_rejecting_unknown_char():
    with pytest.raises(BadRequestError, match='重音符号'):
        math(acc('⏢'))


def test_spre_renders_pre_scripts():
    assert math(s_pre('2', '3')) == '{}_{2}^{3}x'


def test_spre_without_sub_only_sup():
    assert math(s_pre('', '2')) == '{}^{2}x'


def test_border_box_maps_to_boxed():
    assert math('<m:borderBox><m:e><m:r><m:t>a+b</m:t></m:r></m:e></m:borderBox>') \
        == r'\boxed{a+b}'
