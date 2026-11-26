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
const screenshots = path.resolve(process.env.ASSET_LIVE_SCREENSHOTS || path.join(os.tmpdir(), 'ui02-live-screenshots'))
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



test('uploaded image survives form save and reopening through the real API', async () => {
  const context = await fixture()
  let browserContext
  try {
    const created = await context.api('/questions/', 'POST', { type: 3, subject_id: 1,
      content: '图片保存浏览器回归', difficulty: 3, answer: true, images: [] })
    browserContext = await context.browser.newContext({ viewport: { width: 1440, height: 960 } })
    const page = await browserContext.newPage()
    page.setDefaultTimeout(6000)
    await page.route('**/uploads/**', route => route.continue())
    await page.addInitScript(login => {
      localStorage.setItem('auth_token', login.token.access_token)
      localStorage.setItem('auth_user', JSON.stringify(login.user))
    }, context.users[0])
    await page.goto(context.url + '/questions')
    const row = page.locator('.el-table__row').filter({ hasText: '图片保存浏览器回归' })
    const dialog = page.getByRole('dialog', { name: '编辑题目', exact: true })
    const open = async () => {
      await row.getByRole('button', { name: '编辑', exact: true }).click()
      await dialog.getByPlaceholder('输入题目内容。图片用 {{img:0}}、{{img:1}} 引用').waitFor()
      await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog button')]
        .some(button => button.textContent.trim() === '保存' && !button.disabled))
    }
    await open()
    const upload = page.waitForResponse(response => response.request().method() === 'POST'
      && /\/api\/images\/drafts\/[^/]+\/upload$/.test(new URL(response.url()).pathname))
    const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEUlEQVR4nGP8z4AATEhsPBwAM9EBBzDn4UwAAAAASUVORK5CYII=', 'base64')
    await dialog.locator('input[type=file]').setInputFiles({ name: 'image.png', mimeType: 'image/png', buffer: png })
    const uploaded = await upload
    assert.equal(uploaded.status(), 200)
    const image = (await uploaded.json()).data.path
    await dialog.locator('.image-thumb').waitFor()
    const saved = page.waitForResponse(response => response.request().method() === 'PUT'
      && new URL(response.url()).pathname === `/api/questions/${created.id}`)
    await dialog.getByRole('button', { name: '保存', exact: true }).click()
    assert.equal((await saved).status(), 200)
    await dialog.waitFor({ state: 'hidden' })
    assert.deepEqual((await context.api(`/questions/${created.id}`)).images, [image])
    await open()
    await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog .image-thumb')]
      .some(image => image.complete && image.naturalWidth > 0))
    assert.equal(await dialog.locator('.image-thumb').count(), 1)
  } finally { await browserContext?.close(); await context.close() }
})

