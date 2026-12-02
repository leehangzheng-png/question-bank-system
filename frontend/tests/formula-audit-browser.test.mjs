import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync, mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { openMoreActions } from './headerActions.mjs'

/**
 * 公式体检页：把「页面上会显示成原文」的公式问题列出来，并能直接打开题目去改。
 *
 * 这个页面存在的理由：后端拿不到 KaTeX，但用户真正踩到的乱码（多打 `$` 变成 `$$`、
 * `\angleECF` 这种命令粘连字母）不需要完整解析器就能判定——判定规则与前端扫描器同一套。
 */
// 详情弹窗是异步拉的：`v-if="question"` 在请求回来前渲染不出任何正文，
// 只等 .el-dialog 出现就断言内容 = 用「弹窗开了」冒充「详情到了」，CI 慢一点就假红。
async function waitForDialogText(page, needle, timeout = 8000) {
  try {
    await page.waitForFunction(
      text => Array.from(document.querySelectorAll('.el-dialog'))
        .some(dialog => (dialog.textContent || '').includes(text)),
      needle, {timeout})
  } catch (error) {
    const dialogs = await page.locator('.el-dialog').allInnerTexts().catch(() => [])
    throw new Error('等不到对话框里的「' + needle + '」：实际 ' + JSON.stringify(dialogs))
  }
}

const ISSUES = [
  { question_id: 9001, field_name: 'content', field_label: '题干', kind: 'unclosed',
    kind_label: '定界符没配对', detail: '开界符找不到结束符，整段会显示成原文', snippet: '已知 $\\angle ABC，又 $$x=1' },
  { question_id: 9002, field_name: 'explanation', field_label: '解析', kind: 'glued',
    kind_label: '命令后粘连字母', detail: '\\angle + ECF，KaTeX 会当成未定义命令', snippet: '\\angleECF＝\\frac{1}{2}' },
]
const SUMMARY = { scanned_questions: 7738, formula_questions: 7345, scanned_fields: 32495,
  issue_count: 2, by_kind: { unclosed: 1, empty: 0, braces: 0, glued: 1 } }

