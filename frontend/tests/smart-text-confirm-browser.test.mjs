import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { chromium } from 'playwright'
import { createServer } from 'vite'

test('smart-text preview edits are submitted with their draft and stable token', async () => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0 } })
  await vite.listen()
  const port = vite.httpServer.address().port
  let browser
  try {
    browser = await chromium.launch({ headless: true })
    const page = await browser.newPage({ viewport: { width: 1440, height: 960 } })
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'preview-test-token')
      localStorage.setItem('auth_user', JSON.stringify({ username: 'tester', role: 'admin' }))
    })
    let confirmation
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      let data = []
      if (url.pathname.endsWith('/questions/')) data = { items: [], total: 0, page: 1, page_size: 10 }
      if (url.pathname.endsWith('/smart-parse')) data = {
        mode: 'ai', draft_id: 'd'.repeat(32), version: 1, total_count: 2, questions: [
          { index: 1, type: 5, type_name: '简答', difficulty: 3, content: '原题甲',
            content_full: '原题甲', options: null, answer: '甲', explanation: null,
            token: 'stable-a', uncertain: false },
          { index: 2, type: 2, type_name: '多选', difficulty: 3, content: '原题乙',
            content_full: '原题乙', options: ['A', 'B', 'C'], answer: ['A', 'C'], explanation: null,
            token: 'stable-b', uncertain: false },
        ],
      }
      if (url.pathname.endsWith('/smart-parse/confirm')) {
        confirmation = route.request().postDataJSON()
        data = { import_id: 5, filename: 'ai-smart-import', format: 'ai', total: 1, success: 1, fail: 0 }
      }
      await route.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ code: 0, msg: 'ok', data }) })
    })
    await page.goto(`http://127.0.0.1:${port}/questions`)
    await page.getByRole('button', { name: '导入', exact: true }).click()
    await page.locator('.el-dialog textarea').fill('1. 原题甲\n答案：甲\n2. 原题乙\n答案：乙')
    await page.getByRole('button', { name: /AI 智能解析/ }).click()
    await page.getByText('识别到 2 道题目').waitFor()
    const rows = page.locator('.el-dialog .el-table__body-wrapper tbody tr')
    await rows.nth(1).locator('.el-checkbox').click()
    await rows.nth(1).locator('.el-input__inner').first().fill('用户编辑的乙题')
    await page.screenshot({ path: path.resolve('../../.superpowers/sdd/2026-09-25-smart-text-draft-confirm/smart-text-preview.png') })
    await page.getByRole('button', { name: /确认导入（1 条）/ }).click()
    await page.getByText('成功导入 1 条').first().waitFor()
    assert.equal(confirmation.draft_id, 'd'.repeat(32))
    assert.equal(confirmation.version, 1)
    assert.equal(confirmation.questions.length, 1)
    assert.equal(confirmation.questions[0].token, 'stable-b')
    assert.equal(confirmation.questions[0].content_full, '用户编辑的乙题')
    assert.deepEqual(confirmation.questions[0].answer, ['A', 'C'])
  } finally {
    await browser?.close()
    await vite.close()
  }
})

test('quick mode falls back to review for an uncertain answer', async () => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0 } })
  await vite.listen()
  const port = vite.httpServer.address().port
  let browser
  try {
    browser = await chromium.launch({ headless: true })
    const page = await browser.newPage({ viewport: { width: 1440, height: 960 } })
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'preview-test-token')
      localStorage.setItem('auth_user', JSON.stringify({ username: 'tester', role: 'admin' }))
    })
    let confirmation
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      let data = []
      if (url.pathname.endsWith('/questions/')) data = { items: [], total: 0, page: 1, page_size: 10 }
      if (url.pathname.endsWith('/smart-parse')) data = {
        mode: 'ai', draft_id: 'd'.repeat(32), version: 1, total_count: 1, questions: [
          { index: 1, type: 1, type_name: '单选题', difficulty: 3, content: '未核验题',
            content_full: '未核验题', options: ['A. 甲', 'B. 乙'], answer: '',
            explanation: null, token: 'stable-uncertain', uncertain: true },
        ],
      }
      if (url.pathname.endsWith('/smart-parse/confirm')) {
        confirmation = route.request().postDataJSON()
        data = { import_id: 6, filename: 'ai-smart-import', format: 'ai', total: 1, success: 1, fail: 0 }
      }
      await route.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ code: 0, msg: 'ok', data }) })
    })
    await page.goto(`http://127.0.0.1:${port}/questions`)
    await page.getByRole('button', { name: '导入', exact: true }).click()
    await page.getByText('快速录入（仅无警告且答案明确时自动导入）').click()
    await page.locator('.el-dialog textarea').fill('1. 未核验题\nA. 甲 B. 乙')
    await page.getByRole('button', { name: /AI 智能解析/ }).click()
    await page.getByText('识别到 1 道题目').waitFor()
    assert.equal(confirmation, undefined)
    const row = page.locator('.el-dialog .el-table__body-wrapper tbody tr').first()
    await row.locator('.el-checkbox').first().click()
    await row.locator('.el-input__inner').nth(1).fill('A')
    await page.getByText('已人工核验答案').click()
    await page.screenshot({ path: path.resolve('../../.superpowers/sdd/2026-09-25-smart-text-draft-confirm/imp11-review.png') })
    await page.getByRole('button', { name: /确认导入（1 条）/ }).click()
    await page.getByText('成功导入 1 条').first().waitFor()
    assert.equal(confirmation.questions[0].answer, 'A')
    assert.equal(confirmation.questions[0].answer_reviewed, true)
  } finally {
    await browser?.close()
    await vite.close()
  }
})