test('removing an image then cancelling preserves saved references and original files', async () => {
  const context = await fixture()
  let browserContext
  try {
    const created = await context.api('/questions/', 'POST', { type: 1, subject_id: 1,
      content: '图片取消浏览器回归', difficulty: 3, options: ['甲', '乙'], answer: 'A', images: [] })
    const images = []
    const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEUlEQVR4nGP8z4AATEhsPBwAM9EBBzDn4UwAAAAASUVORK5CYII=', 'base64')
    for (let i = 0; i < 2; i++) {
      const form = new FormData()
      form.append('file', new Blob([png], { type: 'image/png' }), 'image.png')
      const response = await fetch(`${context.base}/api/images/upload/${created.id}`, { method: 'POST',
        headers: { Authorization: `Bearer ${context.users[0].token.access_token}` }, body: form })
      assert.equal(response.status, 200)
      images.push((await response.json()).data.path)
    }
    const original = await context.api(`/questions/${created.id}`, 'PUT', { images,
      content: '图片取消浏览器回归 {{img:0}} 与 {{img:1}}', options: ['甲 {{img:0}}', '乙 {{img:1}}'],
      explanation: '解析 {{img:0}} {{img:1}}' })
    browserContext = await context.browser.newContext({ viewport: { width: 1440, height: 960 } })
    const page = await browserContext.newPage()
    page.setDefaultTimeout(6000)
    await page.route('**/uploads/**', route => route.continue())
    await page.addInitScript(login => {
      localStorage.setItem('auth_token', login.token.access_token)
      localStorage.setItem('auth_user', JSON.stringify(login.user))
    }, context.users[0])
    await page.goto(context.url + '/questions')
    const row = page.locator('.el-table__row').filter({ hasText: '图片取消浏览器回归' })
    await row.getByRole('button', { name: '编辑', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '编辑题目', exact: true })
    await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog .image-thumb')]
      .filter(image => image.complete && image.naturalWidth > 0).length === 2)
    await dialog.locator('.image-info button').first().click()
    await page.waitForFunction(() => document.querySelector('.el-dialog textarea')?.value === '图片取消浏览器回归  与 {{img:0}}')
    assert.equal(await dialog.getByPlaceholder('输入题目内容。图片用 {{img:0}}、{{img:1}} 引用').inputValue(),
      '图片取消浏览器回归  与 {{img:0}}')
    await dialog.getByRole('button', { name: '取消', exact: true }).click()
    await dialog.waitFor({ state: 'hidden' })
    const actual = await context.api(`/questions/${created.id}`)
    assert.deepEqual(actual.images, original.images)
    assert.equal(actual.content, original.content)
    assert.deepEqual(actual.options, original.options)
    assert.equal(actual.explanation, original.explanation)
    for (const image of images) assert.equal((await fetch(`${context.base}/api/images/${created.id}/${image.split('/').pop()}`)).status, 200,
      'cancelled edits must preserve the original image file')
    await row.getByRole('button', { name: '编辑', exact: true }).click()
    await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog .image-thumb')]
      .filter(image => image.complete && image.naturalWidth > 0).length === 2)
  } finally { await browserContext?.close(); await context.close() }
})

test('form cannot save while its uploaded image response is pending', async () => {
  const context = await fixture()
  let browserContext, release
  try {
    const created = await context.api('/questions/', 'POST', { type: 3, subject_id: 1,
      content: '图片上传等待浏览器回归', answer: true, difficulty: 3, images: [] })
    browserContext = await context.browser.newContext()
    const page = await browserContext.newPage()
    page.setDefaultTimeout(6000)
    await page.addInitScript(login => {
      localStorage.setItem('auth_token', login.token.access_token)
      localStorage.setItem('auth_user', JSON.stringify(login.user))
    }, context.users[0])
    let responseReady
    const ready = new Promise(resolve => { responseReady = resolve })
    const gate = new Promise(resolve => { release = resolve })
    await page.route('**/api/images/drafts/*/upload*', async route => {
      const response = await route.fetch()
      responseReady(response)
      await gate
      try { await route.fulfill({ response }) } catch (error) {
        if (!/closed|disposed|Invalid InterceptionId|already handled|Target page|Response has been disposed/i.test(String(error))) throw error
      }
    })
    await page.goto(context.url + '/questions')
    await page.locator('.el-table__row').filter({ hasText: '图片上传等待浏览器回归' })
      .getByRole('button', { name: '编辑', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '编辑题目', exact: true })
    await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog button')]
      .some(button => button.textContent.trim() === '保存' && !button.disabled))
    const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEUlEQVR4nGP8z4AATEhsPBwAM9EBBzDn4UwAAAAASUVORK5CYII=', 'base64')
    await dialog.locator('input[type=file]').setInputFiles({ name: 'image.png', mimeType: 'image/png', buffer: png })
    const response = await ready
    assert.equal(response.status(), 200)
    assert.equal(await dialog.getByRole('button', { name: '保存', exact: true }).isEnabled(), false,
      'saving must wait until the in-flight image can be included in the payload')
    release()
    await dialog.locator('.image-thumb').waitFor()
    await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog button')]
      .some(button => button.textContent.trim() === '保存' && !button.disabled))
    const saved = page.waitForResponse(response => response.request().method() === 'PUT'
      && new URL(response.url()).pathname === `/api/questions/${created.id}`)
    await dialog.getByRole('button', { name: '保存', exact: true }).click()
    assert.equal((await saved).status(), 200)
    const uploaded = (await response.json()).data.path
    assert.deepEqual((await context.api(`/questions/${created.id}`)).images, [uploaded])
  } finally { release?.(); await browserContext?.close(); await context.close() }
})

