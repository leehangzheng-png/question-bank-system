import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'

import { chromium } from 'playwright'
import { createServer } from 'vite'

const item = (id, content, subject) => ({
  id, question_id: id, content,
  options: null, images: [], type: 3, difficulty: 3,
  subject_id: 9, subject_name: subject, answer: false, explanation: '',
  collected_at: '2026-11-25T10:07:00',
})

test('wrong book page lists, removes, and offers a manual practice entry', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  // 文件内第一次导航要现编译该路由的模块链，CI 冷启动会超过用例自己的默认超时；
  // 先热身一次，把编译成本挡在断言之外（热身失败不影响用例）。
  const warm = await browser.newContext()
  try {
    await (await warm.newPage()).goto('http://127.0.0.1:' + vite.httpServer.address().port + '/wrong-book', {waitUntil: 'load', timeout: 60000})
  } catch { /* 只为触发模块编译 */ } finally { await warm.close() }
  const context = await browser.newContext({viewport: {width: 1400, height: 900}})
  const page = await context.newPage()
  page.setDefaultTimeout(4000)
  const errors = []
  page.on('pageerror', error => errors.push(error.message))

  await page.addInitScript(() => {
    localStorage.setItem('auth_token', 'wrong-book-browser')
    localStorage.setItem('auth_user', JSON.stringify({id: 1, username: 'tester', role: 'admin'}))
  })
  let items = [
    item(21, '已知一次函数经过点 A(2,3)，求解析式。', '八年级数学 · 15 分式'),
    item(22, '解方程 x²-5x+6=0。', '九年级数学 · 21 一元二次方程'),
  ]
  const reply = (route, data, status = 200, msg = 'ok') => route.fulfill({status,
    contentType: 'application/json', body: JSON.stringify({code: status === 200 ? 0 : status, msg, data})})
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    if (!url.pathname.startsWith('/api/')) return route.continue()
    if (url.pathname === '/api/wrong-book' && route.request().method() === 'GET') {
      return reply(route, {items, total: items.length, page: 1, page_size: 10})
    }
    if (url.pathname.startsWith('/api/wrong-book/') && route.request().method() === 'DELETE') {
      const id = Number(url.pathname.split('/').pop())
      items = items.filter(entry => entry.question_id !== id)
      return reply(route, null)
    }
    return reply(route, [])
  })
  try {
    await page.goto('http://127.0.0.1:' + vite.httpServer.address().port + '/wrong-book')
    await page.getByRole('heading', {name: '错题本', exact: true}).waitFor()
    await page.getByText('共 2 题', {exact: true}).waitFor()
    await page.getByText('已知一次函数经过点 A(2,3)，求解析式。', {exact: true}).waitFor()
    assert.equal(await page.getByRole('button', {name: '开始练习', exact: true}).isEnabled(), true)

    await page.getByRole('button', {name: '移除', exact: true}).first().click()
    await page.locator('.el-message-box').getByRole('button', {name: '移除', exact: true}).click()
    await page.getByText('解方程 x²-5x+6=0。', {exact: true}).waitFor()
    await page.getByRole('button', {name: '移除', exact: true}).first().click()
    await page.locator('.el-message-box').getByRole('button', {name: '移除', exact: true}).click()
    await page.getByText('错题本还是空的', {exact: true}).waitFor()
    assert.equal(await page.getByRole('button', {name: '开始练习', exact: true}).isDisabled(), true)
    assert.deepEqual(errors, [])
  } finally {
    await context.close()
    await browser.close()
    await vite.close()
  }
})
