import assert from 'node:assert/strict'
import { openMoreFilters } from './headerActions.mjs'
import { mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const reply = (route, data, status = 200) => route.fulfill({ status, contentType: 'application/json',
  body: JSON.stringify({ code: status === 200 ? 0 : status, msg: status === 200 ? '成功' : '写入回滚', data }) })
async function setup(run) {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(5000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'metadata-test')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'admin', role: 'admin' }))
    })
    const state = { tags: [{ id: 1, name: '旧标签', created_at: '' }], count: 1, subject: '数学', treeReads: 0, listReads: 0, queries: [] }
    let handler = async () => false
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (await handler(route, url)) return
      if (url.pathname === '/api/subjects/tree') {
        state.treeReads++
        return reply(route, [{ id: 1, name: state.subject, parent_id: null, sort: 0, children: [], question_count: state.count }])
      }
      if (url.pathname === '/api/tags/') return reply(route, state.tags)
      if (url.pathname === '/api/papers/') return reply(route, { items: [], total: 0, page: 1, page_size: 10 })
      if (url.pathname === '/api/subjects/') return reply(route, [{ id: 1, name: state.subject }])
      if (url.pathname === '/api/questions/' && route.request().method() === 'GET') {
        state.listReads++; state.queries.push(url.searchParams.get('tag_id'))
        return reply(route, { items: [{ id: 1, type: 3, content: '元数据测试题', difficulty: 3,
          subject_id: 1, answer_status: 'confirmed', tag_names: state.tags.map(t => t.name) }], total: 1, page: 1, page_size: 10 })
      }
      return reply(route, {})
    })
    await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`)
    await page.getByText('元数据测试题', { exact: true }).waitFor()
    await page.locator('.subject-tree').getByText('数学', { exact: false }).waitFor()
    await run({ page, state, intercept: fn => { handler = fn } })
    assert.deepEqual(errors, [])
  } finally { await browser.close(); await vite.close() }
}

async function mutate(page, module, method, args) {
  await page.evaluate(async ({ module, method, args }) => {
    const api = await import(`/src/api/${module}.ts`)
    try { await api[method](...args) } catch { /* inspect the visible failure state */ }
  }, { module, method, args })
}

test('ENG01 tag rename refreshes the visible list and filter options', () => setup(async ctx => {
  ctx.intercept(async (route, url) => {
    if (url.pathname !== '/api/tags/1') return false
    ctx.state.tags[0].name = '新标签'
    await reply(route, ctx.state.tags[0]); return true
  })
  await mutate(ctx.page, 'tags', 'updateTag', [1, { name: '新标签' }])
  await ctx.page.locator('.el-table__body').getByText('新标签', { exact: true }).waitFor()
  await openMoreFilters(ctx.page)
  await ctx.page.locator('.filter-bar').getByText('选择标签', { exact: true }).click()
  await ctx.page.getByRole('option', { name: '新标签', exact: true }).waitFor()
  if (process.env.METADATA_SCREENSHOTS) {
    mkdirSync(process.env.METADATA_SCREENSHOTS, { recursive: true })
    await ctx.page.screenshot({ path: path.join(process.env.METADATA_SCREENSHOTS, 'tag-refresh.png') })
  }
}))

test('ENG01 deleted active tag is removed from list and export filters', () => setup(async ctx => {
  await openMoreFilters(ctx.page)
  await ctx.page.locator('.filter-bar').getByText('选择标签', { exact: true }).click()
  await ctx.page.getByRole('option', { name: '旧标签', exact: true }).click()
  await ctx.page.keyboard.press('Escape')
  await ctx.page.waitForFunction(async () => (await import('/src/stores/app.ts')).useAppStore().filterTagIds.includes(1))
  ctx.intercept(async (route, url) => {
    if (url.pathname !== '/api/tags/1') return false
    ctx.state.tags = []
    await reply(route, null); return true
  })
  await mutate(ctx.page, 'tags', 'deleteTag', [1])
  await ctx.page.waitForFunction(async () => {
    const { useAppStore } = await import('/src/stores/app.ts')
    return useAppStore().filterTagIds.length === 0
  })
  assert.equal(ctx.state.queries.at(-1), null)
  await ctx.page.getByText('旧标签', { exact: true }).waitFor({ state: 'hidden' })
}))

test('ENG01 failed metadata write publishes no success refresh', () => setup(async ctx => {
  const before = ctx.state.listReads
  ctx.intercept(async (route, url) => {
    if (url.pathname !== '/api/tags/1') return false
    await reply(route, null, 500); return true
  })
  await mutate(ctx.page, 'tags', 'updateTag', [1, { name: '失败' }])
  await ctx.page.getByText('写入回滚', { exact: true }).waitFor()
  assert.equal(ctx.state.listReads, before)
  assert.equal(await ctx.page.locator('.el-table__body').getByText('旧标签', { exact: true }).count(), 1)
}))

test('ENG01 subject writes refresh the sidebar and selected subject title', () => setup(async ctx => {
  await ctx.page.locator('.subject-tree').getByText('数学', { exact: false }).click()
  ctx.intercept(async (route, url) => {
    if (url.pathname !== '/api/subjects/1') return false
    ctx.state.subject = '新数学'
    await reply(route, { id: 1, name: ctx.state.subject }); return true
  })
  await mutate(ctx.page, 'subjects', 'updateSubject', [1, { name: '新数学' }])
  await ctx.page.locator('.subject-tree').getByText('新数学', { exact: false }).waitFor()
  assert.equal(await ctx.page.evaluate(async () => (await import('/src/stores/app.ts')).useAppStore().currentSubjectName), '新数学')
}))

for (const method of ['createQuestion', 'deleteQuestion', 'batchDeleteQuestions']) {
  test(`ENG01 ${method} refreshes the sidebar count`, () => setup(async ctx => {
    ctx.intercept(async (route, url) => {
      if (!url.pathname.startsWith('/api/questions/') || route.request().method() === 'GET') return false
      ctx.state.count = 2
      await reply(route, {}); return true
    })
    await mutate(ctx.page, 'questions', method, method === 'createQuestion' ? [{ type: 3, content: '新增', answer: true, subject_id: 1 }] : method === 'deleteQuestion' ? [1] : [[1]])
    await ctx.page.locator('.subject-count').getByText('(2)', { exact: true }).waitFor()
  }))
}

test('ENG01 a delayed sidebar read cannot replace newer metadata', () => setup(async ctx => {
  let release, arrived
  const started = new Promise(resolve => { arrived = resolve })
  let reads = 0
  ctx.intercept(async (route, url) => {
    if (url.pathname === '/api/subjects/1') { await reply(route, {}); return true }
    if (url.pathname !== '/api/subjects/tree') return false
    if (++reads > 1) return false
    await new Promise(resolve => {
      release = async () => {
        await reply(route, [{ id: 1, name: '迟到旧科目', question_count: 99, children: [] }])
        resolve()
      }
      arrived()
    })
    return true
  })
  await mutate(ctx.page, 'subjects', 'updateSubject', [1, { name: '中间值' }])
  await started
  ctx.state.subject = '最新科目'
  await mutate(ctx.page, 'subjects', 'updateSubject', [1, { name: '最新科目' }])
  await ctx.page.locator('.subject-tree').getByText('最新科目', { exact: false }).waitFor()
  await release()
  await ctx.page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  assert.equal(await ctx.page.getByText('迟到旧科目', { exact: false }).count(), 0)
}))

test('ENG01 old-session write success does not refresh the new session', () => setup(async ctx => {
  let release, arrived
  const started = new Promise(resolve => { arrived = resolve })
  ctx.intercept(async (route, url) => {
    if (url.pathname !== '/api/tags/1') return false
    await new Promise(resolve => {
      release = async () => { await reply(route, {}); resolve() }
      arrived()
    })
    return true
  })
  const before = ctx.state.listReads
  const pending = mutate(ctx.page, 'tags', 'updateTag', [1, { name: '旧请求' }])
  await started
  await ctx.page.evaluate(() => localStorage.setItem('auth_session', 'new-session'))
  await release(); await pending
  assert.equal(ctx.state.listReads, before)
}))

test('ENG01 deleting a tag off the question page cleans shared and saved filters', () => setup(async ctx => {
  await openMoreFilters(ctx.page)
  await ctx.page.locator('.filter-bar').getByText('选择标签', { exact: true }).click()
  await ctx.page.getByRole('option', { name: '旧标签', exact: true }).click()
  await ctx.page.keyboard.press('Escape')
  await ctx.page.waitForFunction(async () => (await import('/src/stores/app.ts')).useAppStore().filterTagIds.includes(1))
  await ctx.page.evaluate(async () => (await import('/src/router/index.ts')).default.push('/papers'))
  await ctx.page.locator('.question-manage').waitFor({ state: 'detached' })
  ctx.intercept(async (route, url) => {
    if (url.pathname !== '/api/tags/1') return false
    ctx.state.tags = []; await reply(route, null); return true
  })
  await mutate(ctx.page, 'tags', 'deleteTag', [1])
  const snapshot = await ctx.page.evaluate(async () => {
    const store = (await import('/src/stores/app.ts')).useAppStore()
    const query = (await import('/src/utils/questionQueryStorage.ts')).readQuestionQuery(1)
    return { shared: store.filterTagIds, saved: query?.filters.tag_ids || [] }
  })
  assert.deepEqual(snapshot, { shared: [], saved: [] })
  await ctx.page.evaluate(async () => (await import('/src/router/index.ts')).default.push('/questions'))
  await ctx.page.getByText('元数据测试题', { exact: true }).waitFor()
  assert.equal(ctx.state.queries.at(-1), null)
}))