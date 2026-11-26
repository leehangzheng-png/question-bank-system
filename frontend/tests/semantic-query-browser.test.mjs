import assert from 'node:assert/strict'
import { openMoreFilters } from './headerActions.mjs'
import { test } from 'node:test'
import path from 'node:path'
import { mkdirSync, realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const question = id => ({ id, content: `匹配题目 ${id}`, type: 3, difficulty: 3,
  answer: false, answer_status: 'confirmed', subject_id: 1, images: [], tags: [{ id: 1, name: '集合标签' }] })
const semantic = ids => ids.map((id, index) => ({ ...question(id), question_id: id, score: 1 - index / 100 }))
const listing = rows => ({ items: rows, total: rows.length, page: 1, page_size: 10 })
const reply = (route, data, status = 200) => route.fulfill({ status, contentType: 'application/json',
  body: JSON.stringify({ code: status === 200 || status === 202 ? 0 : status, msg: status < 400 ? '关键词搜索（测试降级）' : '隔离搜索失败', data }) })
const ids = Array.from({ length: 23 }, (_, i) => 101 + i)
async function until(check) {
  const end = Date.now() + 6000
  while (!await check()) {
    assert.ok(Date.now() < end, 'expected request/UI state did not appear')
    await new Promise(resolve => setTimeout(resolve, 20))
  }
}
const rows = async page => page.locator('.question-table-wrap .el-table__body-wrapper .el-table__row').evaluateAll(nodes =>
  nodes.map(node => Number(node.querySelectorAll('td')[1].innerText.trim())))
const idle = page => until(async () => await page.locator('.question-table-wrap .el-loading-mask:visible').count() === 0)
async function startSearch(page, text = '自然语言意图') {
  await page.getByText('语义', { exact: true }).click()
  const input = page.getByPlaceholder('用自然语言描述题目...')
  await input.fill(text); await input.press('Enter')
  await page.getByText('匹配题目 101', { exact: true }).waitFor()
  await idle(page)
}
async function exportDialog(page) {
  await page.getByRole('button', { name: '导出', exact: true }).click()
  return page.getByRole('dialog', { name: '导出题目', exact: true })
}

test('semantic query retains one ranked membership across pages and export', async t => {
  const vite = await createServer({ root: frontend, server: { host: '127.0.0.1', port: 0,
    fs: { allow: [frontend, realpathSync(path.join(frontend, 'node_modules'))] } } })
  await vite.listen()
  const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
  const browser = await chromium.launch({ headless: true })
  const scenario = (name, run) => t.test(name, { skip: !!process.env.UI08_CASE && !new RegExp(process.env.UI08_CASE).test(name) }, async () => {
    const context = await browser.newContext({ viewport: { width: 1500, height: 1000 } })
    const page = await context.newPage(); page.setDefaultTimeout(6000)
    await page.addInitScript(() => {
      if (!localStorage.getItem('auth_token')) {
        localStorage.setItem('auth_token', 'isolated-ui08')
        localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: '语义搜索验收', role: 'admin' }))
      }
    })
    const requests = [], errors = [], holds = []
    let intercept = async () => false, resultIds = ids, fail = false
    page.on('pageerror', error => errors.push(error.message))
    await page.route('**/api/**', async route => {
      const request = route.request(), url = new URL(request.url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      const record = { method: request.method(), path: url.pathname, query: url.search, body: request.postDataJSON() }
      requests.push(record)
      if (await intercept(route, record)) return
      let data = []
      if (url.pathname === '/api/questions/') data = listing([question(1), question(2)])
      if (url.pathname === '/api/semantic-search/') return reply(route, fail ? null : semantic(resultIds), fail ? 503 : 200)
      if (url.pathname.startsWith('/api/subjects')) data = [{ id: 1, name: '测试科目', parent_id: null, sort: 0, children: [] }]
      if (url.pathname === '/api/tags/') data = [{ id: 1, name: '集合标签' }]
      if (url.pathname === '/api/exports/tasks') data = { items: [], total: 0, page: 1, page_size: 10 }
      if (url.pathname === '/api/exports/preview-count') data = { count: record.body.question_ids?.length || 2 }
      await reply(route, data)
    })
    const hold = (route, data) => {
      let release
      const gate = new Promise(resolve => { release = resolve })
      const done = gate.then(() => reply(route, data).catch(() => {}))
      const value = async () => { release(); await done }; holds.push(value); return value
    }
    const capture = async name => {
      if (!process.env.UI08_SCREENSHOTS) return
      mkdirSync(process.env.UI08_SCREENSHOTS, { recursive: true })
      await page.screenshot({ path: path.join(process.env.UI08_SCREENSHOTS, name + '.png'), fullPage: true })
    }
    try {
      await page.goto(origin + '/questions'); await page.getByText('匹配题目 1', { exact: true }).waitFor()
      await run({ page, requests, capture, hold, intercept: fn => { intercept = fn },
        setIds: value => { resultIds = value }, fail: value => { fail = value } })
      assert.deepEqual(errors, [])
    } finally {
      for (const release of holds) await release()
      await context.close()
    }
  })
  try {
    await scenario('keyword_pagination_and_reload_do_not_reset_to_first_page', async ({ page, requests, intercept }) => {
      intercept(async (route, record) => {
        if (record.path !== '/api/questions/') return false
        const params = new URLSearchParams(record.query), number = Number(params.get('page') || 1)
        const pageIds = Array.from({ length: 23 }, (_, i) => i + 1).slice((number - 1) * 10, number * 10)
        await reply(route, { items: pageIds.map(question), total: 23, page: number, page_size: 10 }); return true
      })
      await page.getByPlaceholder('搜索题目...').fill('分页关键词')
      await page.getByPlaceholder('搜索题目...').press('Enter'); await idle(page)
      assert.deepEqual(await rows(page), Array.from({ length: 10 }, (_, i) => i + 1))
      const before = requests.length
      await page.locator('.el-pager').getByText('2', { exact: true }).click()
      await page.getByText('匹配题目 11', { exact: true }).waitFor(); await idle(page)
      assert.deepEqual(await rows(page), Array.from({ length: 10 }, (_, i) => i + 11))
      assert.deepEqual(requests.slice(before).filter(r => r.path === '/api/questions/').map(r => new URLSearchParams(r.query).get('page')), ['2'])
      await page.reload(); await page.getByText('匹配题目 11', { exact: true }).waitFor()
      assert.equal(await page.getByPlaceholder('搜索题目...').inputValue(), '分页关键词')
    })
    await scenario('refresh_semantic_preserves_page_when_membership_still_fits', async ({ page, requests }) => {
      await startSearch(page)
      await page.locator('.el-pager').getByText('2', { exact: true }).click()
      await until(async () => (await rows(page))[0] === 111)
      await page.getByRole('button', { name: '刷新结果', exact: true }).click(); await idle(page)
      assert.deepEqual(await rows(page), ids.slice(10, 20))
      assert.equal(requests.filter(r => r.path === '/api/questions/').length, 1)
    })
    await scenario('pagination_and_size_keep_semantic_snapshot', async ({ page, requests, capture }) => {
      await startSearch(page)
      const calls = requests.filter(r => r.path === '/api/semantic-search/')
      assert.equal(calls.at(-1).body.top_k, 100)
      assert.deepEqual(await rows(page), ids.slice(0, 10))
      await page.getByText('最多 100 条匹配结果', { exact: false }).waitFor()
      await page.getByText('关键词搜索（测试降级）', { exact: false }).waitFor()
      const before = requests.length
      await page.locator('.el-pager').getByText('2', { exact: true }).click()
      await until(async () => (await rows(page))[0] === 111)
      assert.deepEqual(await rows(page), ids.slice(10, 20))
      assert.equal(requests.slice(before).filter(r => /questions\/|semantic-search/.test(r.path)).length, 0)
      await capture('semantic-page-2')
      await page.locator('.el-pagination__sizes').click()
      await page.getByRole('option', { name: /^20\s*条\/页$/ }).click()
      await until(async () => (await rows(page)).length === 20)
      assert.deepEqual(await rows(page), ids.slice(0, 20))
      assert.equal(requests.filter(r => r.path === '/api/semantic-search/').length, calls.length)
    })
    await scenario('filtered_export_freezes_all_pages_and_create_payload', async ({ page, requests, intercept, capture }) => {
      let created
      intercept(async (route, record) => {
        if (record.path !== '/api/exports/tasks' || record.method !== 'POST') return false
        created = record.body
        await reply(route, { id: 'isolated-task', format: 'json', status: 'succeeded', phase: 'finalizing', total_count: 23,
          processed_count: 23, can_download: false, created_at: '', expires_at: '' }, 202)
        return true
      })
      await startSearch(page)
      // An unsent text draft must not redefine the already displayed membership.
      await page.getByPlaceholder('用自然语言描述题目...').fill('尚未提交的新意图')
      const dialog = await exportDialog(page)
      await dialog.getByText('JSON (.json)', { exact: true }).click()
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
      await dialog.getByText('23', { exact: true }).waitFor()
      const selection = requests.findLast(r => r.path === '/api/exports/preview-count').body
      assert.deepEqual(selection, { scope: 'selected', question_ids: ids })
      await capture('semantic-export-frozen')
      await dialog.getByRole('button', { name: '创建任务', exact: true }).click()
      await until(() => created)
      assert.deepEqual(created.selection, selection)
      assert.equal(created.format, 'json')
    })
    await scenario('invalid_query_keeps_mode_and_blocks_filtered_export', async ({ page, requests }) => {
      const before = requests.filter(r => r.path === '/api/questions/').length
      await page.getByText('语义', { exact: true }).click(); await idle(page)
      await page.getByText('语义查询需要 2–500 个字符', { exact: true }).first().waitFor()
      assert.equal(requests.filter(r => r.path === '/api/questions/').length, before)
      assert.deepEqual(await rows(page), [])
      const dialog = await exportDialog(page)
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
      await dialog.getByText('语义结果尚未就绪，请先完成搜索', { exact: true }).waitFor()
      assert.equal(requests.filter(r => r.path === '/api/exports/preview-count').length, 0)
    })
    await scenario('all_supported_filters_keep_semantic_mode', async ({ page, requests }) => {
      await startSearch(page)
      await openMoreFilters(page)
      await page.locator('.filter-bar').getByText('易', { exact: true }).click()
      await page.locator('.filter-bar').getByText('中', { exact: true }).click()
      await page.locator('.filter-bar').getByText('全部状态', { exact: true }).click()
      await page.getByRole('option', { name: '未知（待补全）', exact: true }).click()
      await page.locator('.filter-bar').getByText('选择标签', { exact: true }).click()
      await page.getByRole('option', { name: '集合标签', exact: true }).click()
      await page.keyboard.press('Escape'); await idle(page)
      const body = requests.filter(r => r.path === '/api/semantic-search/').at(-1).body
      assert.deepEqual(body.difficulty, [1, 3]); assert.deepEqual(body.tag_ids, [1])
      assert.equal(body.answer_status, 'unknown'); assert.equal(body.query, '自然语言意图')
      assert.equal(await page.getByPlaceholder('用自然语言描述题目...').count(), 1)
      assert.equal(requests.filter(r => r.path === '/api/questions/').length, 1)
    })
    await scenario('reload_replays_mode_query_and_page', async ({ page, requests }) => {
      await startSearch(page)
      await page.locator('.el-pager').getByText('2', { exact: true }).click()
      await until(async () => (await rows(page))[0] === 111)
      await page.reload(); await page.getByText('匹配题目 111', { exact: true }).waitFor()
      assert.equal(await page.getByPlaceholder('用自然语言描述题目...').inputValue(), '自然语言意图')
      assert.deepEqual(await rows(page), ids.slice(10, 20))
      assert.equal(requests.filter(r => r.path === '/api/questions/').length, 1)
    })
    await scenario('refresh_requeries_semantic_and_clamps_shrunk_page', async ({ page, requests, setIds }) => {
      await startSearch(page); await page.locator('.el-pager').getByText('3', { exact: true }).click()
      await until(async () => (await rows(page))[0] === 121)
      setIds([701, 702])
      await page.getByRole('button', { name: '刷新结果', exact: true }).click()
      await page.getByText('匹配题目 701', { exact: true }).waitFor()
      assert.deepEqual(await rows(page), [701, 702])
      assert.equal(requests.filter(r => r.path === '/api/questions/').length, 1)
      const dialog = await exportDialog(page)
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
      await until(() => requests.findLast(r => r.path === '/api/exports/preview-count'))
      assert.deepEqual(requests.findLast(r => r.path === '/api/exports/preview-count').body.question_ids, [701, 702])
    })
    await scenario('failed_and_empty_searches_cannot_export_previous_ids', async ({ page, requests, fail, setIds }) => {
      await startSearch(page); fail(true)
      await page.getByRole('button', { name: '刷新结果', exact: true }).click(); await idle(page)
      assert.deepEqual(await rows(page), [])
      let dialog = await exportDialog(page)
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
      await dialog.getByText('语义结果尚未就绪，请先完成搜索', { exact: true }).waitFor()
      await dialog.getByRole('button', { name: '关闭', exact: true }).click()
      fail(false); setIds([])
      await page.getByRole('button', { name: '刷新结果', exact: true }).click(); await idle(page)
      dialog = await exportDialog(page)
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
      await dialog.getByText('当前语义结果为空，请重新搜索', { exact: true }).waitFor()
      assert.equal(requests.filter(r => r.path === '/api/exports/preview-count').length, 0)
    })
    await scenario('page_selection_clears_and_select_all_updates_export', async ({ page, requests }) => {
      await startSearch(page)
      await page.getByText('全选', { exact: true }).click()
      const dialog = await exportDialog(page)
      await dialog.getByText('手动勾选', { exact: true }).click()
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
      await until(() => requests.findLast(r => r.path === '/api/exports/preview-count'))
      assert.deepEqual(requests.findLast(r => r.path === '/api/exports/preview-count').body.question_ids, ids.slice(0, 10))
      await dialog.getByRole('button', { name: '关闭', exact: true }).click()
      await page.locator('.el-pager').getByText('2', { exact: true }).click()
      await until(async () => (await rows(page))[0] === 111)
      assert.equal(await page.getByRole('checkbox', { name: '全选', exact: true }).isChecked(), false)
      await exportDialog(page)
      await dialog.getByText('手动勾选', { exact: true }).click()
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
      await dialog.getByText('请先勾选要导出的题目', { exact: true }).waitFor()
    })
    await scenario('closed_count_response_cannot_enable_new_dialog', async ({ page, hold, intercept }) => {
      let release
      intercept(async (route, record) => {
        if (record.path !== '/api/exports/preview-count') return false
        release = hold(route, { count: 23 }); return true
      })
      await startSearch(page); const dialog = await exportDialog(page)
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click(); await until(() => release)
      await dialog.getByRole('button', { name: '关闭', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      await exportDialog(page); await release()
      assert.equal(await dialog.getByRole('button', { name: '创建任务', exact: true }).isDisabled(), true)
      assert.equal(await dialog.locator('.export-count').count(), 0)
    })
    await scenario('pending_search_invalidates_previous_export_membership', async ({ page, requests, hold, intercept }) => {
      await startSearch(page)
      let release
      intercept(async (route, record) => {
        if (record.path !== '/api/semantic-search/') return false
        release = hold(route, semantic([801, 802])); return true
      })
      await page.getByRole('button', { name: '刷新结果', exact: true }).click(); await until(() => release)
      const dialog = await exportDialog(page)
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
      await dialog.getByText('语义结果尚未就绪，请先完成搜索', { exact: true }).waitFor()
      assert.equal(requests.filter(r => r.path === '/api/exports/preview-count').length, 0)
      await release(); await idle(page)
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
      await until(() => requests.some(r => r.path === '/api/exports/preview-count'))
      assert.deepEqual(requests.findLast(r => r.path === '/api/exports/preview-count').body.question_ids, [801, 802])
    })
    await scenario('subject_change_requeries_semantic_and_resets_page', async ({ page, requests }) => {
      await startSearch(page)
      await page.locator('.el-pager').getByText('2', { exact: true }).click()
      await until(async () => (await rows(page))[0] === 111)
      await page.getByText('测试科目', { exact: true }).click(); await idle(page)
      await until(() => requests.findLast(r => r.path === '/api/semantic-search/').body.subject_id === 1)
      assert.deepEqual(await rows(page), ids.slice(0, 10))
      assert.equal(requests.filter(r => r.path === '/api/questions/').length, 1)
      await page.reload(); await page.getByText('匹配题目 101', { exact: true }).waitFor()
      // Once the metadata tree arrives, replace the restored ID placeholder.
      await page.getByText('当前科目：测试科目（仅此科目，编号 1）', { exact: true }).waitFor()
      assert.equal(requests.findLast(r => r.path === '/api/semantic-search/').body.subject_id, 1)
    })
    await scenario('invalid_saved_query_and_other_account_cannot_restore_old_mode', async ({ page, requests }) => {
      await startSearch(page)
      await page.evaluate(() => {
        localStorage.setItem('auth_user', JSON.stringify({ id: 2, username: '另一账号', role: 'admin' }))
        sessionStorage.setItem('question-query:v1:2', JSON.stringify({ mode: 'semantic', filters: { difficulty: [true] }, page: 2, pageSize: 10 }))
      })
      await page.reload(); await page.getByText('匹配题目 1', { exact: true }).waitFor()
      assert.equal(await page.getByPlaceholder('搜索题目...').inputValue(), '')
      assert.equal(requests.filter(r => r.path === '/api/semantic-search/').length, 1)
      const dialog = await exportDialog(page)
      await dialog.getByText('当前筛选结果', { exact: true }).click()
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
      await until(() => requests.findLast(r => r.path === '/api/exports/preview-count'))
      assert.deepEqual(requests.findLast(r => r.path === '/api/exports/preview-count').body, { scope: 'filtered', filters: {} })
    })
    await scenario('unicode_query_length_matches_backend_character_limit', async ({ page, requests }) => {
      await page.getByText('语义', { exact: true }).click()
      const input = page.getByPlaceholder('用自然语言描述题目...')
      await input.fill('🙂'.repeat(500)); await input.press('Enter')
      await page.getByText('匹配题目 101', { exact: true }).waitFor(); await idle(page)
      assert.equal(requests.filter(r => r.path === '/api/semantic-search/').length, 1)
      await input.fill('🙂'); await input.press('Enter')
      await page.getByText('语义查询需要 2–500 个字符', { exact: true }).waitFor()
      assert.deepEqual(await rows(page), [])
      assert.equal(requests.filter(r => r.path === '/api/semantic-search/').length, 1)
    })
  } finally { await browser.close(); await vite.close() }
})