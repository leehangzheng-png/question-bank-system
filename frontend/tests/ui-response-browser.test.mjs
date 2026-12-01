import assert from 'node:assert/strict'
import { clickMoreAction, moreActionNames } from './headerActions.mjs'
import { readFileSync, mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import { test } from 'node:test'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const fixtures = JSON.parse(readFileSync(new URL('./fixtures/ui-responses.json', import.meta.url), 'utf8'))
const ok = data => ({ code: 0, msg: 'ok', data })

async function setup(run) {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  // 文件内第一次导航要现编译该路由的模块链，CI 冷启动会超过用例自己的默认超时；
  // 先热身一次，把编译成本挡在断言之外（热身失败不影响用例）。
  const warm = await browser.newContext()
  try {
    await (await warm.newPage()).goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`, {waitUntil: 'load', timeout: 60000})
  } catch { /* 只为触发模块编译 */ } finally { await warm.close() }
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(4000)
    const pageErrors = []
    page.on('pageerror', error => pageErrors.push(error.message))
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'ui-response-fixture')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'tester', role: 'admin' }))
    })
    let history = route => reply(route, fixtures.history)
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname === '/api/imports/history') return history(route)
      if (url.pathname === '/api/questions/') return reply(route, fixtures.questions)
      if (url.pathname === '/api/questions/1') return reply(route, fixtures.detail)
      return reply(route, ok([]))
    })
    await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`)
    const dialog = page.getByRole('dialog', { name: '导入记录', exact: true })
    const open = async () => {
      await clickMoreAction(page, '记录')
      await dialog.waitFor()
    }
    const close = async () => {
      await page.keyboard.press('Escape')
      await dialog.waitFor({ state: 'hidden' })
    }
    await run({ page, dialog, open, close, setHistory: handler => { history = handler } })
    assert.deepEqual(pageErrors, [], 'no Vue render errors')
  } finally {
    await browser.close()
    await vite.close()
  }
}

function reply(route, body, status = 200) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

async function screenshot(page, name) {
  const folder = process.env.UI_RESPONSE_SCREENSHOTS
  if (!folder) return
  mkdirSync(folder, { recursive: true })
  await page.evaluate(async () => {
    await Promise.all(document.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity)
      .map(a => a.finished.catch(() => {})))
  })
  await page.screenshot({ path: path.join(folder, `${name}.png`) })
}

test('UI05 real paginated list displays tag_names and boolean detail', async () => setup(async ({ page }) => {
  await page.getByText('判断题响应契约', { exact: true }).waitFor()
  await page.locator('.el-table').getByText('契约标签', { exact: true }).waitFor()
  await screenshot(page, 'question-tags')
  await page.getByText('判断题响应契约', { exact: true }).click()
  const detail = page.getByRole('dialog', { name: '题目详情', exact: true })
  await detail.getByText('错误', { exact: true }).waitFor()
  assert.equal(await detail.getByText('未知（待补全，不参与练习判分）', { exact: true }).count(), 0)
}))

test('UI05 history failure clears previous rows and retry recovers', async () => setup(async ctx => {
  await ctx.open()
  await ctx.dialog.getByText('原始试题.csv', { exact: true }).waitFor()
  await ctx.close()
  ctx.setHistory(route => reply(route, { code: 503, msg: '临时不可用', data: null }, 503))
  await ctx.open()
  await ctx.dialog.getByText('导入记录加载失败，请重试。', { exact: true }).waitFor()
  assert.equal(await ctx.dialog.getByText('原始试题.csv', { exact: true }).count(), 0)
  assert.equal(await ctx.dialog.getByText('暂无数据', { exact: true }).count(), 0)
  await screenshot(ctx.page, 'history-error')
  ctx.setHistory(route => reply(route, fixtures.history))
  await ctx.dialog.getByRole('button', { name: '重试', exact: true }).click()
  await ctx.dialog.getByText('原始试题.csv', { exact: true }).waitFor()
  await ctx.dialog.getByRole('button', { name: '查看明细', exact: true }).first().click()
  await ctx.dialog.getByText('第 4 行：题目内容为空', { exact: true }).waitFor()
  await screenshot(ctx.page, 'history-recovered')
}))

