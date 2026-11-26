"""MathType binary regression: real source streams, never execute embedded OLE."""
from pathlib import Path
import struct
from types import SimpleNamespace
import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part

FIXTURES = Path(__file__).parent / 'fixtures/mtef'


def test_mathtype_private_spacing_is_not_a_lost_symbol():
    from app.services.mtef_math import mtef_to_latex
    data = b'\x05\x01\x00\x05\x02DSMT5\x00\x01\x01\x00\x02\x00\x83m\x00\x02\x00\x98\x04\xef\x02\x00\x83n\x00\x00\x00'
    assert mtef_to_latex(data) == r'm\;n'


@pytest.mark.parametrize('case', ['depth', 'records', 'unknown_private_character', 'empty'])
def test_bounded_mtef_refuses_untrusted_streams(case):
    from app.services.mtef_math import mtef_to_latex, UnsupportedEquation
    header = b'\x03\x01\x01\x03\x1e'
    if case == 'depth': body = b'\x01'*40 + b'\x00'*41
    if case == 'records': body = b'\x0a'*4100 + b'\x00'
    if case == 'unknown_private_character': body = b'\x02\x83\x01\xf0\x00'
    if case == 'empty': body = b'\x01\x00\x00'
    with pytest.raises(UnsupportedEquation):
        mtef_to_latex(header+body)


@pytest.mark.parametrize('data', [
    '030101031e2107000283610002836200028363000283640002836500028366000000',
    '050100050244534d54350001010207000200836100020083620002008363000200836400020083650002008366000000',
])
def test_inline_ruler_cannot_consume_formula_characters(data):
    from app.services.mtef_math import mtef_to_latex
    assert mtef_to_latex(bytes.fromhex(data)) == 'abcdef'


@pytest.mark.parametrize('data', [
    '030101031e01028461000000',  # font-dependent Symbol slot, not Latin a
    '030101031e0883004f62736375726553796d626f6c00'  # custom font redefines variable style
    '01028361000000',
])
def test_ambiguous_v3_font_encoding_requires_source_preview(data):
    from app.services.mtef_math import mtef_to_latex, UnsupportedEquation
    with pytest.raises(UnsupportedEquation):
        mtef_to_latex(bytes.fromhex(data))


@pytest.mark.parametrize('data', [
    '030101031e01028273000282690002826e00028378000000',
    '050100050244534d543500010100020082730002008269000200826e0002008378000000',
])
def test_function_style_is_an_operator_not_four_variables(data):
    from app.services.mtef_math import mtef_to_latex
    assert mtef_to_latex(bytes.fromhex(data)) == r'\operatorname{sin}x'


def test_mutually_exclusive_v5_character_encodings_are_rejected():
    from app.services.mtef_math import mtef_to_latex, UnsupportedEquation
    with pytest.raises(UnsupportedEquation):
        mtef_to_latex(bytes.fromhex('050100050244534d54350001010002148361006161000000'))


def test_adjacent_functions_keep_explicit_start_boundaries():
    from app.services.mtef_math import mtef_to_latex
    data = bytes.fromhex('050100050244534d543500010100020282730002008269000200826e0002028263000200826f00020082730002008378000000')
    assert mtef_to_latex(data) == r'\operatorname{sin}\operatorname{cos}x'


def test_v3_auto_recognition_flag_does_not_split_one_function():
    from app.services.mtef_math import mtef_to_latex
    data = bytes.fromhex('030101031e01128273001282690012826e00028378000000')
    assert mtef_to_latex(data) == r'\operatorname{sin}x'


