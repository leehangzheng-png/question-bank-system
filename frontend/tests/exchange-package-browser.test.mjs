import assert from 'node:assert/strict'
import { clickMoreAction, moreActionNames } from './headerActions.mjs'
import { mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const reply = (route, data, status = 200) => route.fulfill({ status, contentType: 'application/json',
  body: JSON.stringify({ code: status === 200 ? 0 : status, msg: status === 200 ? '成功' : '导入失败，请重试', data }) })
const preview = { filename: 'library.qbank', source_fingerprint: 'a'.repeat(64), question_count: 6,
  subject_count: 2, tag_count: 1, image_count: 1, unknown_count: 1 }
const upload = name => ({ name, mimeType: 'application/zip', buffer: Buffer.from('isolated mock package') })

async function setup(run, role = 'admin') {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(5000)
    // 首个页面要现编译该路由的模块链，CI 冷启动会超过元素等待用的 5s；
    // 只放宽"导航"这一项，元素断言仍按 5s。
    page.setDefaultNavigationTimeout(20000)
    await page.addInitScript(role => {
      localStorage.setItem('auth_token', 'exchange-test')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'admin', role }))
    }, role)
    const state = { previews: 0, confirms: 0, questionReads: 0, requests: [], uploads: [] }
    let handler = async () => false
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname.startsWith('/api/exchange/')) state.uploads.push({
        type: route.request().headers()['content-type'], body: route.request().postData() })
      if (url.pathname === '/api/exchange/preview') state.previews++
      if (url.pathname === '/api/exchange/confirm') { state.confirms++; state.requests.push(route.request().postData()) }
      if (await handler(route, url)) return
      if (url.pathname === '/api/exchange/preview') return reply(route, preview)
      if (url.pathname === '/api/exchange/confirm') return reply(route, { import_id: 1, filename: 'library.qbank',
        format: 'qbank', total: 6, success: 6, fail: 0, duplicates_skipped: 0, backup_id: 1, errors: [] })
      if (url.pathname === '/api/subjects/tree') return reply(route, [])
      if (url.pathname === '/api/tags/' || url.pathname === '/api/subjects/') return reply(route, [])
      if (url.pathname === '/api/questions/') {
        state.questionReads++
        return reply(route, { items: [], total: 0, page: 1, page_size: 20 })
      }
      if (url.pathname === '/api/exports/tasks') return reply(route, { items: [], total: 0, page: 1, page_size: 20 })
      return reply(route, {})
    })
    await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`)
    await page.getByRole('button', { name: '导出', exact: true }).waitFor()
    await run({ page, state, intercept: fn => { handler = fn } })
  } finally { await browser.close(); await vite.close() }
}

test('EXP06 preview and import include fingerprint and refresh the list', () => setup(async ({ page, state }) => {
  await clickMoreAction(page, '题库包')
  const dialog = page.getByRole('dialog', { name: '导入题库包', exact: true })
  await dialog.getByLabel('选择题库包').setInputFiles(upload('library.qbank'))
  await dialog.getByText('6 道题目', { exact: false }).waitFor()
  await dialog.getByText('1 道答案未知', { exact: false }).waitFor()
  if (process.env.EXCHANGE_SCREENSHOTS) {
    mkdirSync(process.env.EXCHANGE_SCREENSHOTS, { recursive: true })
    await page.screenshot({ path: path.join(process.env.EXCHANGE_SCREENSHOTS, 'package-preview.png') })
  }
  const before = state.questionReads
  await dialog.getByRole('button', { name: '确认导入', exact: true }).click()
  await dialog.getByText('已导入 6 道题目', { exact: false }).waitFor()
  assert.equal(state.confirms, 1)
  assert.match(state.requests[0], /a{64}/)
  assert.equal(state.uploads.length, 2)
  for (const request of state.uploads) {
    assert.match(request.type, /^multipart\/form-data; boundary=/)
    assert.match(request.body, /filename="library.qbank"/)
    assert.match(request.body, /isolated mock package/)
  }
  await page.waitForFunction(() => document.querySelector('.el-message--success'))
  assert.ok(state.questionReads > before)
}))

test('EXP06 replacing a file invalidates its earlier preview', () => setup(async ({ page, state, intercept }) => {
  let finish
  intercept(async (route, url) => {
    if (url.pathname !== '/api/exchange/preview' || state.previews !== 1) return false
    finish = async () => { try { await reply(route, { ...preview, question_count: 99 }) } catch {} }
    return true
  })
  await clickMoreAction(page, '题库包')
  const dialog = page.getByRole('dialog', { name: '导入题库包', exact: true })
  await dialog.getByLabel('选择题库包').setInputFiles(upload('old.qbank'))
  await page.waitForTimeout(100)
  await dialog.getByLabel('选择题库包').setInputFiles(upload('new.qbank'))
  await dialog.getByText('6 道题目', { exact: false }).waitFor()
  await finish()
  assert.equal(await dialog.getByText('99 道题目', { exact: false }).count(), 0)
}))

test('EXP06 failed confirmation keeps the original package for retry', () => setup(async ({ page, state, intercept }) => {
  intercept(async (route, url) => {
    if (url.pathname !== '/api/exchange/confirm' || state.confirms !== 1) return false
    await reply(route, null, 503); return true
  })
  await clickMoreAction(page, '题库包')
  const dialog = page.getByRole('dialog', { name: '导入题库包', exact: true })
  await dialog.getByLabel('选择题库包').setInputFiles(upload('library.qbank'))
  await dialog.getByText('6 道题目', { exact: false }).waitFor()
  await dialog.getByRole('button', { name: '确认导入', exact: true }).click()
  await dialog.getByText('导入失败，请重试', { exact: true }).waitFor()
  await dialog.getByRole('button', { name: '确认导入', exact: true }).click()
  await dialog.getByText('已导入 6 道题目', { exact: false }).waitFor()
  assert.equal(state.confirms, 2)
}))

test('EXP06 ordinary users can export packages but cannot import them', () => setup(async ({ page }) => {
  assert.equal(await page.getByRole('button', { name: '题库包', exact: true }).count(), 0)
  await page.getByRole('button', { name: '导出', exact: true }).click()
  await page.getByText('题库包 (.qbank)', { exact: true }).click()
  assert.equal(await page.getByRole('radio', { name: '题库包 (.qbank)', exact: true }).isChecked(), true)
}, 'user'))

test('EXP06 invalid preview cannot enable confirmation and can be retried', () => setup(async ({ page, state, intercept }) => {
  intercept(async (route, url) => {
    if (url.pathname !== '/api/exchange/preview' || state.previews !== 1) return false
    await reply(route, { ...preview, source_fingerprint: 'bad' }); return true
  })
  await clickMoreAction(page, '题库包')
  const dialog = page.getByRole('dialog', { name: '导入题库包', exact: true })
  await dialog.getByLabel('选择题库包').setInputFiles(upload('library.qbank'))
  await dialog.getByText('题库包预览响应无效，请重新预览', { exact: true }).waitFor()
  assert.equal(await dialog.getByRole('button', { name: '确认导入', exact: true }).isDisabled(), true)
  await dialog.getByRole('button', { name: '重新预览', exact: true }).click()
  await dialog.getByText('6 道题目', { exact: false }).waitFor()
  assert.equal(state.confirms, 0)
}))

test('EXP06 closing a preview prevents late results from reopening confirmation', () => setup(async ({ page, intercept }) => {
  let finish
  const received = new Promise(resolve => intercept(async (route, url) => {
    if (url.pathname !== '/api/exchange/preview') return false
    finish = async () => { try { await reply(route, preview) } catch {} }
    resolve(); return true
  }))
  await clickMoreAction(page, '题库包')
  const dialog = page.getByRole('dialog', { name: '导入题库包', exact: true })
  await dialog.getByLabel('选择题库包').setInputFiles(upload('library.qbank'))
  await received
  await dialog.getByRole('button', { name: '关闭', exact: true }).click()
  await finish()
  await clickMoreAction(page, '题库包')
  assert.equal(await dialog.getByText('6 道题目', { exact: false }).count(), 0)
  assert.equal(await dialog.getByRole('button', { name: '确认导入', exact: true }).isDisabled(), true)
}))

test('EXP06 pending confirmation locks file and close controls', () => setup(async ({ page, state, intercept }) => {
  let finish
  const received = new Promise(resolve => intercept(async (route, url) => {
    if (url.pathname !== '/api/exchange/confirm') return false
    finish = () => reply(route, { import_id: 1, format: 'qbank', total: 6, success: 6, fail: 0 })
    resolve(); return true
  }))
  await clickMoreAction(page, '题库包')
  const dialog = page.getByRole('dialog', { name: '导入题库包', exact: true })
  await dialog.getByLabel('选择题库包').setInputFiles(upload('library.qbank'))
  await dialog.getByText('6 道题目', { exact: false }).waitFor()
  await dialog.getByRole('button', { name: '确认导入', exact: true }).click()
  await received
  assert.equal(await dialog.getByRole('button', { name: '关闭', exact: true }).isDisabled(), true)
  assert.equal(await dialog.getByLabel('选择题库包').isDisabled(), true)
  await page.keyboard.press('Escape')
  assert.equal(await dialog.isVisible(), true)
  await finish()
  await dialog.getByText('已导入 6 道题目', { exact: false }).waitFor()
  assert.equal(state.confirms, 1)
}))

test('EXP06 changing auth identity discards an in-flight preview', () => setup(async ({ page, state, intercept }) => {
  let finish
  const received = new Promise(resolve => intercept(async (route, url) => {
    if (url.pathname !== '/api/exchange/preview') return false
    finish = async () => { try { await reply(route, preview) } catch {} }
    resolve(); return true
  }))
  await clickMoreAction(page, '题库包')
  const dialog = page.getByRole('dialog', { name: '导入题库包', exact: true })
  await dialog.getByLabel('选择题库包').setInputFiles(upload('library.qbank'))
  await received
  await page.evaluate(() => {
    localStorage.setItem('auth_token', 'different-session')
    localStorage.setItem('auth_user', JSON.stringify({ id: 2, username: 'other', role: 'admin' }))
    window.dispatchEvent(new Event('auth-session-changed'))
  })
  await finish()
  assert.equal(await page.getByText('6 道题目', { exact: false }).count(), 0)
  assert.equal(state.confirms, 0)
}))

test('EXP06 uncertain package export requests survive page reload storage', () => setup(async ({ page }) => {
  const restored = await page.evaluate(async () => {
    const storage = await import('/src/utils/exportTaskStorage.ts')
    const request = { request_id: '11111111-1111-4111-8111-111111111111', format: 'qbank',
      selection: { scope: 'all' }, watermark: true }
    storage.savePendingExportTasks(1, { version: 1, requests: [request] })
    return storage.readPendingExportTasks(1).requests
  })
  assert.equal(restored.length, 1)
  assert.equal(restored[0].format, 'qbank')
}))

test('EXP04 answer filters and original export IDs survive reload and recovery', () => setup(async ({ page, intercept }) => {
  const sent = []
  intercept(async (route, url) => {
    if (url.pathname !== '/api/exports/tasks' || route.request().method() !== 'POST') return false
    sent.push(route.request().postDataJSON())
    await reply(route, { id: 'a'.repeat(32), status: 'succeeded' })
    return true
  })
  const requests = ['unknown', 'confirmed', 'invalid', null, 0].map((status, i) => ({
    request_id: `11111111-1111-4111-8111-11111111111${i}`, format: 'json', watermark: false,
    selection: { scope: 'filtered', filters: { answer_status: status, subject_id: 1 } },
  }))
  assert.equal(await page.evaluate(async requests => {
    const storage = await import('/src/utils/exportTaskStorage.ts')
    return storage.savePendingExportTasks(1, { version: 1, requests })
  }, requests), true)
  await page.reload()
  await page.evaluate(async () => {
    const { startRecovery } = await import('/tests/fixtures/exportRecovery.ts')
    const run = startRecovery(1)
    try { await run.finished } finally { run.stop() }
  })
  assert.deepEqual(sent, requests.slice(0, 2))
  const saved = await page.evaluate(() => JSON.parse(localStorage.getItem('export-tasks:v1:1')))
  assert.deepEqual(saved.requests, [])
}))

test('EXP06 old confirmation failure cannot notify or refresh a different account', () => setup(async ({ page, state, intercept }) => {
  let finish
  const received = new Promise(resolve => intercept(async (route, url) => {
    if (url.pathname !== '/api/exchange/confirm') return false
    finish = () => reply(route, null, 503)
    resolve(); return true
  }))
  await clickMoreAction(page, '题库包')
  const dialog = page.getByRole('dialog', { name: '导入题库包', exact: true })
  await dialog.getByLabel('选择题库包').setInputFiles(upload('library.qbank'))
  await dialog.getByText('6 道题目', { exact: false }).waitFor()
  await dialog.getByRole('button', { name: '确认导入', exact: true }).click()
  await received
  await page.evaluate(() => {
    localStorage.setItem('auth_token', 'different-session')
    localStorage.setItem('auth_user', JSON.stringify({ id: 2, username: 'other', role: 'admin' }))
    window.dispatchEvent(new Event('auth-session-changed'))
  })
  const before = state.questionReads
  const response = page.waitForResponse(r => r.url().endsWith('/exchange/confirm'))
  await finish()
  await response
  await page.waitForTimeout(200)
  assert.equal(await page.locator('.el-message--error').count(), 0)
  assert.equal(state.questionReads, before)
}))

test('EXP06 package audit records remain readable in import history', () => setup(async ({ page, intercept }) => {
  intercept(async (route, url) => {
    if (url.pathname !== '/api/imports/history') return false
    await reply(route, [{ id: 1, filename: 'library.qbank', format: 'qbank', total_count: 6,
      success_count: 6, fail_count: 0, backup_id: 1, owner_id: 1, source_digest: 'a'.repeat(64),
      source_kind: 'exchange', duplicates_skipped: 0, errors: [], created_at: '2026-10-22T12:00:00' }])
    return true
  })
  await clickMoreAction(page, '记录')
  const dialog = page.getByRole('dialog', { name: '导入记录', exact: true })
  await dialog.getByText('library.qbank', { exact: true }).waitFor()
  await dialog.getByRole('button', { name: '查看明细', exact: true }).click()
  await dialog.getByText('来源：题库包', { exact: true }).waitFor()
}))