for (const [name, body] of [
  ['null data', ok(null)],
  ['pagination instead of array', ok({ items: [] })],
  ['missing errors', ok([{ ...fixtures.history.data[0], errors: undefined }])],
  ['invalid error row', ok([{ ...fixtures.history.data[0], errors: [{ row: '4', reason: 'bad' }] }])],
  ['missing envelope code', { data: [] }],
  ['application failure', { code: 1, msg: '导入历史不可用', data: [] }],
]) test(`UI05 malformed history: ${name}`, async () => setup(async ctx => {
  ctx.setHistory(route => reply(route, body))
  await ctx.open()
  await ctx.dialog.getByText('导入记录加载失败，请重试。', { exact: true }).waitFor()
  assert.equal(await ctx.dialog.getByText('暂无数据', { exact: true }).count(), 0)
  ctx.setHistory(route => reply(route, fixtures.emptyHistory))
  await ctx.dialog.getByRole('button', { name: '重试', exact: true }).click()
  await ctx.dialog.getByText('暂无数据', { exact: true }).waitFor()
}))

for (const staleFailure of [false, true]) test(`UI05 close/reopen ignores stale ${staleFailure ? 'error' : 'success'}`,
  async () => setup(async ctx => {
    let release
    let started
    const arrived = new Promise(resolve => { started = resolve })
    const gate = new Promise(resolve => { release = resolve })
    const old = ok([{ ...fixtures.history.data[0], filename: '过期记录.csv' }])
    ctx.setHistory(async route => {
      started()
      await gate
      try { await reply(route, staleFailure ? { code: 503, msg: '过期错误' } : old, staleFailure ? 503 : 200) }
      catch (error) { if (!/closed|handled|aborted|Invalid Interception/i.test(String(error))) throw error }
    })
    await ctx.open()
    await arrived
    await ctx.dialog.getByText('正在加载导入记录…', { exact: true }).waitFor()
    await screenshot(ctx.page, 'history-loading')
    await ctx.close()
    ctx.setHistory(route => reply(route, fixtures.history))
    await ctx.open()
    await ctx.dialog.getByText('原始试题.csv', { exact: true }).waitFor()
    release()
    // Wait for the held response to reach the browser, including any delayed interceptor callback.
    await ctx.page.waitForTimeout(200)
    assert.equal(await ctx.page.getByText('过期记录.csv', { exact: true }).count(), 0)
    assert.equal(await ctx.page.getByText('过期错误', { exact: true }).count(), 0)
    assert.equal(await ctx.dialog.getByText('原始试题.csv', { exact: true }).count(), 1)
  }))

test('UI05 unmount suppresses a delayed history error', async () => setup(async ctx => {
  let release
  let started
  const arrived = new Promise(resolve => { started = resolve })
  const gate = new Promise(resolve => { release = resolve })
  ctx.setHistory(async route => {
    started()
    await gate
    try { await reply(route, { code: 503, msg: '离开页面后的错误' }, 503) }
    catch (error) { if (!/closed|handled|aborted|Invalid Interception/i.test(String(error))) throw error }
  })
  await ctx.open()
  await arrived
  // Router navigation unmounts QuestionManage and its dialogs without reloading the page.
  await ctx.page.evaluate(async () => {
    const { default: router } = await import('/src/router/index.ts')
    localStorage.removeItem('auth_token')
    localStorage.removeItem('auth_user')
    await router.push('/login')
  })
  await ctx.page.waitForURL('**/login')
  release()
  await ctx.page.waitForTimeout(200)
  assert.equal(await ctx.page.getByText('离开页面后的错误', { exact: true }).count(), 0)
  assert.equal(await ctx.dialog.count(), 0)
}))
