import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import { chromium } from 'playwright'
import { createServer } from 'vite'

test('BIZ02 practice retries preserve the original submission', async t => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
  const scenario = async (name, kind, failure, reloadRace = false) => t.test(name, async () => {
    const context = await browser.newContext({ viewport: { width: 1500, height: 1000 } })
    const page = await context.newPage()
    page.setDefaultTimeout(6000)
    const requests = []
    const errors = []
    let releaseSecond = () => {}
    let markSecond = () => {}
    const secondGate = new Promise(resolve => { releaseSecond = resolve })
    const secondArrived = new Promise(resolve => { markSecond = resolve })
    page.on('pageerror', error => errors.push(error.message))
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'isolated-practice-retry')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'tester', role: 'admin' }))
    })
    const question = { id: 11, type: kind, content: '重试验证：保留本次答案', difficulty: 3,
      options: kind <= 2 ? ['A. 甲', 'B. 乙', 'C. 丙'] : null, images: [], subject_name: '测试科目' }
    const progress = { total_questions: 1, answered_count: 0, correct_count: 0, accuracy: 0,
      is_completed: false, skipped_count: 0 }
    const reply = (route, data, status = 200, msg = 'ok') => route.fulfill({status,
      contentType: 'application/json', body: JSON.stringify({code: status === 200 ? 0 : status, msg, data})})
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname === '/api/practice/start') return reply(route,
        {session: {id: 8, mode: 'sequential', ...progress}, current_question: question})
      if (url.pathname === '/api/practice/session/8/next') return reply(route,
        {completed: false, current_question: question, session: progress})
      if (url.pathname === '/api/practice/session/8/answer') {
        const payload = route.request().postDataJSON()
        requests.push(payload)
        if (requests.length === 1) {
          if (failure === 'network') return route.abort('failed')
          return reply(route, null, failure, failure === 503 ? '练习正在处理，请重试' : '该题不可用，请重新加载')
        }
        if (reloadRace) { markSecond(); await secondGate }
        return reply(route, {is_correct: true, correct_answer: payload.answer, user_answer: payload.answer,
          explanation: '', images: [], session: {...progress, answered_count: 1, correct_count: 1,
            accuracy: 100, is_completed: true}})
      }
      if (url.pathname === '/api/practice/sessions') return reply(route, {items: [], total: 0, page: 1, page_size: 10})
      if (url.pathname === '/api/practice/stats') return reply(route, {})
      if (url.pathname === '/api/questions/') return reply(route, {items: [], total: 0, page: 1, page_size: 10})
      return reply(route, [])
    })
    try {
      await page.goto(origin + '/practice')
      await page.getByRole('button', {name: '开始练习', exact: true}).click()
      await page.getByText(question.content, {exact: true}).waitFor()
      if (kind === 3) await page.getByRole('button', {name: '✗ 错误', exact: true}).click()
      else if (kind <= 2) {
        await page.locator('.option-item').nth(0).click()
        if (kind === 2) await page.locator('.option-item').nth(2).click()
      } else await page.getByRole('textbox').fill('保留原答案 $x^2$')
      await page.getByRole('button', {name: '提交答案', exact: true}).click()
      if (failure === 400) {
        await page.getByRole('button', {name: '提交答案', exact: true}).waitFor()
        await page.getByRole('button', {name: '✓ 正确', exact: true}).click()
      } else {
        await page.getByText('上次提交结果尚未确认，请重试提交。', {exact: true}).waitFor()
        if (kind === 3) assert.ok(await page.getByRole('button', {name: '✓ 正确', exact: true}).isDisabled())
        else if (kind <= 2) {
          await page.locator('.option-item').nth(1).click()
          assert.equal(await page.locator('.option-item.selected').count(), kind)
        } else assert.ok(await page.getByRole('textbox').isDisabled())
        if (process.env.PRACTICE_RETRY_SCREENSHOTS && kind === 3 && failure === 'network') {
          mkdirSync(process.env.PRACTICE_RETRY_SCREENSHOTS, {recursive: true})
          await page.screenshot({path: path.join(process.env.PRACTICE_RETRY_SCREENSHOTS, 'pending-retry.png')})
        }
      }
      await page.getByRole('button', {name: failure === 400 ? '提交答案' : '重试提交', exact: true}).click()
      if (reloadRace) {
        await secondArrived
        const reload = page.getByRole('button', {name: '重新加载下一题', exact: true})
        assert.ok(!(await reload.isVisible()) || await reload.isDisabled(), 'reload must be blocked during resubmission')
        releaseSecond()
      }
      await page.getByText('回答正确！', {exact: true}).waitFor()
      assert.equal(requests.length, 2)
      assert.match(requests[0].submission_id, /^[a-f0-9]{32}$/)
      if (failure === 400) {
        assert.notEqual(requests[0].submission_id, requests[1].submission_id)
        assert.equal(requests[1].answer, true)
      } else assert.deepEqual(requests[1], requests[0])
      await page.getByRole('button', {name: '查看结果', exact: true}).click()
      await page.getByRole('heading', {name: '练习完成！', exact: true}).waitFor()
    } catch (error) {
      throw new Error(error.message + '\nPage errors: ' + JSON.stringify(errors) + '\nPage text: '
        + (await page.locator('body').innerText()).slice(0, 1200), {cause: error})
    } finally { releaseSecond(); await context.close() }
  })
  try {
    for (const kind of [1, 2, 3, 4, 5]) await scenario(`lost response, type ${kind}`, kind, 'network')
    await scenario('database contention can retry unchanged', 3, 503)
    await scenario('definitive rejection allows a new answer and token', 3, 400)
    await scenario('reload cannot race a resubmission after rejection', 3, 400, true)
  } finally { await browser.close(); await vite.close() }
})
