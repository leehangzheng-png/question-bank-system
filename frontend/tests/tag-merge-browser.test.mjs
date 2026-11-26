import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { clickMoreAction } from './headerActions.mjs'

/**
 * 标签治理：疑似重复 → 人工确认 → 合并 → 可撤销。
 *
 * 为什么必须人工确认：合并会静默改掉题目上的标签，而「一元一次不等式」和「一元一次不等式组」
 * 只差一个词，含义却是两回事。页面只提供证据（各有多少题、相似度），动手的是人。
 */
const CANDIDATES = [
  { source: { id: 8, name: '知识点:全等三角形性质', count: 84 },
    target: { id: 7, name: '知识点:全等三角形的性质', count: 165 }, reason: 'similar', score: 0.93 },
  { source: { id: 12, name: '知识点:角平分线性质', count: 36 },
    target: { id: 11, name: '知识点:角平分线的性质', count: 133 }, reason: 'similar', score: 0.92 },
]

test('tag merge candidates can be merged, ignored and undone', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port
  const contexts = []

  const open = async (role = 'admin') => {
    const context = await browser.newContext({viewport: {width: 1400, height: 950}})
    contexts.push(context)
    const page = await context.newPage()
    page.setDefaultTimeout(8000)
    await page.addInitScript((user) => {
      localStorage.setItem('auth_token', 'tag-test')
      localStorage.setItem('auth_user', JSON.stringify(user))
      localStorage.removeItem('qbank:tag-merge-ignored:v1')
    }, {id: 1, username: 'tester', role})
    const writes = []
    const errors = []
    let merges = []
    page.on('pageerror', e => errors.push(e.message))
    const reply = (route, data) => route.fulfill({status: 200, contentType: 'application/json',
      body: JSON.stringify({code: 0, msg: 'ok', data})})
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      const method = route.request().method()
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname === '/api/tags/' && method === 'GET') {
        return reply(route, [{id: 7, name: '知识点:全等三角形的性质', created_at: '2026-11-16T00:00:00'},
                             {id: 8, name: '知识点:全等三角形性质', created_at: '2026-11-16T00:00:00'}])
      }
      if (url.pathname === '/api/tags/merge-candidates') return reply(route, CANDIDATES)
      if (url.pathname === '/api/tags/merges' && method === 'GET') return reply(route, merges)
      if (url.pathname === '/api/tags/merge' && method === 'POST') {
        const body = route.request().postDataJSON()
        writes.push(['POST', '/api/tags/merge', body])
        const candidate = CANDIDATES.find(item => item.source.id === body.source_id)
        const log = {id: 501, source_tag_id: body.source_id, source_name: candidate.source.name,
          target_tag_id: body.target_id, target_name: candidate.target.name, moved_count: 84,
          created_at: '2026-11-16T15:10:00', undone_at: null}
        merges = [log]
        return reply(route, {log, moved: 84})
      }
      if (/^\/api\/tags\/merges\/\d+\/undo$/.test(url.pathname) && method === 'POST') {
        writes.push(['POST', url.pathname])
        merges = merges.map(log => ({...log, undone_at: '2026-11-16T15:20:00'}))
        return reply(route, {tag_id: 8, name: '知识点:全等三角形性质', restored: 84})
      }
      return reply(route, [])
    })
    return {page, writes, errors, merges: () => merges}
  }

  const openDialog = async page => {
    await clickMoreAction(page, '标签')
    const dialog = page.getByRole('dialog', {name: '标签管理', exact: true})
    await dialog.waitFor()
    return dialog
  }

  try {
    const admin = await open('admin')
    try {
      await admin.page.goto(origin + '/questions')
      await admin.page.locator('.subject-tree').waitFor()
      const dialog = await openDialog(admin.page)
      await dialog.getByText('已有标签', {exact: true}).count()   // 标签列表默认可见
      await dialog.getByRole('tab', {name: '疑似重复'}).click()
      const table = dialog.locator('[data-testid="candidate-table"]')
      await table.locator('.el-table__row').first().waitFor()

      const rows = await table.locator('.el-table__row').count()
      assert.equal(rows, 2)
      const first = await table.locator('.el-table__row').first().innerText()
      assert.match(first, /知识点:全等三角形的性质/)
      assert.match(first, /165 题/)
      assert.match(first, /知识点:全等三角形性质/)
      assert.match(first, /0\.93/)
      assert.match(await dialog.locator('[data-testid="candidate-count"]').innerText(), /候选 2 组/)

      // 忽略是本地降噪：行消失、计数变化、刷新后仍然记住
      await table.locator('.el-table__row').first().getByRole('button', {name: '忽略'}).click()
      await admin.page.waitForFunction(() => document.querySelectorAll('[data-testid="candidate-table"] .el-table__row').length === 1)
      assert.equal(await admin.page.evaluate(() => localStorage.getItem('qbank:tag-merge-ignored:v1')),
        JSON.stringify(['知识点:全等三角形性质|知识点:全等三角形的性质']))
      await dialog.getByText('显示已忽略').click()
      await admin.page.waitForFunction(() => document.querySelectorAll('[data-testid="candidate-table"] .el-table__row').length === 2)
      await dialog.getByText('显示已忽略').click()

      // 合并：确认框要说清并到哪、删掉谁
      const remaining = table.locator('.el-table__row').first()
      await remaining.getByRole('button', {name: '合并'}).click()
      const box = admin.page.locator('.el-message-box')
      await box.waitFor()
      assert.match(await box.innerText(), /并到「知识点:角平分线的性质」/)
      await box.getByRole('button', {name: '合并', exact: true}).click()
      await admin.page.waitForFunction(() => document.querySelectorAll('[data-testid="candidate-table"] .el-table__row').length === 0)
      assert.deepEqual(admin.writes[0], ['POST', '/api/tags/merge', {source_id: 12, target_id: 11}])

      // 合并记录里能撤销，撤销后卡片变成「已撤销」
      await dialog.getByRole('tab', {name: '合并记录'}).click()
      const logTable = dialog.locator('[data-testid="merge-log-table"]')
      await logTable.locator('.el-table__row').first().waitFor()
      assert.match(await logTable.innerText(), /知识点:角平分线性质/)
      assert.match(await logTable.innerText(), /已生效/)
      await logTable.locator('.el-table__row').first().getByRole('button', {name: '撤销'}).click()
      const undoBox = admin.page.locator('.el-message-box')
      await undoBox.waitFor()
      await undoBox.getByRole('button', {name: '撤销', exact: true}).click()
      await admin.page.waitForFunction(() => document.querySelector('[data-testid="merge-log-table"]')?.innerText.includes('已撤销'))
      assert.deepEqual(admin.writes[1], ['POST', '/api/tags/merges/501/undo'])
      assert.equal(await logTable.locator('.el-table__row').first().getByRole('button', {name: '撤销'}).isDisabled(), true)
      assert.deepEqual(admin.errors, [])
    } finally { await admin.page.context().close() }

    await t.test('non-admin cannot see the merge tabs', async () => {
      const editor = await open('editor')
      try {
        await editor.page.goto(origin + '/questions')
        await editor.page.locator('.subject-tree').waitFor()
        const dialog = await openDialog(editor.page)
        assert.equal(await dialog.getByRole('tab', {name: '疑似重复'}).count(), 0)
        assert.equal(await dialog.getByRole('tab', {name: '合并记录'}).count(), 0)
        assert.deepEqual(editor.writes, [])
      } finally { await editor.page.context().close() }
    })
  } finally {
    for (const context of contexts) await context.close()
    await browser.close()
    await vite.close()
  }
})
