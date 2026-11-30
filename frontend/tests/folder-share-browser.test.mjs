import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'

/**
 * 收藏夹分享：公开只读页、答案默认隐藏、密码门禁；所有者分享对话框。
 */
const meta = { name: '分享夹', note: '期末复习', count: 1, password_protected: false,
  expires_at: null, need_password: false }
const item = { id: 1, question_id: 947, type: 4, type_name: '填空题',
  content: '分享的题干 $x^2$', options: null, images: null, note: null, difficulty: 3,
  answer: '57', explanation: '因为平行线性质' }

test('folder sharing: public page, password gate and owner dialog', async t => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port

  const scenario = async (name, run, { auth = false } = {}) => t.test(name, async () => {
    const context = await browser.newContext({ viewport: { width: 1280, height: 950 } })
    const page = await context.newPage()
    page.setDefaultTimeout(7000)
    if (auth) await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'folder-share-test')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'admin', role: 'admin' }))
    })
    const calls = []
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    const reply = (route, data) => route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ code: 0, msg: 'ok', data }) })
    let needPassword = false
    let accessRequired = false
    let lastItems = null
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      const method = route.request().method()
      calls.push(method + ' ' + url.pathname + (url.search ? url.search : ''))
      if (url.pathname === '/api/share/folder/tok') {
        return reply(route, { ...meta, need_password: needPassword, password_protected: needPassword })
      }
      if (url.pathname === '/api/share/folder/tok/verify') {
        const body = route.request().postDataJSON()
        if (body.password !== 'share-pw-123456') {
          return route.fulfill({ status: 403, contentType: 'application/json',
            body: JSON.stringify({ detail: '密码错误' }) })
        }
        accessRequired = false
        return reply(route, { access_token: 'access-ok', expires_in: 7200 })
      }
      if (url.pathname === '/api/share/folder/tok/items') {
        if (accessRequired && url.searchParams.get('access') !== 'access-ok') {
          return route.fulfill({ status: 401, contentType: 'application/json',
            body: JSON.stringify({ detail: '需要先验证访问密码' }) })
        }
        const reveal = url.searchParams.get('reveal') === 'true'
        lastItems = { reveal }
        return reply(route, { items: [{ ...item, answer: reveal ? item.answer : null,
          explanation: reveal ? item.explanation : null }], total: 1, page: 1, page_size: 20 })
      }
      if (url.pathname === '/api/favorites/folders') return reply(route, [
        { id: 3, name: '分享夹', note: '', sort: 0, items_count: 1,
          created_at: '2026-11-14T10:00:00', updated_at: '2026-11-14T10:00:00' }])
      if (url.pathname === '/api/favorites/folders/3/items') return reply(route, {
        items: [{ ...item, folder_id: 3, sort: 1, created_at: '2026-11-14T10:00:00' }], total: 1, page: 1, page_size: 20 })
      if (url.pathname === '/api/favorites/folders/3/share') {
        if (method === 'POST') {
          return reply(route, { token: 'tok', url: '/share/folder/tok', password_protected: false, expires_at: null })
        }
        return route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ detail: '无' }) })
      }
      return reply(route, [])
    })
    try {
      await run({ page, origin, calls, setPassword: value => { needPassword = value; accessRequired = value },
        lastItems: () => lastItems })
      assert.deepEqual(errors, [])
    } finally { await context.close() }
  })

  try {
    await scenario('public page hides answers until the switch is on', async ({ page, origin }) => {
      await page.goto(origin + '/share/folder/tok')
      await page.locator('.item').first().waitFor()
      assert.match(await page.locator('.share-head h1').innerText(), /分享夹/)
      assert.doesNotMatch(await page.locator('.item').first().innerText(), /答案：|57/)
      await page.getByText('显示答案与解析', { exact: false }).click()
      // 开关一变 v-if 立刻渲染答案块，但新数据还在路上：等"真实答案"出现，
      // 而不是等泛泛的"答案"两个字（旧数据也会有）。
      await page.waitForFunction(() => document.querySelector('.item')?.innerText.includes('57'))
      assert.match(await page.locator('.item').first().innerText(), /57/)
    })

    await scenario('password gate blocks the list until verified', async ({ page, origin, setPassword }) => {
      setPassword(true)
      await page.goto(origin + '/share/folder/tok')
      await page.getByText('需要访问密码', { exact: false }).waitFor()
      await page.locator('.gate input').fill('wrong')
      await page.locator('.gate button').click()
      await page.locator('.gate .error').waitFor()
      assert.match(await page.locator('.gate .error').innerText(), /密码错误/)
      await page.locator('.gate input').fill('share-pw-123456')
      await page.locator('.gate button').click()
      await page.locator('.item').first().waitFor()
      assert.match(await page.locator('.item').first().innerText(), /分享的题干/)
    })

    await scenario('owner can create a share link from the folder page', async ({ page, origin, calls }) => {
      await page.goto(origin + '/favorites')
      await page.locator('.folder-row').first().waitFor()
      await page.getByRole('button', { name: '分享', exact: true }).click()
      const dialog = page.locator('.el-dialog:visible').first()
      await dialog.waitFor()
      await dialog.locator('.el-select').click()
      await page.getByRole('option', { name: '24 小时' }).click()
      await dialog.getByRole('button', { name: '生成链接' }).click()
      await page.waitForFunction(() =>
        [...document.querySelectorAll('.el-dialog input')].some(input => input.value.includes('/share/folder/tok')))
      assert.ok(calls.some(call => call.startsWith('POST /api/favorites/folders/3/share')), '应调用生成分享接口')
    }, { auth: true })
  } finally {
    await browser.close()
    await vite.close()
  }
})
