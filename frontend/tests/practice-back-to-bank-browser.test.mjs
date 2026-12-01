import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'

/**
 * 练习页 → 题库主体 的返回入口。
 *
 * 缺陷原样：练习页是二级页面，可从顶部「🧠 练习」进入，但页内没有任何回到
 * 题目管理的入口——练完点「返回」只回到练习首页，仍出不去。这里钉三件事：
 *   1) 进入页看得到「← 返回题库」，点它真的落到 /questions 并渲染题目管理；
 *   2) 练习进行中同屏只有一个返回控件（「← 退出练习」），顶部条让位，避免错位与互相顶替；
 *   3) 退出练习后立刻能看到「← 返回题库」，所以从练习到题库始终有出路。
 *
 * 会话在服务端，退出练习不会丢进度，回来仍能从历史继续——所以这条路径是安全的。
 */
const progress = () => ({total_questions: 3, answered_count: 0, correct_count: 0,
  accuracy: 0, is_completed: false, skipped_count: 0})
const question = id => ({id, type: 3, difficulty: 3, content: `返回按钮判断题 ${id}`,
  options: null, images: [], subject_name: '返回测试'})

test('practice page always offers a way back to the question bank', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
  // 文件内第一次导航要现编译该路由的模块链，CI 冷启动会超过用例自己的默认超时；
  // 先热身一次，把编译成本挡在断言之外（热身失败不影响用例）。
  const warm = await browser.newContext()
  try {
    await (await warm.newPage()).goto(origin + '/practice', {waitUntil: 'load', timeout: 60000})
  } catch { /* 只为触发模块编译 */ } finally { await warm.close() }
  const scenario = async (name, run) => t.test(name, async () => {
    const context = await browser.newContext({viewport: {width: 1500, height: 1000}})
    const page = await context.newPage()
    page.setDefaultTimeout(4000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'isolated-practice-back')
      localStorage.setItem('auth_user', JSON.stringify({id: 1, username: 'tester', role: 'admin'}))
    })
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    const session = {id: 21, mode: 'sequential', ...progress(), started_at: '2026-01-01',
      completed_at: null}
    const reply = (route, data, status = 200, msg = 'ok') => route.fulfill({status,
      contentType: 'application/json', body: JSON.stringify({code: status === 200 ? 0 : status, msg, data})})
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname === '/api/practice/start') {
        return reply(route, {session, current_question: question(41)})
      }
      if (url.pathname === '/api/practice/session/21/next') {
        return reply(route, {completed: false, session: progress(), current_question: question(41)})
      }
      if (url.pathname === '/api/practice/sessions') return reply(route, {items: [], total: 0, page: 1, page_size: 10})
      if (url.pathname === '/api/practice/stats') return reply(route,
        {total_sessions: 0, total_answers: 0, total_correct: 0, overall_accuracy: 0, wrong_count: 0})
      if (url.pathname === '/api/questions/') return reply(route,
        {items: [], total: 0, page: 1, page_size: 10})
      if (url.pathname === '/api/subjects/tree') return reply(route, [])
      return reply(route, [])
    })
    try {
      await run({page, origin})
      assert.deepEqual(errors, [])
    } finally { await context.close() }
  })
  try {
    await scenario('entry screen shows the back button and it lands on the question bank',
      async ({page, origin}) => {
        await page.goto(origin + '/practice')
        const back = page.getByRole('button', {name: '← 返回题库', exact: true})
        await back.waitFor()
        assert.equal(await back.isVisible(), true)
        await back.click()
        await page.waitForURL('**/questions')
        await page.locator('.question-manage').waitFor()
        assert.match(page.url(), /\/questions$/)
      })

    await scenario('during a session the exit button is the single back control, and it leads to the bank entry',
      async ({page, origin}) => {
        await page.goto(origin + '/practice')
        await page.getByRole('button', {name: '开始练习', exact: true}).click()
        await page.getByText('返回按钮判断题 41', {exact: true}).waitFor()
        // 同屏只留一个返回控件：练习中由「← 退出练习」负责，顶部条必须让位
        assert.equal(await page.getByRole('button', {name: '← 返回题库', exact: true}).count(), 0)
        await page.getByRole('button', {name: '← 退出练习', exact: true}).click()
        const back = page.getByRole('button', {name: '← 返回题库', exact: true})
        await back.waitFor()
        await back.click()
        await page.waitForURL('**/questions')
        await page.locator('.question-manage').waitFor()
      })
  } finally {
    await browser.close()
    await vite.close()
  }
})