for (const [sameQuestion, oldFailure] of [[false, false], [true, false], [false, true]]) {
test(`a closed form upload cannot affect ${sameQuestion ? 'the reopened same question' : 'another question'} (${oldFailure ? 'failure' : 'success'})`, async () => {
  const context = await fixture()
  let browserContext
  const releases = []
  try {
    const first = await context.api('/questions/', 'POST', { type: 3, subject_id: 1,
      content: '图片旧窗口回归', answer: true, difficulty: 3, images: [] })
    const second = sameQuestion ? first : await context.api('/questions/', 'POST', { type: 3, subject_id: 1,
      content: '图片新窗口回归', answer: true, difficulty: 3, images: [] })
    browserContext = await context.browser.newContext()
    const page = await browserContext.newPage()
    page.setDefaultTimeout(6000)
    await page.addInitScript(login => {
      localStorage.setItem('auth_token', login.token.access_token)
      localStorage.setItem('auth_user', JSON.stringify(login.user))
    }, context.users[0])
    const held = new Map()
    await page.route('**/api/images/drafts/*/upload*', async route => {
      const response = await route.fetch()
      let release
      const gate = new Promise(resolve => { release = resolve })
      releases.push(release)
      const uploadedQuestionId = Number((await response.json()).data.path.split('/')[1])
      held.set(uploadedQuestionId, { response, release })
      await gate
      try { await route.fulfill(oldFailure && uploadedQuestionId === first.id
        ? { status: 500, contentType: 'application/json', body: JSON.stringify({ code: 500, msg: '旧窗口上传失败', data: null }) }
        : { response }) } catch (error) {
        if (!/closed|disposed|Invalid InterceptionId|already handled|Target page|Response has been disposed/i.test(String(error))) throw error
      }
    })
    const untilHeld = async id => {
      const deadline = Date.now() + 6000
      while (!held.has(id)) {
        assert.ok(Date.now() < deadline, 'real upload response did not arrive')
        await new Promise(resolve => setTimeout(resolve, 20))
      }
      assert.equal(held.get(id).response.status(), 200)
      return held.get(id)
    }
    await page.goto(context.url + '/questions')
    const dialog = page.getByRole('dialog', { name: '编辑题目', exact: true })
    const open = async label => {
      await page.locator('.el-table__row').filter({ hasText: label }).getByRole('button', { name: '编辑', exact: true }).click()
      await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog button')]
        .some(button => button.textContent.trim() === '保存' && !button.disabled))
    }
    const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEUlEQVR4nGP8z4AATEhsPBwAM9EBBzDn4UwAAAAASUVORK5CYII=', 'base64')
    const upload = () => dialog.locator('input[type=file]').setInputFiles({ name: 'image.png', mimeType: 'image/png', buffer: png })
    await open('图片旧窗口回归')
    await upload()
    const old = await untilHeld(first.id)
    held.delete(first.id)
    await dialog.getByRole('button', { name: '取消', exact: true }).click()
    await dialog.waitFor({ state: 'hidden' })
    await open(sameQuestion ? '图片旧窗口回归' : '图片新窗口回归')
    await upload()
    const current = await untilHeld(second.id)
    const delivered = page.waitForResponse(response => response.request().method() === 'POST'
      && /\/api\/images\/drafts\/[^/]+\/upload$/.test(new URL(response.url()).pathname))
    old.release()
    await delivered
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
    assert.equal(await page.getByText('图片上传成功', { exact: true }).count(), 0,
      'a closed form must not display an upload success message over the current form')
    assert.equal(await page.getByText('旧窗口上传失败', { exact: true }).count(), 0)
    assert.equal(await dialog.locator('.image-thumb').count(), 0)
    assert.equal(await dialog.getByRole('button', { name: '保存', exact: true }).isEnabled(), false)
    current.release()
    await dialog.locator('.image-thumb').waitFor()
    await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog button')]
      .some(button => button.textContent.trim() === '保存' && !button.disabled))
    const expected = (await current.response.json()).data.path
    const saved = page.waitForResponse(response => response.request().method() === 'PUT'
      && new URL(response.url()).pathname === `/api/questions/${second.id}`)
    await dialog.getByRole('button', { name: '保存', exact: true }).click()
    assert.equal((await saved).status(), 200)
    assert.deepEqual((await context.api(`/questions/${second.id}`)).images, [expected])
    if (!sameQuestion) assert.deepEqual((await context.api(`/questions/${first.id}`)).images, [])
  } finally { releases.forEach(release => release()); await browserContext?.close(); await context.close() }
})

}

