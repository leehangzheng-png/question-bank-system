"""公式体检：扫描规则与接口契约。"""
import pytest
import pytest_asyncio

from app.services import formula_audit
from app.services.auth_service import create_access_token
from tests.conftest import create_test_question, create_test_subject


@pytest.fixture(autouse=True)
def _fresh_cache():
    formula_audit.clear_cache()
    yield
    formula_audit.clear_cache()


# ---------------------------------------------------------------
# 扫描规则（与前端 utils/mathText.ts 对齐）
# ---------------------------------------------------------------

def kinds(text: str) -> list[str]:
    return [issue.kind for issue in formula_audit.audit_text(text, question_id=1, field_name='content')]


def test_clean_formulas_are_not_reported():
    assert kinds(r'求 $\frac{1}{2}$ 与 $x^2$ 的值') == []
    assert kinds(r'显示公式 $$\frac{a}{b}$$ 也算干净') == []
    assert kinds(r'括号写法 \(a+b\) 和 \[c+d\]') == []
    assert kinds('这道题没有公式') == []


def test_unclosed_delimiter_is_reported_once_per_opening():
    text = r'如图 $\angle ABC$，又 $$x=1'
    assert kinds(text) == ['unclosed']
    issue = formula_audit.audit_text(text, question_id=7, field_name='content')[0]
    assert issue.kind_label == '定界符没配对'
    assert '$$x=1' in issue.snippet or '$x=1' in issue.snippet


def test_display_formula_may_span_lines_but_inline_may_not():
    assert kinds('$$\n\\frac{1}{2}\n$$') == []
    assert kinds('行内 $a\nb$ 断了') == ['unclosed']


def test_glued_command_is_reported_with_the_split():
    issues = formula_audit.audit_text(r'$\angleECF$ 与 $\frac12$', question_id=3, field_name='content')
    assert [issue.kind for issue in issues] == ['glued']
    assert '\\angle' in issues[0].detail and 'ECF' in issues[0].detail


def test_empty_formula_and_unbalanced_braces():
    assert kinds('$ $ 空的') == ['empty']
    assert kinds(r'$\frac{1}{2$ 少了右括号') == ['braces']


def test_fullwidth_scalable_delimiters_are_reported_but_text_is_not():
    assert kinds(r'$3\left（3x-4\right）-42$') == ['delimiter']
    assert kinds(r'$\left ［x\right ］$') == ['delimiter']
    assert kinds(r'$\left(x\right)$ 与正文（说明）') == []
    assert kinds(r'$\text{（说明）}$') == []


def test_scalable_delimiters_ignore_escaped_commands_and_comments():
    assert kinds(r'$\\left（x$') == []
    assert kinds('$$x % \\left（\n+y$$') == []
    assert kinds(r'$\%\left（x\right）$') == ['delimiter']
    assert kinds('$$\\left % comment\n（x\\right）$$') == ['delimiter']


def test_scalable_curly_delimiter_guidance_requires_escaped_braces():
    issue = formula_audit.audit_text(r'$\left｛x\right｝$', question_id=1, field_name='content')[0]
    assert r'\{' in issue.detail and r'\}' in issue.detail


def test_escaped_dollar_is_not_a_delimiter():
    assert kinds(r'价格 \$5 与 \$6') == []
    assert kinds(r'$\frac{1}{2}$ 与 \$ 无关') == []


# ---------------------------------------------------------------
# 接口
# ---------------------------------------------------------------

@pytest_asyncio.fixture
async def seeded(client, auth_headers):
    subject = await create_test_subject(client, name='体检科目', headers=auth_headers)
    clean = await create_test_question(client, subject_id=subject['id'], content=r'干净题目 $x^2$', headers=auth_headers)
    broken = await create_test_question(client, subject_id=subject['id'],
        content=r'粘连 $\angleECF$ 与未闭合 $$a=1', headers=auth_headers)
    await create_test_question(client, subject_id=subject['id'],
        content=r'解析里有问题', explanation=r'$$\frac{1}{2$', headers=auth_headers)
    return {'subject': subject, 'clean': clean, 'broken': broken}


@pytest.mark.asyncio
async def test_audit_endpoint_lists_issues_and_summary(client, auth_headers, seeded):
    response = await client.get('/api/formula-audit/', headers=auth_headers)
    assert response.status_code == 200, response.text
    data = response.json()['data']
    assert data['summary']['scanned_questions'] >= 3
    by_kind = data['summary']['by_kind']
    assert by_kind['glued'] >= 1 and by_kind['unclosed'] >= 1 and by_kind['braces'] >= 1
    assert data['summary']['issue_count'] == data['total'] or data['kind'] is not None
    fields = {(item['question_id'], item['field_label']) for item in data['items']}
    assert (seeded['broken']['id'], '题干') in fields
    assert all(item['question_id'] != seeded['clean']['id'] for item in data['items'])


@pytest.mark.asyncio
async def test_audit_can_filter_by_kind_and_subject(client, auth_headers, seeded):
    response = await client.get('/api/formula-audit/?kind=glued', headers=auth_headers)
    items = response.json()['data']['items']
    assert items and all(item['kind'] == 'glued' for item in items)
    assert response.json()['data']['kind'] == 'glued'

    other = await create_test_subject(client, name='别的科目', headers=auth_headers)
    empty = await client.get(f"/api/formula-audit/?subject_id={other['id']}", headers=auth_headers)
    assert empty.json()['data']['total'] == 0
    assert empty.json()['data']['summary']['scanned_questions'] == 0


@pytest.mark.asyncio
async def test_audit_paginates_and_keeps_totals(client, auth_headers, seeded):
    first = (await client.get('/api/formula-audit/?page_size=1&page=1', headers=auth_headers)).json()['data']
    second = (await client.get('/api/formula-audit/?page_size=1&page=2', headers=auth_headers)).json()['data']
    assert len(first['items']) == 1 and len(second['items']) == 1
    assert first['items'][0] != second['items'][0]
    assert first['total'] == second['total']


@pytest.mark.asyncio
async def test_audit_rejects_unknown_kind_and_bad_parameters(client, auth_headers):
    response = await client.get('/api/formula-audit/?kind=nonsense', headers=auth_headers)
    assert response.status_code == 200
    assert response.json()['data']['kind'] is None
    assert (await client.get('/api/formula-audit/?page=0', headers=auth_headers)).status_code == 422
    assert (await client.get('/api/formula-audit/?type=9', headers=auth_headers)).status_code == 422


@pytest.mark.asyncio
async def test_audit_is_admin_only(client, db_session):
    from app.models.user import User
    user = User(username='viewer-公式', password_hash='x', role='viewer')
    db_session.add(user)
    await db_session.flush()
    token = create_access_token(data={'sub': user.username, 'role': user.role})
    response = await client.get('/api/formula-audit/', headers={'Authorization': 'Bearer ' + token})
    assert response.status_code == 403, response.text
