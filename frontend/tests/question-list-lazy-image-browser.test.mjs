import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'

/**
 * 列表页图片懒加载：一页十几张 200–700KB 的插图，滚到才下载。
 *
 * 缺陷原样：el-image 一挂载就请求，翻到第 1 页等于把整页十行题的图全下下来，
 * 而用户通常只看头两三行。
 *
 * 这里钉住三件事：
 *   1) 首屏只请求可见范围（rollMargin 400px）内的图，屏幕外的图保持占位；
 *   2) 滚到那行后，它的图才真正发起请求；
 *   3) 打印（beforeprint）会立刻补齐全部图片——否则打印出来是空白占位框。
 */
const LONG = '在 Rt△ABC 中，∠C=90°，点 D 从 A 出发沿 AC 运动，速度为每秒 1 个单位。'.repeat(24)
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==', 'base64')

const questions = Array.from({length: 10}, (_, index) => ({
  id: 9100 + index,
  type: 4,
  difficulty: 3,
  answer_status: 'confirmed',
  tag_names: [],
  content: '第' + (index + 1) + '题：' + LONG + ' {{img:0}}',
  images: ['/uploads/lazy-' + (index + 1) + '.png'],
  options: null,
}))

test('list images only load when scrolled near (and always before print)', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port
  const contexts = []

  const open = async () => {
    const context = await browser.newContext({viewport: {width: 1280, height: 600}})
    contexts.push(context)
    const page = await context.newPage()
    page.setDefaultTimeout(8000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'lazy-test')
      localStorage.setItem('auth_user', JSON.stringify({id: 1, username: 'tester', role: 'admin'}))
    })
    const hits = []
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    const reply = (route, data) => route.fulfill({status: 200, contentType: 'application/json',
      body: JSON.stringify({code: 0, msg: 'ok', data})})
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname === '/api/subjects/tree') return reply(route, [])
      if (url.pathname === '/api/tags') return reply(route, [])
      if (url.pathname === '/api/questions/') return reply(route, {items: questions, total: questions.length,
        page: 1, page_size: 10})
      return reply(route, [])
    })
    await page.route('**/uploads/lazy-*', async route => {
      hits.push(new URL(route.request().url()).pathname.split('/').pop())
      await route.fulfill({status: 200, contentType: 'image/png', body: PNG})
    })
    await page.goto(origin + '/questions')
    await page.locator('.el-table__row').first().waitFor()
    return {page, hits, errors}
  }
  const pending = page => page.locator('[data-testid="inline-image-pending"]').count()

  try {
    await t.test('first screen keeps off-screen images unrequested', async () => {
      const {page, hits, errors} = await open()
      await page.waitForTimeout(600)
      assert.ok(await pending(page) > 0, '屏幕外的题应显示占位框')
      assert.ok(!hits.includes('lazy-10.png'), '第 10 题的图在首屏不该被请求（实际请求：' + hits.join(',') + '）')
      assert.ok(hits.length < questions.length, '首屏不该把整页图片全下下来（实际 ' + hits.length + ' 张）')
      assert.deepEqual(errors, [])
    })

    await t.test('scrolling to a row loads exactly its image', async () => {
      const {page, hits} = await open()
      await page.waitForTimeout(400)
      assert.ok(!hits.includes('lazy-10.png'))
      await page.locator('.el-table__row').last().scrollIntoViewIfNeeded()
      await page.waitForFunction(() => document.querySelectorAll('.el-table__body img').length > 0, null,
        {timeout: 5000})
      for (let attempt = 0; attempt < 40 && !hits.includes('lazy-10.png'); attempt++) await page.waitForTimeout(100)
      assert.ok(hits.includes('lazy-10.png'), '滚到第 10 题后它的图必须被请求（实际：' + hits.join(',') + '）')
    })

    await t.test('rows show a 320px thumbnail but the preview opens the original', async () => {
      const {page} = await open()
      await page.waitForTimeout(500)
      const image = page.locator('.el-table__body img').first()
      await image.waitFor()
      const src = await image.getAttribute('src')
      assert.match(src, /[?&]thumb=320$/, '列表行内应取 320px 缩略图，实际：' + src)

      await image.click()
      const viewer = page.locator('.el-image-viewer__img')
      await viewer.waitFor()
      const original = await viewer.getAttribute('src')
      assert.equal(original, '/uploads/lazy-1.png', '点开预览必须回到原图（不能是缩略图）')
      await page.keyboard.press('Escape')
    })

    await t.test('beforeprint reveals every image', async () => {
      const {page, hits} = await open()
      await page.waitForTimeout(400)
      assert.ok(await pending(page) > 0)
      await page.evaluate(() => window.dispatchEvent(new Event('beforeprint')))
      await page.waitForFunction(() => document.querySelectorAll('[data-testid="inline-image-pending"]').length === 0,
        null, {timeout: 5000})
      for (let attempt = 0; attempt < 40 && new Set(hits).size < questions.length; attempt++) await page.waitForTimeout(100)
      assert.equal(new Set(hits).size, questions.length, '打印前必须把全部图片补齐（实际 ' + new Set(hits).size + ' 张）')
    })
  } finally {
    for (const context of contexts) await context.close()
    await browser.close()
    await vite.close()
  }
})