test('formula audit lists problems and opens the question for editing', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port
  const contexts = []

  const open = async ({issues = ISSUES, summary = SUMMARY, detailDelay = 0} = {}) => {
    const context = await browser.newContext({viewport: {width: 1400, height: 950}})
    contexts.push(context)
    const page = await context.newPage()
    page.setDefaultTimeout(8000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'audit-test')
      localStorage.setItem('auth_user', JSON.stringify({id: 1, username: 'tester', role: 'admin'}))
    })
    const queries = []
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    const reply = (route, data) => route.fulfill({status: 200, contentType: 'application/json',
      body: JSON.stringify({code: 0, msg: 'ok', data})})
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname === '/api/formula-audit/') {
        queries.push(url.search)
        const kind = url.searchParams.get('kind')
        const rows = kind ? issues.filter(issue => issue.kind === kind) : issues
        return reply(route, {summary, items: rows, total: rows.length, page: 1, page_size: 20, kind})
      }
      if (/^\/api\/questions\/\d+$/.test(url.pathname)) {
        if (detailDelay) await new Promise(resolve => setTimeout(resolve, detailDelay))
        return reply(route, {id: 9001, type: 1, subject_id: 1, difficulty: 3, content: '体检打开的题目',
          options: ['A. 1', 'B. 2'], answer: 'A', answer_status: 'confirmed', explanation: null,
          images: [], tag_names: [], subject_name: '数学', created_at: '2026-11-16T00:00:00',
          updated_at: '2026-11-16T00:00:00'})
      }
      return reply(route, [])
    })
    return {page, queries, errors}
  }

  try {
    await t.test('summary and rows come from one scan call', async () => {
      const {page, queries, errors} = await open()
      await page.goto(origin + '/formula-audit')
      await page.locator('[data-testid="audit-table"] .el-table__row').first().waitFor()

      assert.equal(queries.length, 1, '进页面只查一次（后端按科目+题型缓存）')
      assert.equal(await page.locator('[data-testid="issue-total"] .num').innerText(), '2')
      assert.equal(await page.locator('[data-testid="kind-unclosed"] .num').innerText(), '1')
      assert.equal(await page.locator('[data-testid="kind-glued"] .num').innerText(), '1')

      const text = await page.locator('[data-testid="audit-table"]').innerText()
      assert.match(text, /9001/)
      assert.match(text, /定界符没配对/)
      assert.match(text, /题干/)
      assert.match(text, /命令后粘连字母/)
      assert.match(text, /解析/)
      assert.deepEqual(errors, [])
    })

    await t.test('filtering by kind asks the backend and narrows the table', async () => {
      const {page, queries} = await open()
      await page.goto(origin + '/formula-audit')
      await page.locator('[data-testid="audit-table"] .el-table__row').first().waitFor()
      await page.locator('[data-testid="audit-kind"]').click()
      await page.locator('.el-select-dropdown__item').filter({hasText: '定界符没配对'}).first().click()
      await page.waitForFunction(() => document.querySelectorAll('[data-testid="audit-table"] .el-table__row').length === 1)
      assert.ok(queries.some(search => search.includes('kind=unclosed')), '筛选要带 kind=unclosed')
      const text = await page.locator('[data-testid="audit-table"]').innerText()
      assert.match(text, /9001/)
      assert.doesNotMatch(text, /9002/)
    })

    await t.test('opening a question shows the detail dialog with the real stem', async () => {
      const {page} = await open()
      await page.goto(origin + '/formula-audit')
      await page.locator('[data-testid="audit-table"] .el-table__row').first().waitFor()
      await page.getByRole('button', {name: '打开题目'}).first().click()
      const dialog = page.locator('.el-dialog').filter({hasText: '题目详情'})
      await dialog.waitFor()
      await waitForDialogText(page, '体检打开的题目')
      assert.match(await dialog.innerText(), /体检打开的题目/)
    })

    await t.test('slow detail response still ends with the stem, not an empty dialog', async () => {
      const {page} = await open({detailDelay: 1200})
      await page.goto(origin + '/formula-audit')
      await page.locator('[data-testid="audit-table"] .el-table__row').first().waitFor()
      await page.getByRole('button', {name: '打开题目'}).first().click()
      const dialog = page.locator('.el-dialog').filter({hasText: '题目详情'})
      await dialog.waitFor()
      await waitForDialogText(page, '体检打开的题目')
      assert.match(await dialog.innerText(), /体检打开的题目/)
    })

    await t.test('clean scope says so instead of showing an empty table', async () => {
      const {page} = await open({issues: [], summary: {...SUMMARY, issue_count: 0,
        by_kind: {unclosed: 0, empty: 0, braces: 0, glued: 0}}})
      await page.goto(origin + '/formula-audit')
      await page.locator('[data-testid="audit-clear"]').waitFor()
      assert.equal(await page.locator('[data-testid="issue-total"] .num').innerText(), '0')
      assert.equal(await page.locator('[data-testid="audit-table"] .el-table__row').count(), 0)
      assert.match(await page.locator('[data-testid="audit-clear"]').innerText(), /不代表所有公式都能正确渲染/)
    })

    await t.test('invalid scalable delimiters are visible and filterable', async () => {
      const issue = {question_id: 487, field_name: 'explanation', field_label: '解析', kind: 'delimiter',
        kind_label: '伸缩括号无效', detail: '伸缩括号需要使用合法的定界符', snippet: '\\left（x+1\\right）'}
      const {page, queries, errors} = await open({issues: [issue], summary: {...SUMMARY, issue_count: 1,
        by_kind: {unclosed: 0, empty: 0, braces: 0, glued: 0, delimiter: 1}}})
      await page.goto(origin + '/formula-audit')
      await page.locator('[data-testid="audit-table"] .el-table__row').first().waitFor()
      assert.equal(await page.locator('[data-testid="kind-delimiter"] .num').innerText(), '1')
      await page.locator('[data-testid="audit-kind"]').click()
      await Promise.all([
        page.waitForResponse(response => response.url().includes('kind=delimiter')),
        page.locator('.el-select-dropdown__item').filter({hasText: '伸缩括号无效'}).first().click(),
      ])
      assert.ok(queries.some(search => search.includes('kind=delimiter')))
      assert.match(await page.locator('[data-testid="audit-table"]').innerText(), /487/)
      assert.deepEqual(errors, [])
      if (process.env.QB_AUDIT_SCREENSHOTS) {
        mkdirSync(process.env.QB_AUDIT_SCREENSHOTS, {recursive: true})
        await page.getByRole('heading', {name: '公式体检'}).click()
        await page.screenshot({path: join(process.env.QB_AUDIT_SCREENSHOTS, 'formula-delimiter.png'), fullPage: true, animations: 'disabled'})
      }
    })

    await t.test('更多 ▾ carries the entry for admins', async () => {
      const {page} = await open()
      await page.goto(origin + '/questions')
      const menu = await openMoreActions(page)
      const names = (await menu.locator('.el-dropdown-menu__item').allInnerTexts()).map(text => text.trim())
      assert.ok(names.includes('公式体检'), '管理员应能在更多菜单里看到公式体检（实际 ' + names.join('/') + '）')
      await menu.getByText('公式体检', {exact: true}).click()
      await page.waitForURL('**/formula-audit')
      await page.locator('[data-testid="audit-table"] .el-table__row').first().waitFor()
    })
  } finally {
    for (const context of contexts) await context.close()
    await browser.close()
    await vite.close()
  }
})
