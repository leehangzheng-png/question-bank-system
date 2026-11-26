import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import os from 'node:os'
import { mkdtempSync, mkdirSync, realpathSync, rmSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const screenshotRoot = process.env.SHARE_IMAGE_SCREENSHOTS
const reply = (route, data) => route.fulfill({ contentType: 'application/json',
  body: JSON.stringify({ code: 0, msg: 'ok', data }) })

test('public share renders inline images and math after password verification', async t => {
  const temp = mkdtempSync(path.join(os.tmpdir(), 'share-image-browser-'))
  const vite = await createServer({ root: frontend, configFile: false, plugins: [vue()],
    cacheDir: path.join(temp, 'vite-cache'), resolve: { alias: { '@': path.join(frontend, 'src') } },
    server: { host: '127.0.0.1', port: 0,
      fs: { allow: [frontend, realpathSync(path.join(frontend, 'node_modules'))] } } })
  let browser
  try {
    await vite.listen()
    const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
    browser = await chromium.launch({ headless: true })
    for (const protectedShare of [false, true]) await t.test(protectedShare ? 'password-protected' : 'public', async () => {
      const context = await browser.newContext({ viewport: { width: 1100, height: 1100 } })
      const page = await context.newPage()
      page.setDefaultTimeout(8000)
      const errors = []
      page.on('pageerror', error => errors.push(String(error)))
      const imageRequests = []
      const images = [0, 1, 2, 3].map(index => `/api/share/test-token/images/${index}?expires=999&signature=test-signature`)
      const freshImages = images.map(url => url.replace('test-signature', 'refreshed-signature'))
      const question = { id: 1, content: '题干之前 {{img:0}} $x^2$ 题干之后', type: 5, type_name: '简答题',
        options: ['A. 选项之前 {{img:1}} $y^2$ 选项之后', 'B. 文字选项'],
        answer: '答案之前 {{img:2}} $z^2$ 答案之后', explanation: '解析之前 {{img:3}} $a^2$ 解析之后 <script>bad()</script>',
        images, share_token: 'test-token', need_password: false }
      let verified = !protectedShare
      let reads = 0, authorizations = 0
      await page.route('**/*', async route => {
        const url = new URL(route.request().url())
        assert.equal(url.origin, origin, 'browser may only access the isolated local Vite origin')
        if (!url.pathname.startsWith('/api/')) return route.continue()
        if (/\/images\/\d+$/.test(url.pathname)) {
          assert.ok(verified, 'password gate must block image requests')
          if (/\/images\/[23]$/.test(url.pathname)) {
            assert.equal(url.searchParams.get('signature'), 'refreshed-signature', 'answer reveal must refresh stale image addresses first')
          }
          imageRequests.push(url.pathname)
          return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="140" height="65"><rect width="140" height="65" fill="#eef2ff"/><path d="M10 55L70 10L130 55Z" stroke="#4f46e5" fill="none"/></svg>' })
        }
        if (url.pathname.endsWith('/verify')) {
          if (route.request().postDataJSON().password !== 'correct-password') return route.fulfill({ status: 403,
            contentType: 'application/json', body: JSON.stringify({ code: 403, msg: '密码错误', data: null }) })
          verified = true
          authorizations++
          return reply(route, { ...question, images: authorizations > 1 ? freshImages : images })
        }
        reads++
        if (!protectedShare && reads > 1) return reply(route, { ...question, images: freshImages })
        return reply(route, protectedShare ? { id: 0, type: 0, type_name: '', content: '', options: null,
          answer: '', explanation: null, images: [], share_token: 'test-token', need_password: true } : question)
      })
      try {
        await page.goto(origin + '/share/test-token')
        if (protectedShare) {
          await page.getByPlaceholder('请输入访问密码').waitFor()
          assert.equal(await page.locator('img').count(), 0)
          assert.deepEqual(imageRequests, [])
          if (screenshotRoot) { mkdirSync(screenshotRoot, { recursive: true }); await page.screenshot({ path: path.join(screenshotRoot, 'password-locked.png') }) }
          await page.getByPlaceholder('请输入访问密码').fill('wrong')
          await page.getByRole('button', { name: '验证', exact: true }).click()
          await page.getByText('密码错误', { exact: true }).first().waitFor()
          assert.deepEqual(imageRequests, [])
          await page.getByPlaceholder('请输入访问密码').fill('correct-password')
          await page.getByRole('button', { name: '验证', exact: true }).click()
        }
        await page.locator('.share-content img').waitFor()
        await page.getByRole('button', { name: '查看答案', exact: true }).click()
        await page.locator('.answer-value img').waitFor()
        const fields = ['.share-content', '.share-opt', '.answer-value', '.answer-explanation']
        for (let index = 0; index < fields.length; index++) {
          const field = page.locator(fields[index]).first()
          assert.equal(await field.locator('img').count(), 1)
          assert.equal(await field.locator('img').getAttribute('src'), freshImages[index])
          assert.equal(await field.locator('.katex').count(), 1)
          const order = await field.locator('.inline-question-text').evaluate(element => [...element.children].map(child => ({
            image: child.classList.contains('el-image'), text: child.textContent,
          })))
          assert.equal(order.length, 3)
          assert.ok(!order[0].image && order[0].text.includes('之前'), JSON.stringify(order))
          assert.ok(order[1].image, JSON.stringify(order))
          assert.ok(!order[2].image && order[2].text.includes('之后'), JSON.stringify(order))
          assert.ok(!(await field.textContent()).includes('{{img:'))
        }
        assert.equal((await page.locator('.share-opt').first().textContent()).match(/A\./g)?.length, 1)
        assert.equal(await page.locator('.answer-explanation script').count(), 0)
        assert.ok((await page.locator('.answer-explanation').textContent()).includes('<script>bad()</script>'))
        await page.waitForFunction(() => [...document.querySelectorAll('.share-card img')].every(img => img.complete && img.naturalWidth > 0))
        assert.deepEqual(errors, [])
        assert.equal(protectedShare ? authorizations : reads, 2, 'reveal obtains a newly authorized question')
        if (screenshotRoot) {
          mkdirSync(screenshotRoot, { recursive: true })
          await page.locator('.share-card').screenshot({ path: path.join(screenshotRoot, protectedShare ? 'password-verified.png' : 'public.png') })
        }
      } finally { await context.close() }
    })
  } finally { await browser?.close(); await vite.close(); rmSync(temp, { recursive: true, force: true }) }
})