test('saving a removed image persists renumbered references and a failed save remains retryable', async () => {
  const context = await fixture()
  let browserContext
  try {
    const created = await context.api('/questions/', 'POST', { type: 1, subject_id: 1,
      content: '图片删除保存回归', difficulty: 3, options: ['甲', '乙'], answer: 'A', images: [] })
    const images = []
    const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEUlEQVR4nGP8z4AATEhsPBwAM9EBBzDn4UwAAAAASUVORK5CYII=', 'base64')
    for (let i = 0; i < 2; i++) {
      const form = new FormData()
      form.append('file', new Blob([png], { type: 'image/png' }), 'image.png')
      const response = await fetch(`${context.base}/api/images/upload/${created.id}`, { method: 'POST',
        headers: { Authorization: `Bearer ${context.users[0].token.access_token}` }, body: form })
      assert.equal(response.status, 200)
      images.push((await response.json()).data.path)
    }
    const original = await context.api(`/questions/${created.id}`, 'PUT', { images,
      content: '图片删除保存回归 {{img:0}} {{img:1}}', options: ['甲 {{img:0}}', '乙 {{img:1}}'],
      explanation: '解析 {{img:0}} {{img:1}}' })
    browserContext = await context.browser.newContext({ viewport: { width: 1440, height: 1100 } })
    const page = await browserContext.newPage()
    page.setDefaultTimeout(6000)
    await page.route('**/uploads/**', route => route.continue())
    await page.addInitScript(login => {
      localStorage.setItem('auth_token', login.token.access_token)
      localStorage.setItem('auth_user', JSON.stringify(login.user))
    }, context.users[0])
    let failNextSave = true
    await page.route(`**/api/questions/${created.id}`, async route => {
      if (route.request().method() === 'PUT' && failNextSave) {
        failNextSave = false
        return route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ code: 500, msg: '临时保存故障', data: null }) })
      }
      return route.continue()
    })
    await page.goto(context.url + '/questions')
    const row = page.locator('.el-table__row').filter({ hasText: '图片删除保存回归' })
    const dialog = page.getByRole('dialog', { name: '编辑题目', exact: true })
    const open = async () => {
      await row.getByRole('button', { name: '编辑', exact: true }).click()
      await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog button')]
        .some(button => button.textContent.trim() === '保存' && !button.disabled))
    }
    await open()
    await dialog.getByRole('button', { name: '删除图片', exact: true }).first().click()
    await page.waitForFunction(() => document.querySelectorAll('.el-dialog .image-thumb').length === 1)
    let saved = page.waitForResponse(response => response.request().method() === 'PUT'
      && new URL(response.url()).pathname === `/api/questions/${created.id}`)
    await dialog.getByRole('button', { name: '保存', exact: true }).click()
    assert.equal((await saved).status(), 500)
    await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog button')]
      .some(button => button.textContent.trim() === '保存' && !button.disabled))
    assert.equal(await dialog.isVisible(), true)
    assert.equal(await dialog.locator('.image-thumb').count(), 1)
    assert.deepEqual((await context.api(`/questions/${created.id}`)).images, original.images)
    for (const image of images) assert.equal((await fetch(`${context.base}/api/images/${created.id}/${image.split('/').pop()}`)).status, 200)
    saved = page.waitForResponse(response => response.request().method() === 'PUT'
      && new URL(response.url()).pathname === `/api/questions/${created.id}`)
    await dialog.getByRole('button', { name: '保存', exact: true }).click()
    assert.equal((await saved).status(), 200)
    await dialog.waitFor({ state: 'hidden' })
    const actual = await context.api(`/questions/${created.id}`)
    assert.deepEqual(actual.images, [images[1]])
    assert.equal(actual.content, '图片删除保存回归  {{img:0}}')
    assert.deepEqual(actual.options, ['甲 ', '乙 {{img:0}}'])
    assert.equal(actual.explanation, '解析  {{img:0}}')
    await open()
    await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog .image-thumb')]
      .some(image => image.complete && image.naturalWidth > 0))
    assert.equal(await dialog.locator('.image-thumb').count(), 1)
    await page.evaluate(async () => {
      await Promise.all(document.getAnimations().filter(animation => animation.effect?.getTiming().iterations !== Infinity)
        .map(animation => animation.finished.catch(() => {})))
    })
    await page.screenshot({ path: path.join(screenshots, 'removed-image-saved-and-reopened.png') })
  } finally { await browserContext?.close(); await context.close() }
})

