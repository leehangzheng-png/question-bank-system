import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { mkdirSync, realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const screenshotRoot = process.env.EXPLANATION_IMAGE_SCREENSHOTS
const reply = (route, data) => route.fulfill({ contentType: 'application/json',
  body: JSON.stringify({ code: 0, msg: 'ok', data }) })

test('question detail renders saved explanation images', async t => {
  const vite = await createServer({ root: frontend, server: { host: '127.0.0.1', port: 0,
    fs: { allow: [frontend, realpathSync(path.join(frontend, 'node_modules'))] } } })
  await vite.listen()
  const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
  const browser = await chromium.launch({ headless: true })
  const cases = [
    { name: 'only-explanation-images', content: '解析附图测试：说明规律', options: null,
      explanation: '根据下图分析 $x^2+1$：{{img:0}}，再次核对{{img:0}}。',
      images: ['q/1/explanation.png'], expected: [0, 0] },
    { name: 'three-fields-and-missing-reference', content: '解析附图测试：看图{{img:0}}',
      options: ['A. {{img:1}}', 'B. 文字'],
      explanation: '结合 $x^2+1$ 与{{img:2}}、{{img:0}}和{{img:2}}；缺图{{img:9}}。<script>bad()</script>',
      images: ['q/1/stem.png', 'q/1/option.png', 'q/1/explanation.png'], expected: [2, 0, 2] },
    { name: 'plain-explanation-control', content: '解析附图测试：纯文字对照', options: null,
      explanation: '纯文字解析与公式 $x^2+1$。', images: [], expected: [] },
  ]
  try {
    for (const scenario of cases) await t.test(scenario.name, async () => {
      const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } })
      const page = await context.newPage()
      page.setDefaultTimeout(6000)
      const errors = []
      page.on('pageerror', error => errors.push(String(error)))
      await page.addInitScript(() => {
        localStorage.setItem('auth_token', 'explanation-image-fixture')
        localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'reviewer', role: 'admin' }))
      })
      const question = { id: 1, type: scenario.options ? 1 : 5, difficulty: 3, subject_id: 1,
        answer: scenario.options ? 'A' : '规律', tags: [], created_at: '', updated_at: '', ...scenario }
      await page.route('**/api/**', async route => {
        const pathname = new URL(route.request().url()).pathname
        if (!pathname.startsWith('/api/')) return route.continue()
        let data = []
        if (pathname === '/api/questions/') data = { items: [question], total: 1, page: 1, page_size: 20 }
        if (pathname === '/api/questions/1') data = question
        if (pathname === '/api/subjects/tree') data = []
        if (pathname === '/api/exports/tasks') data = { items: [], total: 0 }
        await reply(route, data)
      })
      await page.route('**/uploads/**', route => route.fulfill({ contentType: 'image/svg+xml',
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="130"><rect width="300" height="130" fill="#eef2ff"/><path d="M30 100 L150 20 L270 100 Z" fill="none" stroke="#4f46e5" stroke-width="3"/></svg>' }))
      try {
        await page.goto(origin + '/questions')
        // 列表现在完整渲染题干：{{img:N}} 已换成图片，不能再拿占位符原文定位行
        const row = page.locator('.question-table-wrap .el-table__row').filter({ hasText: '解析附图测试' }).first()
        await row.getByText('解析附图测试', { exact: false }).first().click()
        const detail = page.getByRole('dialog', { name: '题目详情', exact: true })
        const explanation = detail.locator('.paper-explanation')
        await explanation.waitFor()
        const renderedImages = explanation.locator('img')
        assert.equal(await renderedImages.count(), scenario.expected.length)
        for (let i = 0; i < scenario.expected.length; i++) {
          assert.equal(await renderedImages.nth(i).getAttribute('src'), '/uploads/' + scenario.images[scenario.expected[i]])
        }
        await explanation.locator('.katex').waitFor()
        assert.ok(!(await explanation.textContent()).includes('{{img:'))
        if (scenario.name === 'three-fields-and-missing-reference') {
          assert.ok((await explanation.textContent()).includes('[图片9未上传]'))
          assert.ok((await explanation.textContent()).includes('<script>bad()</script>'))
          assert.equal(await explanation.locator('script').count(), 0)
        }
        await page.waitForFunction(() => [...document.querySelectorAll('.paper-explanation img')]
          .every(img => img.complete && img.naturalWidth > 0))
        assert.deepEqual(errors, [])
        if (screenshotRoot) {
          mkdirSync(screenshotRoot, { recursive: true })
          await detail.screenshot({ path: path.join(screenshotRoot, scenario.name + '.png') })
        }
      } finally { await context.close() }
    })
  } finally { await browser.close(); await vite.close() }
})
