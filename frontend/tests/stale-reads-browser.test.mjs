import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { mkdirSync, realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const screenshots = process.env.UI04_SCREENSHOTS
const question = (id, content) => ({ id, content, type: 1, difficulty: 3,
  subject_id: 1, options: ['甲', '乙'], answer: 'A', explanation: '', images: [], tags: [],
  created_at: '', updated_at: '' })
const listing = rows => ({ items: rows, total: rows.length, page: 1, page_size: 10 })
const reply = (route, data, status = 200) => route.fulfill({ status, contentType: 'application/json',
  body: JSON.stringify({ code: status === 200 ? 0 : status, msg: status === 200 ? 'ok' : '测试读取失败', data }) })

function heldReply(route, data, status = 200) {
  let release
  const gate = new Promise(resolve => { release = resolve })
  const done = gate.then(async () => {
    // A superseded request may already be cancelled by the browser.
    try { await reply(route, data, status) } catch (error) {
      if (!/closed|disposed|Invalid InterceptionId|already handled|Target page|Response has been disposed/i.test(String(error))) throw error
    }
  })
  return { done, release: async () => { release(); await done } }
}
async function settle(page) {
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
}
async function until(check) {
  const deadline = Date.now() + 5000
  while (!await check()) {
    assert.ok(Date.now() < deadline, 'expected UI/request state did not appear')
    await new Promise(resolve => setTimeout(resolve, 20))
  }
}
async function capture(page, name) {
  if (!screenshots) return
  mkdirSync(screenshots, { recursive: true })
  await page.evaluate(async () => {
    const finite = document.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity)
    await Promise.all(finite.map(a => a.finished.catch(() => {})))
  })
  await page.screenshot({ path: path.join(screenshots, name + '.png') })
}