test('a rejected real image upload unlocks the form and a valid retry can be saved', async () => {
  const context = await fixture()
  let browserContext
  try {
    const created = await context.api('/questions/', 'POST', { type: 3, subject_id: 1,
      content: '图片上传失败重试回归', answer: true, difficulty: 3, images: [] })
    browserContext = await context.browser.newContext()
    const page = await browserContext.newPage()
    page.setDefaultTimeout(6000)
    await page.addInitScript(login => {
      localStorage.setItem('auth_token', login.token.access_token)
      localStorage.setItem('auth_user', JSON.stringify(login.user))
    }, context.users[0])
    await page.goto(context.url + '/questions')
    await page.locator('.el-table__row').filter({ hasText: '图片上传失败重试回归' })
      .getByRole('button', { name: '编辑', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '编辑题目', exact: true })
    const untilSaveable = () => page.waitForFunction(() => [...document.querySelectorAll('.el-dialog button')]
      .some(button => button.textContent.trim() === '保存' && !button.disabled))
    await untilSaveable()
    const uploaded = () => page.waitForResponse(response => response.request().method() === 'POST'
      && /\/api\/images\/drafts\/[^/]+\/upload$/.test(new URL(response.url()).pathname))
    let response = uploaded()
    await dialog.locator('input[type=file]').setInputFiles({ name: 'bad.png', mimeType: 'image/png', buffer: Buffer.from('not an image') })
    assert.equal((await response).status(), 400)
    await untilSaveable()
    assert.equal(await dialog.locator('.image-thumb').count(), 0)
    assert.equal(await dialog.locator('button').filter({ hasText: '上传图片' }).isEnabled(), true)
    const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEUlEQVR4nGP8z4AATEhsPBwAM9EBBzDn4UwAAAAASUVORK5CYII=', 'base64')
    response = uploaded()
    await dialog.locator('input[type=file]').setInputFiles({ name: 'good.png', mimeType: 'image/png', buffer: png })
    const good = await response
    assert.equal(good.status(), 200)
    const image = (await good.json()).data.path
    await dialog.locator('.image-thumb').waitFor()
    await untilSaveable()
    const saved = page.waitForResponse(response => response.request().method() === 'PUT'
      && new URL(response.url()).pathname === `/api/questions/${created.id}`)
    await dialog.getByRole('button', { name: '保存', exact: true }).click()
    assert.equal((await saved).status(), 200)
    assert.deepEqual((await context.api(`/questions/${created.id}`)).images, [image])
  } finally { await browserContext?.close(); await context.close() }
})


