import assert from 'node:assert/strict'
import { openMoreFilters } from './headerActions.mjs'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'

/**
 * 收藏夹联动：列表按收藏夹筛选、组卷预填、练习按收藏夹开局。
 * 三个入口都靠 favorite_folder_id / favorite_folder_ids 传递，断言请求参数而不是只看页面。
 */
const folder = { id: 9, name: '试卷夹', note: '', sort: 0, items_count: 2,
  created_at: '2026-11-14T10:00:00', updated_at: '2026-11-14T10:00:00' }
const questions = [947, 3843].map((id, index) => ({
  id, type: index === 0 ? 4 : 1, difficulty: 3, content: '收藏预填题 ' + id,
  options: index === 0 ? null : ['A. 1', 'B. 2'], images: null,
  answer_status: 'confirmed', subject_name: '数学', tag_names: [],
}))
const items = questions.map((question, index) => ({
  id: 100 + index, folder_id: folder.id, question_id: question.id, note: null, sort: index + 1,
  created_at: '2026-11-14T10:00:00', ...question,
}))

test('favorites drive the list filter, compose prefill and practice start', async t => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port

  const scenario = async (name, run) => t.test(name, async () => {
    const context = await browser.newContext({ viewport: { width: 1500, height: 950 } })
    const page = await context.newPage()
    page.setDefaultTimeout(7000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'favorites-filter-test')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'admin', role: 'admin' }))
    })
    const errors = []
    const calls = []
    page.on('pageerror', error => errors.push(error.message))
    const reply = (route, data) => route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ code: 0, msg: 'ok', data }) })
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      calls.push(url.pathname + (url.search ? url.search : ''))
      if (url.pathname === '/api/subjects/tree') return reply(route, [])
      if (url.pathname === '/api/tags') return reply(route, [])
      if (url.pathname === '/api/favorites/folders') return reply(route, [folder])
      if (url.pathname === '/api/favorites/status') return reply(route, [])
      if (url.pathname === '/api/favorites/folders/9/items') return reply(route, {
        items, total: items.length, page: 1, page_size: 100 })
      if (url.pathname === '/api/questions/') {
        const filtered = url.searchParams.get('favorite_folder_id') === '9'
        const rows = filtered ? [questions[0]] : questions
        return reply(route, { items: rows, total: rows.length, page: 1, page_size: 50 })
      }
      if (url.pathname === '/api/practice/stats') return reply(route, { total_sessions: 0, total_answers: 0,
        total_correct: 0, overall_accuracy: 0, wrong_count: 0, avg_session_accuracy: 0, last_practice_at: null })
      if (url.pathname === '/api/practice/sessions') return reply(route, { items: [], total: 0, page: 1, page_size: 10 })
      if (url.pathname === '/api/practice/session/1/next') return reply(route, {
        completed: false,
        session: { id: 1, total_questions: 2, answered_count: 0, correct_count: 0, accuracy: 0 },
        current_question: { ...questions[0], answer: 'A', explanation: '', tags: [] },
      })
      if (url.pathname === '/api/practice/start') {
        const body = route.request().postDataJSON()
        assert.deepEqual(body.filters.favorite_folder_ids, [9], '练习请求必须带收藏夹筛选')
        return reply(route, { session: { id: 1, mode: 'random', total_questions: 2, answered_count: 0,
          correct_count: 0, accuracy: 0, is_completed: false, started_at: '2026-11-14T10:00:00' },
          current_question: { ...questions[0], answer: 'A', explanation: '', tags: [] } })
      }
      return reply(route, [])
    })
    try {
      await run({ page, origin, calls })
      assert.deepEqual(errors, [])
    } finally { await context.close() }
  })

  try {
    await scenario('the list sends the favorite folder filter and narrows the rows', async ({ page, origin, calls }) => {
      await page.goto(origin + '/questions')
      await page.locator('.el-table__row').first().waitFor()
      assert.equal(await page.locator('.el-table__row').count(), 2)
      await openMoreFilters(page)
      await page.getByTestId('favorite-filter').click()
      await page.getByRole('option', { name: /试卷夹/ }).click()
      await page.waitForFunction(() => document.querySelectorAll('.el-table__row').length === 1)
      assert.ok(calls.some(call => call.includes('favorite_folder_id=9')), '列表请求必须带收藏夹参数')
    })

    await scenario('compose prefills the folder questions into a new paper', async ({ page, origin }) => {
      await page.goto(origin + '/papers/new?favorite_folder_id=9')
      await page.locator('.qcard').first().waitFor()
      await page.waitForFunction(() => /题数\s*2/.test(document.querySelector('.compose-bar')?.innerText || ''))
      assert.match(await page.locator('.compose-bar').innerText(), /题数\s*2/)
      assert.match(await page.locator('.compose-bar').innerText(), /总分\s*7/)
    })

    await scenario('practice starts a session from the folder', async ({ page, origin, calls }) => {
      await page.goto(origin + '/practice?favorite_folder_id=9')
      await page.locator('.q-content').waitFor()
      assert.ok((await page.locator('.app-content').innerText()).includes('0 / 2'), '练习会话应为 0 / 2')
      assert.match(await page.locator('.app-content').innerText(), /收藏预填题 947/)
    })
  } finally {
    await browser.close()
    await vite.close()
  }
})