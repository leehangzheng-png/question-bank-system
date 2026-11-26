import assert from 'node:assert/strict'
import { mkdirSync } from 'node:fs'
import { test } from 'node:test'
import path from 'node:path'
import { chromium } from 'playwright'
import { createServer } from 'vite'

test('CSV preview shows invalid source rows and keeps manual options at confirmation', async () => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0 } })
  await vite.listen()
  const port = vite.httpServer.address().port
  let browser
  try {
    browser = await chromium.launch({ headless: true })
    const page = await browser.newPage({ viewport: { width: 1440, height: 960 } })
    page.setDefaultTimeout(5000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'preview-test-token')
      localStorage.setItem('auth_user', JSON.stringify({ username: 'tester', role: 'admin' }))
    })
    let previewUrl
    let confirmBody
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      let data = []
      if (url.pathname.endsWith('/questions/')) data = { items: [], total: 0, page: 1, page_size: 10 }
      if (url.pathname.endsWith('/imports/preview')) {
        previewUrl = url
        data = {
          filename: 'sample.csv', format: 'csv', total_count: 1,
          source_fingerprint: 'a'.repeat(64),
          duplicate_count: 0, duplicates: [], parse_error_count: 1,
          parse_errors: [{ row: 3, reason: '题目内容为空' }],
          items: [{ token: 'row_2', row: 2, type: 1, subject_id: null,
            difficulty: 3, content: 'Good question', content_full: 'Good question',
            options: ['A', 'B'], answer: 'A', explanation: null,
            image_count: 0, content_hash: 'hash', is_duplicate: false }],
        }
      }
      if (url.pathname.endsWith('/imports/confirm')) {
        confirmBody = route.request().postData()
        data = { import_id: 1, filename: 'sample.csv', format: 'csv',
          total: 2, success: 1, fail: 1, duplicates_skipped: 0,
          errors: [{ row: 3, reason: '题目内容为空' }] }
      }
      await route.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ code: 0, msg: 'ok', data }) })
    })

    await page.goto(`http://127.0.0.1:${port}/questions`)
    await page.getByRole('button', { name: '导入', exact: true }).click()
    await page.getByText('文件导入', { exact: true }).click()
    const dialog = page.locator('.el-dialog')
    await dialog.locator('label').filter({ hasText: 'CSV 编码' }).locator('.el-select').click()
    await page.getByText('GBK', { exact: true }).last().click()
    await dialog.locator('label').filter({ hasText: 'CSV 分隔符' }).locator('.el-select').click()
    await page.getByText('分号 (;)', { exact: true }).last().click()
    await page.keyboard.press('Escape')
    const screenshotDir = path.resolve('../../.superpowers/sdd/2026-09-30-imp13')
    mkdirSync(screenshotDir, { recursive: true })
    await page.screenshot({ path: path.join(screenshotDir, 'file-upload-options.png') })
    await dialog.locator('input[type="file"][accept=".xlsx,.csv,.json,.docx"]').setInputFiles({
      name: 'sample.csv', mimeType: 'text/csv', buffer: Buffer.from('content;answer\nQ;A\n'),
    })
    await dialog.getByText('第 3 行/项：题目内容为空').waitFor()
    await dialog.getByText('有效', { exact: true }).waitFor()
    assert.equal(previewUrl.searchParams.get('csv_encoding'), 'gbk')
    assert.equal(previewUrl.searchParams.get('csv_delimiter'), ';')
    await page.screenshot({ path: path.join(screenshotDir, 'file-preview-diagnostics.png') })
    await dialog.getByRole('button', { name: /确认导入/ }).click()
    await dialog.getByText('成功 1 条，失败 1 条').waitFor()
    assert.match(confirmBody, /name="csv_encoding"[\s\S]*?gbk/)
    assert.match(confirmBody, /name="csv_delimiter"[\s\S]*?;/)
    assert.match(confirmBody, /name="source_fingerprint"[\s\S]*?a{64}/)
  } finally {
    await browser?.close()
    await vite.close()
  }
})
