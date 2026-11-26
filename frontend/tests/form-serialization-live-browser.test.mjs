import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, writeFileSync, rmSync, realpathSync, readFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import net from 'node:net'
import { spawn, spawnSync } from 'node:child_process'
import { randomBytes, randomUUID } from 'node:crypto'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const backend = path.resolve(frontend, '../backend')
const screenshots = path.resolve(process.env.UI02_LIVE_SCREENSHOTS || path.join(os.tmpdir(), 'ui02-live-screenshots'))
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))

async function freePort() {
  const socket = net.createServer()
  await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve))
  const port = socket.address().port
  await new Promise(resolve => socket.close(resolve))
  return port
}

async function fixture() {
  const root = mkdtempSync(path.join(os.tmpdir(), 'ui02-live-'))
  writeFileSync(path.join(root, '.export-ui-fixture'), 'owned browser fixture')
  const python = process.env.QB_TEST_PYTHON || (process.platform === 'win32' ? '../backend/venv/Scripts/python.exe' : 'python')
  // Use the native interpreter PID, avoiding Windows venv redirector orphaning.
  const probe = spawnSync(python, ['-c', 'import sys,site,json;print(json.dumps([sys._base_executable,site.getsitepackages()]))'], { encoding: 'utf8' })
  assert.equal(probe.status, 0, probe.stderr)
  const [native, sites] = JSON.parse(probe.stdout.trim())
  const port = await freePort()
  const password = `Ui-${randomBytes(14).toString('hex')}`
  const env = { ...process.env, PYTHONPATH: [backend, ...sites].join(path.delimiter),
    PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1',
    SECRET_KEY: randomBytes(32).toString('hex'), INITIAL_ADMIN_PASSWORD: password }
  for (const key of Object.keys(env)) if (key.startsWith('COV_CORE_')) delete env[key]
  const server = spawn(native, [path.join(backend, 'tests/export_ui_server.py'), '--root', root, '--port', String(port)], {
    cwd: root, env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'],
  })
  const exited = new Promise(resolve => server.once('exit', resolve))
  const isExited = () => server.exitCode !== null || server.signalCode !== null
  let output = ''
  server.stdout.on('data', chunk => { output += chunk })
  server.stderr.on('data', chunk => { output += chunk })
  const base = `http://127.0.0.1:${port}`
  let vite, browser
  const close = async () => {
    await browser?.close()
    await vite?.close()
    if (!isExited()) {
      server.kill('SIGTERM')
      for (let i = 0; i < 50 && !isExited(); i++) await sleep(100)
      if (!isExited()) server.kill('SIGKILL')
    }
    await exited
    assert.ok(path.resolve(root).startsWith(path.resolve(os.tmpdir()) + path.sep))
    assert.ok(path.basename(root).startsWith('ui02-live-'))
    assert.equal(readFileSync(path.join(root, '.export-ui-fixture'), 'utf8'), 'owned browser fixture')
    rmSync(root, { recursive: true, force: true })
  }
  try {
    let ready = false
    for (let i = 0; i < 150; i++) {
      if (isExited()) throw new Error(`temporary backend exited: ${output}`)
      try { ready = (await fetch(`${base}/api/health`)).ok } catch {}
      if (ready) break
      await sleep(100)
    }
    assert.ok(ready, `temporary backend not ready: ${output}`)
    const users = []
    for (const username of ['export-ui-one', 'export-ui-two']) {
      const response = await fetch(`${base}/api/auth/login`, { method: 'POST',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username, password }) })
      assert.equal(response.status, 200)
      users.push((await response.json()).data)
    }
    vite = await createServer({ root: frontend, server: { host: '127.0.0.1', port: 0,
      allowedHosts: ['export-http.test'],
      fs: { allow: [frontend, realpathSync(path.join(frontend, 'node_modules'))] },
      proxy: { '/api': { target: base }, '/uploads': { target: base } } } })
    await vite.listen()
    const url = `http://127.0.0.1:${vite.httpServer.address().port}`
    browser = await chromium.launch({ headless: true })
    // Discover lazy login dependencies before auth-error scenarios can trigger HMR.
    const warmupContext = await browser.newContext()
    try {
      const warmupPage = await warmupContext.newPage()
      await warmupPage.goto(url + '/login')
      await warmupPage.getByPlaceholder('用户名', { exact: true }).waitFor()
      await warmupPage.waitForLoadState('networkidle')
    } finally { await warmupContext.close() }
    mkdirSync(screenshots, { recursive: true })
    return { root, base, url, httpUrl: url.replace('127.0.0.1', 'export-http.test'), browser, users, close,
      control: async (endpoint) => {
        const response = await fetch(base + endpoint, { method: 'POST',
          headers: { Authorization: `Bearer ${users[0].token.access_token}` } })
        const body = await response.json()
        assert.ok(response.ok, JSON.stringify(body))
        return body
      },
      api: async (endpoint, method = 'GET', body) => {
        const response = await fetch(base + '/api' + endpoint, { method,
          headers: { Authorization: `Bearer ${users[0].token.access_token}`, 'Content-Type': 'application/json' },
          body: body === undefined ? undefined : JSON.stringify(body) })
        const data = await response.json()
        assert.ok(response.ok, JSON.stringify(data))
        return data.data
      } }
  } catch (error) { await close(); throw error }
}


