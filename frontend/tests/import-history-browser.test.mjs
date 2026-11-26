import assert from 'node:assert/strict'
import { clickMoreAction, moreActionNames } from './headerActions.mjs'
import { mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import { test } from 'node:test'
import { chromium } from 'playwright'
import { createServer } from 'vite'

for (const scenario of ['audit', 'legacy', 'empty']) test(`IMP16 history ${scenario}`, async () => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  let browser
  try {
    browser = await chromium.launch({ headless: true })
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(5000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'isolated-history-test')
      localStorage.setItem('auth_user', JSON.stringify({ username: 'tester', role: 'admin' }))
    })
    let reads = 0
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      let data = []
      if (url.pathname.endsWith('/questions/')) data = { items: [], total: 0, page: 1, page_size: 10 }
      if (url.pathname.endsWith('/imports/history')) {
        reads++
        assert.equal(url.search, '', 'history is an array endpoint without pagination')
        data = scenario === 'empty' ? [] : [{ id: 1, filename: scenario === 'legacy' ? '旧记录.csv' : '原始试题.csv',
          format: 'csv', total_count: 3, success_count: 1, fail_count: 1, created_at: '2026-10-12 10:30',
          owner_id: scenario === 'legacy' ? null : 9, backup_id: scenario === 'legacy' ? null : 81,
          duplicates_skipped: scenario === 'legacy' ? null : 1, source_kind: scenario === 'legacy' ? null : 'file',
          source_digest: scenario === 'legacy' ? null : 'ab'.repeat(32),
          errors: scenario === 'legacy' ? null : [{ row: 4, reason: '题目内容为空' }] }]
      }
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ code: 0, msg: 'ok', data }) })
    })
    await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`)
    await clickMoreAction(page, '记录')
    const dialog = page.getByRole('dialog', { name: '导入记录', exact: true })
    await dialog.waitFor()
    if (scenario === 'empty') await dialog.getByText('暂无数据', { exact: true }).waitFor()
    else {
      await dialog.getByText(scenario === 'legacy' ? '旧记录.csv' : '原始试题.csv', { exact: true }).waitFor()
      await dialog.getByRole('button', { name: '查看明细', exact: true }).click()
      if (scenario === 'legacy') {
        await dialog.getByText('错误清单：未记录', { exact: true }).waitFor()
        assert.ok((await dialog.innerText()).includes('来源：未记录'))
      } else {
        await dialog.getByText('第 4 行：题目内容为空', { exact: true }).waitFor()
        await dialog.getByText('ab'.repeat(32), { exact: true }).waitFor()
        assert.ok((await dialog.innerText()).includes('来源：原始文件'))
        assert.ok((await dialog.innerText()).includes('备份 ID：81'))
      }
      const screenshots = process.env.IMPORT_AUDIT_SCREENSHOTS
      if (screenshots) {
        mkdirSync(screenshots, { recursive: true })
        await page.evaluate(async () => { await Promise.all(document.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity).map(a => a.finished.catch(() => {}))) })
        await page.screenshot({ path: path.join(screenshots, `history-${scenario}.png`) })
      }
      await dialog.getByRole('button', { name: '收起明细', exact: true }).click()
      await dialog.getByRole('button', { name: '查看明细', exact: true }).waitFor()
    }
    assert.equal(reads, 1)
    assert.equal(await dialog.locator('.audit-details').count(), 0)
  } finally { await browser?.close(); await vite.close() }
})
