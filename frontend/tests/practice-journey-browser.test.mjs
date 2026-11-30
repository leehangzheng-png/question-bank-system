import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const progress = (total = 3, answered = 0, correct = 0, skipped = 0) => ({
  total_questions: total, answered_count: answered, correct_count: correct,
  accuracy: answered ? Math.round(correct / answered * 1000) / 10 : 0,
  is_completed: total === answered, skipped_count: skipped,
})
const question = id => ({id, type: 3, difficulty: 3, content: `旅程判断题 ${id}`,
  options: null, images: [], subject_name: '旅程测试'})
const subjectTree = [{
  id: 1, name: '数学', parent_id: null, sort: 0, created_at: '2026-01-01T00:00:00',
  children: [{
    id: 2, name: '八年级', parent_id: 1, sort: 0, created_at: '2026-01-01T00:00:00',
    children: [
      {id: 11, name: '11 三角形', parent_id: 2, sort: 0, created_at: '2026-01-01T00:00:00', children: []},
      {id: 12, name: '12 全等三角形', parent_id: 2, sort: 0, created_at: '2026-01-01T00:00:00', children: []},
    ],
  }],
}]

test('UI06 authoritative practice journeys', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
  // 首个用例的 page.goto 要等 Vite 现编译 /practice 整条模块链，CI 冷启动常常超过
  // 各用例自己的 3000ms 默认超时（日志里就是 goto: Timeout 3000ms exceeded）。
  // 先单独热身一次，把编译成本挡在断言之外；热身失败不影响后面的断言。
  const warm = await browser.newContext()
  try {
    await (await warm.newPage()).goto(origin + '/practice', {waitUntil: 'load', timeout: 60000})
  } catch { /* 只为触发模块编译 */ } finally { await warm.close() }
  const scenario = async (name, config, run) => t.test(name, async () => {
    const context = await browser.newContext({viewport: {width: 1500, height: 1000}})
    const page = await context.newPage()
    page.setDefaultTimeout(3000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'isolated-practice-journey')
      localStorage.setItem('auth_user', JSON.stringify({id: 1, username: 'tester', role: 'admin'}))
    })
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    let reads = 0, answers = 0
    const starts = []
    const wrongAdds = []
    const state = config.progress ?? progress()
    const session = {id: 18, mode: 'sequential', ...state, started_at: '2026-01-01', completed_at: null}
    const reply = (route, data, status = 200, msg = 'ok') => route.fulfill({status,
      contentType: 'application/json', body: JSON.stringify({code: status === 200 ? 0 : status, msg, data})})
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname === '/api/practice/start') {
        starts.push(route.request().postDataJSON())
        return config.startError ? reply(route, null, 400, '没有可练习的题目')
          : reply(route, {session, current_question: question(31)})
      }
      if (url.pathname === '/api/subjects/tree') return reply(route, config.subjects ?? [])
      if (url.pathname === '/api/practice/session/18') {
        return config.resumeError ? reply(route, null, 404, '会话不存在') : reply(route, session)
      }
      if (url.pathname === '/api/practice/session/18/next') {
        reads++
        if (config.nextErrorAt === reads) return reply(route, null, 503, '暂时无法加载题目')
        const nextState = config.nextProgress?.(reads) ?? (answers ? config.answerProgress ?? progress(3, 1, 1) : state)
        return reply(route, {completed: nextState.is_completed, session: nextState,
          current_question: nextState.is_completed ? undefined : question(reads + 30)})
      }
      if (url.pathname === '/api/practice/session/18/answer') {
        answers++
        if (config.unavailable) return reply(route, null, 400, '该题已失效，请重新加载下一题')
        return reply(route, {is_correct: config.answerIsCorrect ?? true, correct_answer: false,
          user_answer: false, explanation: '', images: [],
          session: config.answerProgress ?? progress(3, 1, 1)})
      }
      if (/^\/api\/wrong-book\/\d+$/.test(url.pathname) && route.request().method() === 'POST') {
        wrongAdds.push(Number(url.pathname.split('/').pop()))
        return reply(route, {question_id: wrongAdds.at(-1), created: true}, 200, '已加入错题本')
      }
      if (url.pathname === '/api/practice/session/18/finish') {
        return reply(route, config.finishProgress ?? {...progress(3, 1, 1), is_completed: true})
      }
      if (url.pathname === '/api/practice/sessions') return reply(route,
        {items: config.resume ? [session] : [], total: config.resume ? 1 : 0, page: 1, page_size: 10})
      if (url.pathname === '/api/practice/stats') return reply(route,
        {total_sessions: 1, total_answers: 2, total_correct: 1, overall_accuracy: 50, wrong_count: 1})
      if (url.pathname === '/api/questions/') return reply(route, {items: [], total: 0, page: 1, page_size: 10})
      return reply(route, [])
    })
    const open = async () => page.goto(origin + '/practice')
    const enter = async () => {
      await open()
      await page.getByRole('button', {name: config.resume ? '继续' : '开始练习', exact: true}).click()
    }
    const submit = async () => {
      await page.getByRole('button', {name: '✗ 错误', exact: true}).click()
      await page.getByRole('button', {name: '提交答案', exact: true}).click()
    }
    const capture = async label => {
      if (!process.env.PRACTICE_JOURNEY_SCREENSHOTS) return
      mkdirSync(process.env.PRACTICE_JOURNEY_SCREENSHOTS, {recursive: true})
      await page.evaluate(async () => {
        await Promise.all(document.getAnimations()
          .filter(animation => animation.effect?.getTiming().iterations !== Infinity)
          .map(animation => animation.finished.catch(() => {})))
      })
      await page.screenshot({path: path.join(process.env.PRACTICE_JOURNEY_SCREENSHOTS, `${label}.png`)})
    }
    try {
      await run({page, open, enter, submit, capture, reads: () => reads, answers: () => answers,
        starts: () => starts, wrongAdds: () => wrongAdds})
      assert.deepEqual(errors, [])
      assert.doesNotMatch(await page.locator('.practice-page').innerText(), /NaN|Infinity|undefined/)
    } finally { await context.close() }
  })
  try {
    await scenario('first question displays server totals before answering', {}, async ({page, enter}) => {
      await enter()
      await page.getByText('0 / 3', {exact: true}).waitFor()
      assert.equal(await page.getByRole('progressbar').getAttribute('aria-valuenow'), '0')
      assert.equal(await page.locator('.q-number').innerText(), '第 1 题')
    })
    await scenario('resume shows answered, accuracy and current question immediately',
      {resume: true, progress: progress(5, 2, 1)}, async ({page, enter, capture}) => {
        await enter()
        await page.getByText('2 / 5', {exact: false}).waitFor()
        assert.match(await page.locator('.progress-text').innerText(), /50% 正确/)
        assert.equal(await page.getByRole('progressbar').getAttribute('aria-valuenow'), '40')
        assert.equal(await page.locator('.q-number').innerText(), '第 3 题')
        await capture('resume')
      })
    await scenario('resume already completed on server displays final counts',
      {resume: true, progress: progress(4, 3, 2), nextProgress: () => progress(4, 4, 3)},
      async ({page, enter}) => {
        await enter()
        await page.getByRole('heading', {name: '练习完成！', exact: true}).waitFor()
        assert.deepEqual(await page.locator('.result-value').allTextContents(), ['4', '4', '3', '1', '75%'])
        assert.equal(await page.getByRole('progressbar').getAttribute('aria-valuenow'), '100')
      })
    await scenario('all unavailable questions complete with zero totals',
      {nextProgress: () => progress(0, 0, 0, 3)}, async ({page, enter}) => {
        await enter()
        await page.getByRole('heading', {name: '练习完成！', exact: true}).waitFor()
        assert.deepEqual(await page.locator('.result-value').allTextContents(), ['0', '0', '0', '0', '0%'])
        assert.equal(await page.getByRole('progressbar').getAttribute('aria-valuenow'), '0')
        await page.getByText('已跳过 3 道答案未知或已不可用的题目，不计入判分。', {exact: true}).waitFor()
      })
    await scenario('feedback retains the answered question number while counts advance', {},
      async ({page, enter, submit, capture}) => {
        await enter(); await submit()
        await page.getByText('回答正确！', {exact: true}).waitFor()
        assert.equal(await page.locator('.q-number').innerText(), '第 1 题')
        assert.match(await page.locator('.progress-text').innerText(), /1 \/ 3/)
        await capture('feedback')
        await page.getByRole('button', {name: '下一题 →', exact: true}).click()
        await page.getByText('旅程判断题 32', {exact: true}).waitFor()
        assert.equal(await page.locator('.q-number').innerText(), '第 2 题')
        assert.match(await page.locator('.progress-text').innerText(), /1 \/ 3/)
      })
    await scenario('initial loading failure exposes a retry and no endless spinner',
      {nextErrorAt: 1}, async ({page, enter, capture}) => {
        await enter()
        await page.getByRole('button', {name: '重新加载题目', exact: true}).waitFor()
        assert.equal(await page.getByText('加载题目中...', {exact: true}).count(), 0)
        await capture('load-error')
        await page.getByRole('button', {name: '重新加载题目', exact: true}).click()
        await page.getByText('旅程判断题 32', {exact: true}).waitFor()
        assert.match(await page.locator('.progress-text').innerText(), /0 \/ 3/)
      })
    await scenario('failed next load hides the answered question and retry refreshes counters',
      {nextErrorAt: 2, nextProgress: n => n > 2 ? progress(4, 2, 1) : progress()},
      async ({page, enter, submit, answers, capture}) => {
        await enter(); await submit()
        await page.getByText('回答正确！', {exact: true}).waitFor()
        await page.getByRole('button', {name: '下一题 →', exact: true}).click()
        await page.getByText('暂时无法加载题目', {exact: true}).first().waitFor()
        assert.equal(await page.locator('.q-content').count(), 0, 'answered question must not become answerable again')
        await page.getByRole('button', {name: '重新加载题目', exact: true}).click()
        await page.getByText('旅程判断题 33', {exact: true}).waitFor()
        assert.equal(answers(), 1)
        assert.match(await page.locator('.progress-text').innerText(), /2 \/ 4.*50% 正确/s)
        assert.equal(await page.locator('.q-number').innerText(), '第 3 题')
        await capture('next-recovered')
      })
    await scenario('unavailable submission refreshes skipped and corrected total',
      {unavailable: true, nextProgress: n => n > 1 ? progress(1, 0, 0, 2) : progress()},
      async ({page, enter, submit}) => {
        await enter(); await submit()
        await page.getByRole('button', {name: '重新加载下一题', exact: true}).click()
        await page.getByText('旅程判断题 32', {exact: true}).waitFor()
        assert.match(await page.locator('.progress-text').innerText(), /0 \/ 1/)
        await page.getByText('已跳过 2 道答案未知或已不可用的题目，不计入判分。', {exact: true}).waitFor()
      })
    await scenario('last answer completes with authoritative final counts and returns to history',
      {progress: progress(1), answerProgress: progress(1, 1, 1)}, async ({page, enter, submit, capture}) => {
        await enter(); await submit()
        await page.getByRole('button', {name: '查看结果', exact: true}).click()
        await page.getByRole('heading', {name: '练习完成！', exact: true}).waitFor()
        assert.deepEqual(await page.locator('.result-value').allTextContents(), ['1', '1', '1', '0', '100%'])
        await capture('complete')
        await page.getByRole('button', {name: '返回', exact: true}).click()
        await page.getByRole('button', {name: '开始练习', exact: true}).waitFor()
      })
    await scenario('early finish settles answered questions and shows the unanswered note',
      {finishProgress: {...progress(3, 1, 1), is_completed: true}},
      async ({page, enter, capture}) => {
        await enter()
        const quit = page.getByRole('button', {name: '← 退出练习', exact: true})
        assert.equal(await quit.evaluate(el => getComputedStyle(el).borderStyle), 'solid')
        await page.getByRole('button', {name: '结束练习', exact: true}).click()
        await page.getByRole('button', {name: '结束并结算', exact: true}).click()
        await page.getByRole('heading', {name: '练习完成！', exact: true}).waitFor()
        assert.deepEqual(await page.locator('.result-value').allTextContents(), ['3', '1', '1', '0', '100%'])
        await page.getByText('已答 1 题，未答 2 题；本次按已答题结算，未答不计分。', {exact: true}).waitFor()
        await capture('early-finish')
      })
    await scenario('wrong answer can be manually added to the wrong book',
      {answerIsCorrect: false, answerProgress: progress(3, 1, 0)},
      async ({page, enter, submit, wrongAdds}) => {
        await enter()
        await submit()
        const add = page.getByRole('button', {name: '加入错题本', exact: true})
        await add.waitFor()
        await add.click()
        const added = page.getByRole('button', {name: '已在错题本', exact: true})
        await added.waitFor()
        assert.equal(await added.isDisabled(), true)
        assert.deepEqual(wrongAdds(), [31])
      })
    await scenario('chapter multi-select sends leaf chapter ids', {subjects: subjectTree},
      async ({page, open, starts}) => {
        await open()
        await page.locator('.filters .el-select').first().click()
        await page.locator('.el-select-dropdown__item').filter({hasText: '数学'}).first().click()
        await page.locator('.filters .el-select').nth(1).click()
        await page.locator('.el-select-dropdown__item').filter({hasText: '11 三角形'}).first().click()
        await page.locator('.el-select-dropdown__item').filter({hasText: '12 全等三角形'}).first().click()
        await page.keyboard.press('Escape')
        await page.getByRole('button', {name: '开始练习', exact: true}).click()
        await page.getByText('旅程判断题 31', {exact: true}).waitFor()
        const payload = starts().at(-1)
        assert.equal(payload.filters.subject_id, 1)
        assert.deepEqual(payload.filters.chapter_ids, [11, 12])
      })
    await scenario('empty start remains at entry without fake completion', {startError: true},
      async ({page, enter, reads}) => {
        await enter()
        await page.getByText('没有可练习的题目', {exact: true}).first().waitFor()
        assert.equal(await page.locator('.session-view').count(), 0)
        assert.equal(reads(), 0)
      })
    await scenario('removed session remains at entry on resume', {resume: true, resumeError: true},
      async ({page, enter, reads}) => {
        await enter()
        await page.getByText('恢复会话失败', {exact: true}).waitFor()
        assert.equal(await page.locator('.session-view').count(), 0)
        assert.equal(reads(), 0)
      })
  } finally { await browser.close(); await vite.close() }
})