test('form edit persists cleared tags, remapped options and explicit false through the real API', async () => {
  const context = await fixture()
  let browserContext
  try {
    const subject = await context.api('/subjects/', 'POST', { name: 'UI02真实科目' })
    const tag = await context.api('/tags/', 'POST', { name: 'UI02真实标签' })
    const created = await context.api('/questions/', 'POST', { type: 2, subject_id: subject.id,
      content: 'UI02真实持久化题目', difficulty: 3, options: ['甲', '乙', '丙'], answer: ['A', 'C'], tag_ids: [tag.id] })
    browserContext = await context.browser.newContext({ viewport: { width: 1440, height: 960 } })
    const page = await browserContext.newPage()
    page.setDefaultTimeout(6000)
    await page.addInitScript(login => {
      localStorage.setItem('auth_token', login.token.access_token)
      localStorage.setItem('auth_user', JSON.stringify(login.user))
    }, context.users[0])
    await page.goto(context.url + '/questions')
    const row = page.locator('.el-table__row').filter({ hasText: 'UI02真实持久化题目' })
    const dialog = page.getByRole('dialog', { name: '编辑题目', exact: true })
    const open = async () => {
      await row.getByRole('button', { name: '编辑', exact: true }).click()
      await dialog.getByPlaceholder('输入题目内容。图片用 {{img:0}}、{{img:1}} 引用').waitFor()
      await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog button')].some(button => button.textContent.trim() === '保存' && !button.disabled))
    }
    const save = async () => {
      const pending = page.waitForResponse(response => response.request().method() === 'PUT'
        && new URL(response.url()).pathname === `/api/questions/${created.id}`)
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      const response = await pending
      assert.equal(response.status(), 200)
      await dialog.waitFor({ state: 'hidden' })
    }
    await open()
    await dialog.locator('.el-select').nth(1).locator('.el-tag__close').click()
    await dialog.getByRole('button', { name: '删除', exact: true }).nth(1).click()
    await save()
    const updated = await context.api(`/questions/${created.id}`)
    assert.deepEqual(updated.tags, [])
    assert.deepEqual(updated.options, ['甲', '丙'])
    assert.deepEqual(updated.answer, ['A', 'B'])
    await open()
    assert.equal(await dialog.locator('.el-select').nth(1).locator('.el-tag').count(), 0)
    assert.equal(await dialog.getByRole('checkbox', { name: 'A. 甲', exact: true }).isChecked(), true)
    assert.equal(await dialog.getByRole('checkbox', { name: 'B. 丙', exact: true }).isChecked(), true)
    await page.evaluate(async () => {
      const finite = document.getAnimations().filter(animation => animation.effect?.getTiming().iterations !== Infinity)
      await Promise.all(finite.map(animation => animation.finished.catch(() => {})))
    })
    await page.screenshot({ path: path.join(screenshots, 'tags-cleared-and-answer-remapped-after-reopen.png') })
    await dialog.getByText('判断', { exact: true }).click()
    await dialog.getByText('错', { exact: true }).click()
    await save()
    const judgment = await context.api(`/questions/${created.id}`)
    assert.equal(judgment.type, 3)
    assert.equal(judgment.answer, false)
    await open()
    assert.equal(await dialog.getByRole('radio', { name: '错', exact: true }).isChecked(), true)
  } finally { await browserContext?.close(); await context.close() }
})
