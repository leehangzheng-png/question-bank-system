import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'

/**
 * 设置页：主题/主色/字号即时生效并持久化；隐藏列在题库列表生效。
 * 偏好只写 localStorage（按账号分 key），不请求后端。
 */
test('settings apply instantly and persist across reloads', async t => {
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
      localStorage.setItem('auth_token', 'settings-test')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'admin', role: 'admin' }))
    })
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    const reply = (route, data) => route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ code: 0, msg: 'ok', data }) })
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname === '/api/subjects/tree') return reply(route, [])
      if (url.pathname === '/api/tags') return reply(route, [])
      if (url.pathname === '/api/favorites/folders') return reply(route, [])
      if (url.pathname === '/api/favorites/status') return reply(route, [])
      if (url.pathname === '/api/questions/') return reply(route, { items: [
        { id: 1, type: 1, difficulty: 3, content: '设置测试题', answer_status: 'confirmed', tag_names: [] },
      ], total: 1, page: 1, page_size: 10 })
      return reply(route, [])
    })
    try {
      await run({ page, origin })
      assert.deepEqual(errors, [])
    } finally { await context.close() }
  })

  try {
    await scenario('theme, primary colour and font scale apply to <html>', async ({ page, origin }) => {
      await page.goto(origin + '/settings')
      await page.locator('.settings-page').waitFor()
      assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'light')

      await page.getByText('深色', { exact: true }).click()
      await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark')
      const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor)
      assert.notEqual(bg, 'rgb(248, 250, 252)', '深色主题必须换掉浅色底')

      await page.getByLabel('主色：草绿').click()
      await page.waitForFunction(() =>
        getComputedStyle(document.documentElement).getPropertyValue('--color-primary').trim() === '#16a34a')

      await page.getByText('大', { exact: true }).click()
      await page.waitForFunction(() =>
        getComputedStyle(document.documentElement).getPropertyValue('--text-md').trim() === '17px')
    })

    await scenario('hidden column and preferences survive a reload', async ({ page, origin }) => {
      await page.goto(origin + '/settings')
      await page.locator('.settings-page').waitFor()
      await page.getByText('深色', { exact: true }).click()
      await page.locator('.columns').getByText('难度', { exact: true }).click()
      await page.waitForTimeout(300)

      await page.goto(origin + '/questions')
      await page.locator('.el-table__row').first().waitFor()
      const headers = await page.locator('.el-table th .cell').allInnerTexts()
      assert.ok(!headers.includes('难度'), '隐藏列不应出现在表头：' + headers.join('|'))
      assert.ok(headers.includes('题目内容'))

      await page.reload()
      await page.locator('.el-table__row').first().waitFor()
      assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'dark')
      const stored = await page.evaluate(() => JSON.parse(localStorage.getItem('qbank:prefs:v1:1')))
      assert.deepEqual(stored.hiddenColumns, ['difficulty'])
      assert.equal(stored.theme, 'dark')
    })
  } finally {
    await browser.close()
    await vite.close()
  }
})
