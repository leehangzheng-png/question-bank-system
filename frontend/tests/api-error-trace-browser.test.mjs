import assert from 'node:assert/strict'
import { clickMoreAction, moreActionNames } from './headerActions.mjs'
import { mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const trace = '18b3e038-67d0-4861-9333-568610549bef'
async function setup(run) {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } })
    await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/login`)
    await page.getByPlaceholder('用户名', { exact: true }).waitFor()
    await run(page)
  } finally { await browser.close(); await vite.close() }
}

async function request(page, config = {}) {
  return page.evaluate(async config => {
    const { default: client } = await import('/src/api/client.ts')
    try { await client.get('/trace-fixture', config); return null }
    catch (error) { return error.message }
  }, config)
}

for (const mode of ['http', 'application', 'blob', 'body-fallback']) {
  test(`API01 ${mode} errors include reason and request ID`, () => setup(async page => {
    await page.route('**/api/trace-fixture', route => route.fulfill({ status: mode === 'application' ? 200 : 503,
      headers: mode === 'body-fallback' ? {} : { 'X-Request-ID': trace }, contentType: 'application/json',
      body: JSON.stringify({ code: 503, msg: '临时不可用，请重试', data: null, request_id: mode === 'body-fallback' ? trace : undefined }) }))
    const message = await request(page, mode === 'blob' ? { responseType: 'blob' } : {})
    assert.match(message, /临时不可用，请重试/)
    assert.ok(message.includes(trace))
    await page.locator('.el-message--error').filter({ hasText: trace }).waitFor()
    if (mode === 'http' && process.env.API_TRACE_SCREENSHOTS) {
      mkdirSync(process.env.API_TRACE_SCREENSHOTS, { recursive: true })
      await page.screenshot({ path: path.join(process.env.API_TRACE_SCREENSHOTS, 'trace-error.png'), animations: 'disabled' })
    }
  }))
}

test('API01 proxy HTML never replaces the useful fallback error', () => setup(async page => {
  await page.route('**/api/trace-fixture', route => route.fulfill({ status: 502,
    headers: { 'X-Request-ID': trace }, contentType: 'text/html', body: '<html>private proxy diagnostic</html>' }))
  const message = await request(page)
  assert.match(message, /502/)
  assert.ok(message.includes(trace))
  assert.ok(!message.includes('private proxy'))
}))

test('API01 invalid trace values are not displayed or interpreted as markup', () => setup(async page => {
  await page.route('**/api/trace-fixture', route => route.fulfill({ status: 400,
    headers: { 'X-Request-ID': '<img src=x onerror=alert(1)>' }, contentType: 'application/json',
    body: JSON.stringify({ code: 400, msg: '文件无效', request_id: 'secret-not-an-id' }) }))
  const message = await request(page)
  assert.equal(message, '文件无效')
}))

test('API01 suppressed stale errors do not display trace notifications', () => setup(async page => {
  await page.route('**/api/trace-fixture', route => route.fulfill({ status: 503,
    headers: { 'X-Request-ID': trace }, contentType: 'application/json', body: JSON.stringify({ code: 503, msg: '旧失败' }) }))
  await page.evaluate(async () => {
    const { default: client } = await import('/src/api/client.ts')
    try { await client.get('/trace-fixture', { shouldReportError: () => false }) } catch {}
  })
  assert.equal(await page.locator('.el-message--error').count(), 0)
}))

test('API01 persistent import errors retain the request number', () => setup(async page => {
  await page.evaluate(() => {
    localStorage.setItem('auth_token', 'trace-fixture')
    localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'admin', role: 'admin' }))
  })
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url())
    if (!url.pathname.startsWith('/api/')) return route.continue()
    if (url.pathname === '/api/exchange/preview') return route.fulfill({ status: 400,
      headers: { 'X-Request-ID': trace }, contentType: 'application/json',
      body: JSON.stringify({ code: 400, msg: '文件校验失败', data: null }) })
    const data = url.pathname === '/api/questions/' ? { items: [], total: 0, page: 1, page_size: 20 } : []
    return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ code: 0, msg: '成功', data }) })
  })
  await page.goto(new URL('/questions', page.url()).href)
  await clickMoreAction(page, '题库包')
  const dialog = page.getByRole('dialog', { name: '导入题库包', exact: true })
  await dialog.getByLabel('选择题库包').setInputFiles({ name: 'fixture.qbank', mimeType: 'application/zip', buffer: Buffer.from('test') })
  await dialog.locator('.el-alert').filter({ hasText: trace }).waitFor({ timeout: 4000 })
  assert.match(await dialog.locator('.el-alert').innerText(), /文件校验失败/)
  if (process.env.API_TRACE_SCREENSHOTS) {
    await page.screenshot({ path: path.join(process.env.API_TRACE_SCREENSHOTS, 'persistent-error.png'), animations: 'disabled' })
  }
}))

for (const mode of ['network', 'timeout']) {
  test(`API01 ${mode} has a useful cause without a fabricated trace`, () => setup(async page => {
    let pending
    await page.route('**/api/trace-fixture', route => {
      if (mode === 'network') return route.abort('connectionrefused')
      pending = route
    })
    const message = await request(page, { timeout: 100 })
    if (pending) { try { await pending.abort() } catch {} }
    assert.equal(message, mode === 'network' ? '网络连接失败，请检查连接后重试' : '请求超时，请稍后重试')
    assert.ok(!message.includes('请求编号'))
  }))
}