test('latest reads own the question list and edit form', async t => {
  const vite = await createServer({ root: frontend, server: { host: '127.0.0.1', port: 0,
    fs: { allow: [frontend, realpathSync(path.join(frontend, 'node_modules'))] } } })
  await vite.listen()
  const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
  const browser = await chromium.launch({ headless: true })
  const scenario = (name, run, options = {}) => t.test(name, { skip: Boolean(process.env.UI04_CASE)
    && !new RegExp(process.env.UI04_CASE).test(name) }, async () => {
    const context = await browser.newContext({ viewport: { width: 1440, height: 960 } })
    const page = await context.newPage()
    page.setDefaultTimeout(5000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'owned-read-order-fixture')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: '读取顺序测试', role: 'admin' }))
    })
    const held = []
    let initialTags
    let intercept = async () => false
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (options.delayInitialTags && url.pathname === '/api/tags/' && !initialTags) {
        initialTags = heldReply(route, [])
        held.push(initialTags)
        return
      }
      if (await intercept(route, url)) return
      let data = []
      if (url.pathname === '/api/questions/') data = listing([question(1, '第一题'), question(2, '第二题')])
      if (/\/questions\/\d+$/.test(url.pathname)) data = question(Number(url.pathname.split('/').at(-1)), '默认题干')
      if (url.pathname === '/api/subjects/') data = [{ id: 1, name: '测试科目', parent_id: null, sort: 0 }]
      await reply(route, data)
    })
    const hold = (route, data, status) => { const response = heldReply(route, data, status); held.push(response); return response }
    try {
      await page.goto(origin + '/questions')
      if (!options.delayInitialTags) await page.getByText('第一题', { exact: true }).waitFor()
      const search = async text => {
        await page.getByPlaceholder('搜索题目...').fill(text)
        await page.getByPlaceholder('搜索题目...').press('Enter')
      }
      await run({ page, search, hold, initialTags: () => initialTags, intercept: fn => { intercept = fn } })
    } finally {
      for (const response of held) await response.release()
      await context.close()
    }
  })
  try {
    await scenario('older_list_response_cannot_replace_new_filter_results', async ({ page, search, hold, intercept }) => {
      let old
      intercept(async (route, url) => {
        if (url.pathname !== '/api/questions/') return false
        if (url.searchParams.get('keyword') === '旧筛选') { old = hold(route, listing([question(11, '旧筛选结果')])); return true }
        if (url.searchParams.get('keyword') === '新筛选') { await reply(route, listing([question(22, '新筛选结果')])); return true }
        return false
      })
      await search('旧筛选')
      await until(() => old)
      await search('新筛选')
      await page.getByText('新筛选结果', { exact: true }).waitFor()
      await old.release()
      await settle(page)
      assert.equal(await page.getByText('新筛选结果', { exact: true }).count(), 1)
      assert.equal(await page.getByText('旧筛选结果', { exact: true }).count(), 0)
      await until(async () => await page.locator('.question-table-wrap .el-loading-mask:visible').count() === 0)
      await capture(page, 'latest-list')
    })
    await scenario('closed_edit_response_cannot_overwrite_reopened_question', async ({ page, hold, intercept }) => {
      let old, saved
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1') { old = hold(route, question(1, '过期的第一题')); return true }
        if (url.pathname === '/api/questions/2') {
          if (route.request().method() === 'PUT') saved = route.request().postDataJSON()
          await reply(route, question(2, '当前的第二题')); return true
        }
        return false
      })
      await page.locator('.el-table__row').filter({ hasText: '第一题' }).getByRole('button', { name: '编辑', exact: true }).click()
      await until(() => old)
      const dialog = page.getByRole('dialog', { name: '编辑题目', exact: true })
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      await page.locator('.el-table__row').filter({ hasText: '第二题' }).getByRole('button', { name: '编辑', exact: true }).click()
      const content = dialog.getByPlaceholder('输入题目内容。图片用 {{img:0}}、{{img:1}} 引用')
      await until(async () => await content.inputValue() === '当前的第二题')
      await old.release()
      await settle(page)
      assert.equal(await content.inputValue(), '当前的第二题')
      await capture(page, 'reopened-edit')
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await until(() => saved)
      assert.equal(saved.content, '当前的第二题')
    })
    await scenario('old_completion_keeps_new_loading_and_export_filter_snapshot', async ({ page, search, hold, intercept }) => {
      let old, latest, selection
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/' && url.searchParams.get('keyword') === '旧等待') {
          old = hold(route, listing([question(11, '旧等待结果')])); return true
        }
        if (url.pathname === '/api/questions/' && url.searchParams.get('keyword') === '最新等待') {
          latest = hold(route, listing([question(22, '最新等待结果')])); return true
        }
        if (url.pathname === '/api/exports/preview-count') {
          selection = route.request().postDataJSON(); await reply(route, { count: 1 }); return true
        }
        return false
      })
      await search('旧等待'); await until(() => old)
      await search('最新等待'); await until(() => latest)
      await old.release(); await settle(page)
      assert.ok(await page.locator('.question-table-wrap .el-loading-mask:visible').count() > 0)
      await page.getByRole('button', { name: '导出', exact: true }).click()
      const dialog = page.getByRole('dialog', { name: '导出题目', exact: true })
      await dialog.getByText('当前筛选结果', { exact: true }).click()
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
      await until(() => selection)
      assert.deepEqual(selection, { scope: 'filtered', filters: { keyword: '最新等待' } })
      await dialog.getByRole('button', { name: '关闭', exact: true }).click()
      await latest.release()
      await page.getByText('最新等待结果', { exact: true }).waitFor()
      await until(async () => await page.locator('.question-table-wrap .el-loading-mask:visible').count() === 0)
      assert.equal(await page.locator('.el-message--error:visible').count(), 0)
    })
    await scenario('keyword_and_semantic_reads_replace_each_other', async ({ page, search, hold, intercept }) => {
      let semantic, keyword
      intercept(async (route, url) => {
        if (url.pathname === '/api/semantic-search/') {
          if (!semantic) { semantic = hold(route, [{ question_id: 33, content: '旧语义结果', type: 1, difficulty: 3, score: 0.9 }]); return true }
          await reply(route, [{ question_id: 44, content: '当前语义结果', type: 1, difficulty: 3, score: 0.9 }]); return true
        }
        if (url.pathname === '/api/questions/' && url.searchParams.get('keyword') === '关键词等待') {
          keyword = hold(route, listing([question(55, '旧关键词结果')])); return true
        }
        if (url.pathname === '/api/questions/' && url.searchParams.get('keyword') === '语义等待') {
          await reply(route, listing([question(22, '当前关键词结果')])); return true
        }
        return false
      })
      await page.getByText('语义', { exact: true }).click()
      await page.getByPlaceholder('用自然语言描述题目...').fill('语义等待')
      await page.getByPlaceholder('用自然语言描述题目...').press('Enter')
      await until(() => semantic)
      await page.getByText('关键词', { exact: true }).click()
      await page.getByText('当前关键词结果', { exact: true }).waitFor()
      await semantic.release(); await settle(page)
      assert.equal(await page.getByText('旧语义结果', { exact: true }).count(), 0)
      await search('关键词等待'); await until(() => keyword)
      await page.getByText('语义', { exact: true }).click()
      await page.getByText('当前语义结果', { exact: true }).waitFor()
      await keyword.release(); await settle(page)
      assert.equal(await page.getByText('当前语义结果', { exact: true }).count(), 1)
      assert.equal(await page.getByText('旧关键词结果', { exact: true }).count(), 0)
      assert.equal(await page.locator('.el-message--error:visible').count(), 0)
    })
    await scenario('loading_edit_is_not_saveable_and_close_does_not_pollute_new_form', async ({ page, hold, intercept }) => {
      let old, updates = 0
      intercept(async (route, url) => {
        if (route.request().method() === 'PUT') updates++
        if (url.pathname === '/api/questions/1') { old = hold(route, question(1, '迟到旧题')); return true }
        return false
      })
      await page.locator('.el-table__row').filter({ hasText: '第一题' }).getByRole('button', { name: '编辑', exact: true }).click()
      await until(() => old)
      const edit = page.getByRole('dialog', { name: '编辑题目', exact: true })
      assert.equal(await edit.getByRole('button', { name: '保存', exact: true }).isDisabled(), true)
      await capture(page, 'loading-edit')
      await edit.getByRole('button', { name: '取消', exact: true }).click()
      await edit.waitFor({ state: 'hidden' })
      await page.getByRole('button', { name: '新建题目', exact: true }).click()
      const create = page.getByRole('dialog', { name: '新建题目', exact: true })
      const content = create.getByPlaceholder('输入题目内容。图片用 {{img:0}}、{{img:1}} 引用')
      await until(async () => await create.getByRole('button', { name: '创建', exact: true }).isEnabled())
      await content.fill('新建草稿保持原样')
      await old.release(); await settle(page)
      assert.equal(await content.inputValue(), '新建草稿保持原样')
      assert.equal(updates, 0)
      assert.equal(await page.locator('.el-message--error:visible').count(), 0)
    })
    await scenario('failed_current_edit_stays_empty_and_not_saveable', async ({ page, intercept }) => {
      intercept(async (route, url) => {
        if (url.pathname !== '/api/questions/1') return false
        await reply(route, null, 500); return true
      })
      await page.locator('.el-table__row').filter({ hasText: '第一题' }).getByRole('button', { name: '编辑', exact: true }).click()
      await page.getByText('测试读取失败', { exact: true }).waitFor()
      const edit = page.getByRole('dialog', { name: '编辑题目', exact: true })
      assert.equal(await edit.getByRole('button', { name: '保存', exact: true }).isDisabled(), true)
      assert.equal(await edit.getByPlaceholder('输入题目内容。图片用 {{img:0}}、{{img:1}} 引用').inputValue(), '')
      await until(async () => await edit.locator('.el-loading-mask:visible').count() === 0)
    })
    await scenario('current_list_failure_reports_error_and_clears_old_results', async ({ page, search, intercept }) => {
      intercept(async (route, url) => {
        if (url.pathname !== '/api/questions/' || !url.searchParams.get('keyword')) return false
        await reply(route, null, 500); return true
      })
      await search('失败筛选')
      await page.getByText('测试读取失败', { exact: true }).waitFor()
      await until(async () => await page.locator('.question-table-wrap .el-loading-mask:visible').count() === 0)
      assert.equal(await page.getByText('第一题', { exact: true }).count(), 0)
      assert.equal(await page.locator('.question-table-wrap .el-table__row').count(), 0)
      await page.getByText('共 0 条', { exact: true }).waitFor()
    })
    await scenario('leaving_the_list_invalidates_its_pending_export_context_write', async ({ page, search, hold, intercept }) => {
      let old, selection
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/' && url.searchParams.get('keyword') === '离开前筛选') {
          if (!old) old = hold(route, listing([question(66, '离开前旧结果')]))
          else await reply(route, listing([question(67, '重开后的当前结果')]))
          return true
        }
        if (url.pathname === '/api/exports/preview-count') {
          selection = route.request().postDataJSON(); await reply(route, { count: 2 }); return true
        }
        return false
      })
      await search('离开前筛选'); await until(() => old)
      await page.getByRole('link', { name: '练习', exact: true }).click()
      await page.waitForURL('**/practice')
      await page.goBack()
      // UI-08 restores the query, but only the reopened view's fresh read may publish.
      await page.getByText('重开后的当前结果', { exact: true }).waitFor()
      await old.release(); await settle(page)
      await page.getByRole('button', { name: '导出', exact: true }).click()
      const dialog = page.getByRole('dialog', { name: '导出题目', exact: true })
      await dialog.getByText('当前筛选结果', { exact: true }).click()
      await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
      await until(() => selection)
      assert.deepEqual(selection, { scope: 'filtered', filters: { keyword: '离开前筛选' } })
      assert.equal(await page.getByText('离开前旧结果', { exact: true }).count(), 0)
      assert.equal(await page.locator('.el-message--error:visible').count(), 0)
    })
    await scenario('late_initial_tags_do_not_replace_user_semantic_search', async ({ page, initialTags, intercept }) => {
      await until(initialTags)
      intercept(async (route, url) => {
        if (url.pathname !== '/api/semantic-search/') return false
        await reply(route, [{ question_id: 77, content: '用户先发的语义结果', type: 1, difficulty: 3, score: 0.9 }]); return true
      })
      await page.getByText('语义', { exact: true }).click()
      await page.getByPlaceholder('用自然语言描述题目...').fill('用户语义搜索')
      await page.getByPlaceholder('用自然语言描述题目...').press('Enter')
      await page.getByText('用户先发的语义结果', { exact: true }).waitFor()
      await initialTags().release(); await settle(page)
      assert.equal(await page.getByText('用户先发的语义结果', { exact: true }).count(), 1)
      assert.equal(await page.getByText('第一题', { exact: true }).count(), 0)
      await capture(page, 'late-initial-tags')
    }, { delayInitialTags: true })
  } finally { await browser.close(); await vite.close() }
})