test('new question supports protected image upload before its first save', async () => {
  const context = await fixture()
  let browserContext
  try {
    browserContext = await context.browser.newContext({ viewport: { width: 1440, height: 960 } })
    const page = await browserContext.newPage()
    page.setDefaultTimeout(6000)
    await page.addInitScript(login => {
      localStorage.setItem('auth_token', login.token.access_token)
      localStorage.setItem('auth_user', JSON.stringify(login.user))
    }, context.users[0])
    await page.goto(context.url + '/questions')
    await page.getByRole('button', {name:'新建题目',exact:true}).click()
    const dialog=page.getByRole('dialog',{name:'新建题目',exact:true})
    await page.waitForFunction(() => [...document.querySelectorAll('.el-dialog button')]
      .some(button => button.textContent.trim() === '创建' && !button.disabled))
    assert.equal(await dialog.locator('button').filter({hasText:'上传图片'}).isEnabled(),true)
    const uploaded=page.waitForResponse(response => response.request().method()==='POST'
      && /\/api\/images\/drafts\/[^/]+\/upload$/.test(new URL(response.url()).pathname))
    const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEUlEQVR4nGP8z4AATEhsPBwAM9EBBzDn4UwAAAAASUVORK5CYII=','base64')
    await dialog.locator('input[type=file]').setInputFiles({name:'new.png',mimeType:'image/png',buffer:png})
    const response=await uploaded
    assert.equal(response.status(),200)
    const reference=(await response.json()).data.path
    await dialog.locator('.image-thumb').waitFor()
    await page.waitForFunction(() => [...document.querySelectorAll('.image-thumb')].some(img=>img.complete&&img.naturalWidth>0))
    assert.equal((await fetch(context.base+'/uploads/'+reference)).status,404)
    await context.control('/api/images/cleanup')
    await page.evaluate(async () => { await Promise.all(document.getAnimations().filter(a=>a.effect?.getTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{}))) })
    await page.screenshot({path:path.join(screenshots,'new-question-protected-image.png'),fullPage:true})
    await dialog.getByRole('button',{name:'取消',exact:true}).click()
    await dialog.waitFor({state:'hidden'})
    // Observe the cancellation request before starting a reaper.
    await page.waitForLoadState('networkidle')
    await context.control('/api/images/cleanup')
    const owned=await fetch(context.base+'/uploads/'+reference,{headers:{Authorization:'Bearer '+context.users[0].token.access_token}})
    assert.equal(owned.status,404)
  } finally { await browserContext?.close(); await context.close() }
})





test('first save publishes staged images under the real new question ID', async () => {
  const context=await fixture()
  let browserContext
  try {
    browserContext=await context.browser.newContext({viewport:{width:1440,height:960}})
    const page=await browserContext.newPage()
    page.setDefaultTimeout(6000)
    await page.addInitScript(login=>{
      localStorage.setItem('auth_token',login.token.access_token)
      localStorage.setItem('auth_user',JSON.stringify(login.user))
    },context.users[0])
    await page.goto(context.url+'/questions')
    await page.getByRole('button',{name:'新建题目',exact:true}).click()
    const dialog=page.getByRole('dialog',{name:'新建题目',exact:true})
    await page.waitForFunction(()=>[...document.querySelectorAll('.el-dialog button')].some(b=>b.textContent.trim()==='创建'&&!b.disabled))
    await dialog.getByText('判断',{exact:true}).click()
    await dialog.getByText('对',{exact:true}).click()
    await dialog.getByPlaceholder('输入题目内容。图片用 {{img:0}}、{{img:1}} 引用').fill('新题图片转正 {{img:0}}')
    await dialog.locator('.el-select').first().click()
    await page.getByRole('option',{name:'临时测试科目',exact:true}).click()
    const uploaded=page.waitForResponse(response=>response.request().method()==='POST'
      && /\/api\/images\/drafts\/[^/]+\/upload$/.test(new URL(response.url()).pathname))
    const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEUlEQVR4nGP8z4AATEhsPBwAM9EBBzDn4UwAAAAASUVORK5CYII=','base64')
    await dialog.locator('input[type=file]').setInputFiles({name:'first.png',mimeType:'image/png',buffer:png})
    assert.equal((await uploaded).status(),200)
    const saved=page.waitForResponse(response=>response.request().method()==='POST'&&new URL(response.url()).pathname==='/api/questions/')
    await dialog.getByRole('button',{name:'创建',exact:true}).click()
    const response=await saved
    assert.equal(response.status(),200)
    const question=(await response.json()).data
    assert.equal(question.images.length,1)
    assert.ok(question.images[0].startsWith(`q/${question.id}/`))
    await dialog.waitFor({state:'hidden'})
    await context.control('/api/images/cleanup')
    assert.equal((await fetch(context.base+'/uploads/'+question.images[0])).status,200)
    await page.locator('.el-table__row').filter({hasText:'新题图片转正'}).getByRole('button',{name:'编辑',exact:true}).click()
    await page.waitForFunction(()=>[...document.querySelectorAll('.image-thumb')].some(img=>img.complete&&img.naturalWidth>0))
    await page.evaluate(async () => { await Promise.all(document.getAnimations().filter(a=>a.effect?.getTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{}))) })
    await page.screenshot({path:path.join(screenshots,'first-save-image-published.png'),fullPage:true})
  } finally { await browserContext?.close(); await context.close() }
})