def test_deep_ole_directory_falls_back_instead_of_failing_import():
    import olefile
    from app.services.word_equations import read_equation
    free, end, fat_mark = 0xffffffff, 0xfffffffe, 0xfffffffd
    count = 1400
    directories = (count+4)//4
    fats = (directories+127)//128
    header = bytearray(512); header[:8] = olefile.MAGIC
    struct.pack_into('<HHHHH',header,24,0x3e,3,0xfffe,9,6)
    struct.pack_into('<IIIIIIIII',header,40,0,fats,0,0,4096,end,0,end,0)
    struct.pack_into('<109I',header,76,*([directories+i for i in range(fats)]+[free]*(109-fats)))
    def entry(name, kind, right=free, child=free):
        data = bytearray(128); name = (name+'\0').encode('utf-16le'); data[:len(name)] = name
        struct.pack_into('<HBBIII',data,64,len(name),kind,1,free,right,child)
        struct.pack_into('<IQ',data,116,end,0)
        return data
    entries = entry('Root Entry',5,child=1)+b''.join(
        entry('s%04d'%i,2,right=i+1 if i<count else free) for i in range(1,count+1))
    entries += b'\0'*(directories*512-len(entries))
    fat = list(range(1,directories))+[end]+[fat_mark]*fats
    fat += [free]*(fats*128-len(fat))
    data = bytes(header)+entries+struct.pack('<%dI'%len(fat),*fat)
    part = SimpleNamespace(rels={'rId1':SimpleNamespace(is_external=False,
        reltype=RT.OLE_OBJECT,target_part=SimpleNamespace(blob=data))})
    element = parse_xml('<w:object xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:o="urn:schemas-microsoft-com:office:office" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<o:OLEObject Type="Embed" r:id="rId1"/></w:object>')
    assert read_equation(part,element) is None


@pytest.mark.parametrize('name,expected', [
    ('v3-angle', r'\angle I=90°+\frac{1}{2}\angle A'),
    ('v5-fraction', r'-\left(+\frac{5}{3}\right)=-\frac{5}{3}'),
    ('v5-ordering', r'-(+3.6)<-(+\frac{5}{3})<4\frac{2}{5}<-(-54)'),
])
def test_real_mtef_streams_keep_math_structure(name, expected):
    from app.services.mtef_math import mtef_to_latex
    assert mtef_to_latex((FIXTURES / (name+'.mtef')).read_bytes()) == expected


@pytest.mark.parametrize('name,prog_id,expected', [
    ('v3-angle', 'Equations', r'\angle I=90°+\frac{1}{2}\angle A'),
    ('v5-fraction', '', r'-\left(+\frac{5}{3}\right)=-\frac{5}{3}'),
])
def test_word_ole_is_inline_editable_math_without_preview_loss(tmp_path, name, prog_id, expected):
    from app.services.smart_doc_parser import SmartDocParser
    doc = Document()
    part = Part(PackURI('/word/embeddings/eq.bin'), 'application/vnd.openxmlformats-officedocument.oleObject',
                (FIXTURES / (name+'.ole')).read_bytes(), doc.part.package)
    rid = doc.part.relate_to(part, RT.OLE_OBJECT)
    p = doc.add_paragraph('1. 左')
    p.add_run()._r.append(parse_xml(
        '<w:object xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:o="urn:schemas-microsoft-com:office:office" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<o:OLEObject Type="Embed" ProgID="{prog_id}" r:id="{rid}"/></w:object>'))
    p.add_run('右')
    path = tmp_path/'source.docx'; doc.save(path)
    extracted = SmartDocParser()._parse_docx(path)
    assert extracted[0] == '1. 左$'+expected+'$右'
    assert extracted[1] == []
    assert extracted.metadata['formula_count'] == 1
    assert extracted.metadata['mtef_formula_count'] == 1


@pytest.mark.parametrize('mutation', ['truncated', 'unknown', 'oversized', 'trailing', 'unsupported_version'])
def test_mtef_never_returns_partial_formula(mutation):
    from app.services.mtef_math import mtef_to_latex, UnsupportedEquation
    data = (FIXTURES/'v3-angle.mtef').read_bytes()
    if mutation == 'truncated': data = data[:-4]
    if mutation == 'unknown': data = data[:5]+b'\x0f'+data[6:]
    if mutation == 'oversized': data = data*2000
    if mutation == 'trailing': data += b'other formula'
    if mutation == 'unsupported_version': data = b'\x06'+data[1:]
    with pytest.raises(UnsupportedEquation):
        mtef_to_latex(data)
