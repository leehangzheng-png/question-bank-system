import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdirSync, realpathSync } from 'node:fs'
import { join } from 'node:path'
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { clickMoreAction } from './headerActions.mjs'

test('tag history exposes records beyond twenty and honest restoration boundaries', async t => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port
  const screenshot = async (page, name) => {
    const directory = process.env.TAG_HISTORY_SCREENSHOT_DIR
    if (!directory) return
    mkdirSync(directory, { recursive: true })
    await page.screenshot({ path: join(directory, name + '.png'), fullPage: true, animations: 'disabled' })
  }
  const open = async count => {
    const context = await browser.newContext({ viewport: { width: 1400, height: 950 } })
    const page = await context.newPage()
    page.setDefaultTimeout(5000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'history-test')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'tester', role: 'admin' }))
    })
    const reads = [], writes = [], errors = []
    let logs = Array.from({ length: count }, (_, index) => ({
      id: count - index, source_tag_id: 100 + count - index, source_name: `历史源${count - index}`,
      target_tag_id: 200, target_name: '保留标签', moved_count: index === count - 1 ? 0 : 2,
      created_at: '2026-11-19T05:00:00', undone_at: null,
      restore_scope: index >= 20 ? 'recorded_only' : 'source_snapshot',
      restore_count: index === count - 1 ? 0 : index >= 20 ? 2 : 3,
    }))
    page.on('pageerror', error => errors.push(error.message))
    const reply = (route, data) => route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ code: 0, msg: 'ok', data }) })
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname === '/api/tags/merges') {
        const offset = Number(url.searchParams.get('offset') || 0)
        const limit = Number(url.searchParams.get('limit') || 20)
        reads.push({ offset, limit })
        return reply(route, logs.slice(offset, offset + limit))
      }
      const undo = /^\/api\/tags\/merges\/(\d+)\/undo$/.exec(url.pathname)
      if (undo) {
        const id = Number(undo[1])
        writes.push(id)
        const log = logs.find(item => item.id === id)
        logs = logs.map(item => item.id === id ? { ...item, undone_at: '2026-11-19T05:30:00' } : item)
        return reply(route, { tag_id: 333, name: log.source_name, restored: log.restore_count,
          log: { ...log, undone_at: '2026-11-19T05:30:00' } })
      }
      return reply(route, [])
    })
    await page.goto(origin + '/questions')
    await page.locator('.subject-tree').waitFor().catch(async error => {
      throw new Error(`${error.message}\nPage errors: ${JSON.stringify(errors)}\nBody: ${await page.locator('body').innerText()}`)
    })
    await clickMoreAction(page, '标签')
    const dialog = page.getByRole('dialog', { name: '标签管理', exact: true })
    await dialog.getByRole('tab', { name: '合并记录' }).click()
    const table = dialog.getByTestId('merge-log-table')
    await table.locator('.el-table__row').first().waitFor()
    return { page, context, dialog, table, reads, writes, errors }
  }
  try {
    await t.test('twenty-one records remain reachable and old zero-move log warns before undo', async () => {
      const { page, context, dialog, table, reads, writes, errors } = await open(21)
      try {
        assert.equal(await table.locator('.el-table__row').count(), 20)
        const next = dialog.getByRole('button', { name: '下一页', exact: true })
        assert.equal(await next.count(), 1, '超过二十条记录必须能继续翻页')
        await next.click()
        // 等"第二页独有"的标记：历史源1 是 历史源10~19 的前缀，等它等于没等。
        await page.waitForFunction(() => document.querySelector('[data-testid="merge-log-table"]')
          ?.innerText.includes('历史恢复信息不完整'))
        assert.equal(await table.locator('.el-table__row').count(), 1)
        assert.equal(await next.isDisabled(), true)
        assert.ok(reads.some(read => read.offset === 20), '下一页请求必须读取旧记录')
        assert.match(await table.innerText(), /历史恢复信息不完整/)
        await screenshot(page, 'tag-history-page-two')
        await table.getByRole('button', { name: '撤销', exact: true }).click()
        const box = page.locator('.el-message-box')
        await box.waitFor()
        assert.match(await box.innerText(), /仅恢复已记录的 0 道题/)
        assert.match(await box.innerText(), /重叠题目.*无法恢复/)
        await box.getByRole('button', { name: '撤销', exact: true }).hover()
        await screenshot(page, 'tag-history-warning')
        await box.getByRole('button', { name: '撤销', exact: true }).click()
        await page.waitForFunction(() => document.querySelector('[data-testid="merge-log-table"]')?.innerText.includes('已撤销'))
        assert.deepEqual(writes, [1])
        assert.match(await table.innerText(), /历史源1/, '撤销后保留当前历史页')
        assert.equal(await table.getByRole('button', { name: '撤销', exact: true }).isDisabled(), true)
        await dialog.getByRole('button', { name: '上一页', exact: true }).click()
        await table.getByText('历史源21', { exact: true }).waitFor()
        assert.equal(await table.locator('.el-table__row').count(), 20)
        assert.deepEqual(errors, [])
      } finally { await context.close() }
    })
    await t.test('recorded-only and complete snapshots use their own counts in confirmation', async () => {
      const { page, context, dialog, table } = await open(22)
      try {
        await table.locator('.el-table__row').first().getByRole('button', { name: '撤销' }).click()
        const box = page.locator('.el-message-box')
        await box.waitFor()
        assert.match(await box.innerText(), /合并前记录的 3 道题/)
        assert.doesNotMatch(await box.innerText(), /历史恢复信息不完整/)
        await box.getByRole('button', { name: '取消', exact: true }).click()
        await dialog.getByRole('button', { name: '下一页', exact: true }).click()
        await table.getByText('历史源2', { exact: true }).waitFor()
        await table.locator('.el-table__row').first().getByRole('button', { name: '撤销' }).click()
        await box.waitFor()
        assert.match(await box.innerText(), /仅恢复已记录的 2 道题/)
        await box.getByRole('button', { name: '取消', exact: true }).click()
      } finally { await context.close() }
    })
  } finally {
    await browser.close()
    await vite.close()
  }
})
