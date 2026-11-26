import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, readdirSync, realpathSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import net from 'node:net'
import { spawn } from 'node:child_process'
import { randomBytes, randomUUID, createHash } from 'node:crypto'
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { clickMoreAction } from './headerActions.mjs'

const backend = path.resolve('../backend')
const evidence = path.resolve(process.env.EXCHANGE_SCREENSHOTS)
const wait = ms => new Promise(resolve => setTimeout(resolve, ms))
const fixtures = []
async function start(source) {
  const root = mkdtempSync(path.join(os.tmpdir(), 'exchange-ui-'))
  writeFileSync(path.join(root, '.exchange-ui-fixture'), 'owned')
  const socket = net.createServer()
  await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve))
  const port = socket.address().port
  await new Promise(resolve => socket.close(resolve))
  const password = randomBytes(20).toString('hex')
  const env = { ...process.env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1',
    PYTHONPATH: [backend, path.join(backend, 'venv/Lib/site-packages')].join(path.delimiter),
    SECRET_KEY: randomBytes(32).toString('hex'), INITIAL_ADMIN_PASSWORD: password }
  const processHandle = spawn(process.env.QB_TEST_PYTHON, [path.join(backend, 'tests/exchange_ui_server.py'),
    '--root', root, '--port', String(port), ...(source ? ['--source'] : [])],
    { cwd: root, env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] })
  let output = ''
  processHandle.stdout.on('data', data => { output += data })
  processHandle.stderr.on('data', data => { output += data })
  const fixture = { root, processHandle, base: `http://127.0.0.1:${port}`, exited: new Promise(resolve => processHandle.once('exit', resolve)) }
  fixtures.push(fixture)
  let ready = false
  for (let i = 0; i < 200; i++) {
    if (processHandle.exitCode !== null) throw new Error(output)
    try { ready = (await fetch(fixture.base + '/api/health')).ok } catch {}
    if (ready) break
    await wait(100)
  }
  assert.ok(ready, output)
  const response = await fetch(fixture.base + '/api/auth/login', { method: 'POST',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username: 'exchange-test', password }) })
  assert.equal(response.status, 200, await response.clone().text())
  fixture.login = (await response.json()).data
  fixture.api = async (endpoint, body) => {
    const response = await fetch(fixture.base + '/api' + endpoint, { method: body ? 'POST' : 'GET',
      headers: { Authorization: `Bearer ${fixture.login.token.access_token}`, 'Content-Type': 'application/json' },
      body: body && JSON.stringify(body) })
    assert.ok(response.ok, await response.clone().text())
    return (await response.json()).data
  }
  return fixture
}

let browser, vite
try {
  mkdirSync(evidence, { recursive: true })
  const source = await start(true)
  const target = await start(false)
  assert.equal((await target.api('/questions/')).total, 0)
  const task = await source.api('/exports/tasks', { request_id: randomUUID(), format: 'qbank', selection: { scope: 'all' } })
  let result
  for (let i = 0; i < 300; i++) {
    result = await source.api('/exports/tasks/' + task.id)
    if (['succeeded', 'failed', 'cancelled'].includes(result.status)) break
    await wait(100)
  }
  assert.equal(result.status, 'succeeded', JSON.stringify(result))
  const download = await fetch(source.base + '/api/exports/tasks/' + task.id + '/download', {
    headers: { Authorization: `Bearer ${source.login.token.access_token}` } })
  assert.equal(download.status, 200)
  const payload = Buffer.from(await download.arrayBuffer())
  const file = path.join(evidence, 'real-roundtrip.qbank')
  writeFileSync(file, payload)
  vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] },
    proxy: { '/api': { target: target.base }, '/uploads': { target: target.base } } } })
  await vite.listen()
  browser = await chromium.launch({ headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  page.setDefaultTimeout(15000)
  await page.addInitScript(login => {
    localStorage.setItem('auth_token', login.token.access_token)
    localStorage.setItem('auth_user', JSON.stringify(login.user))
  }, target.login)
  await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`)
  await clickMoreAction(page, '题库包')
  const dialog = page.getByRole('dialog', { name: '导入题库包', exact: true })
  await dialog.getByLabel('选择题库包').setInputFiles(file)
  await dialog.getByText('6 道题目', { exact: false }).waitFor()
  await page.waitForTimeout(400)
  await page.screenshot({ path: path.join(evidence, 'real-preview.png'), animations: 'disabled' })
  await page.setViewportSize({ width: 390, height: 844 })
  const bounds = await dialog.boundingBox()
  assert.ok(bounds.x >= 0 && bounds.x + bounds.width <= 391)
  await page.screenshot({ path: path.join(evidence, 'real-preview-narrow.png'), animations: 'disabled' })
  await page.setViewportSize({ width: 1440, height: 1000 })
  await dialog.getByRole('button', { name: '确认导入', exact: true }).click()
  await dialog.getByText('已导入 6 道题目', { exact: false }).waitFor()
  await page.screenshot({ path: path.join(evidence, 'real-success.png'), animations: 'disabled' })
  await dialog.getByRole('button', { name: '关闭', exact: true }).click()
  await dialog.waitFor({ state: 'hidden' })
  const data = await target.api('/questions/')
  assert.equal(data.total, 6)
  assert.deepEqual(data.items.map(q => q.type).sort(), [1, 2, 3, 4, 5, 5])
  assert.equal(data.items.filter(q => q.answer_status === 'unknown').length, 1)
  const hashes = fixture => readdirSync(path.join(fixture.root, 'uploads'), { recursive: true, withFileTypes: true })
    .filter(item => item.isFile()).map(item => createHash('sha256').update(readFileSync(path.join(item.parentPath, item.name))).digest('hex')).sort()
  assert.deepEqual(hashes(source), hashes(target))
  assert.equal(hashes(target).length, 1)
  await page.screenshot({ path: path.join(evidence, 'real-imported-list.png'), animations: 'disabled' })
  await clickMoreAction(page, '记录')
  const history = page.getByRole('dialog', { name: '导入记录', exact: true })
  await history.getByText('real-roundtrip.qbank', { exact: true }).waitFor()
  await history.getByRole('button', { name: '查看明细', exact: true }).click()
  await history.getByText('来源：题库包', { exact: true }).waitFor()
  await page.screenshot({ path: path.join(evidence, 'real-history.png'), animations: 'disabled' })
  assert.deepEqual(errors, [])
  console.log(JSON.stringify({ passed: true, question_count: data.total, unknown_count: 1, images: hashes(target),
    source_sha256: createHash('sha256').update(payload).digest('hex'), fixtures: fixtures.map(f => f.root) }))
} finally {
  await browser?.close()
  await vite?.close()
  for (const fixture of fixtures) {
    if (fixture.processHandle.exitCode === null) fixture.processHandle.kill('SIGTERM')
    await fixture.exited
  }
}
