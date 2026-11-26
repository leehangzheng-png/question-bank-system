import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, writeFileSync, realpathSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import net from 'node:net'
import { spawn } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const backend = path.resolve('../backend')
const evidence = path.resolve(process.env.API_TRACE_SCREENSHOTS)
const wait = ms => new Promise(resolve => setTimeout(resolve, ms))
const root = mkdtempSync(path.join(os.tmpdir(), 'api-trace-ui-'))
writeFileSync(path.join(root, '.api-trace-fixture'), 'owned')
const socket = net.createServer()
await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve))
const port = socket.address().port
await new Promise(resolve => socket.close(resolve))
const password = randomBytes(20).toString('hex')
const env = { ...process.env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1',
  PYTHONPATH: [backend, path.join(backend, 'venv/Lib/site-packages')].join(path.delimiter),
  SECRET_KEY: randomBytes(32).toString('hex'), INITIAL_ADMIN_PASSWORD: password }
const child = spawn(process.env.QB_TEST_PYTHON, [path.join(backend, 'tests/api_trace_ui_server.py'),
  '--root', root, '--port', String(port)], { cwd: root, env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] })
const exited = new Promise(resolve => child.once('exit', resolve))
let output = '', vite, browser
child.stdout.on('data', data => { output += data })
child.stderr.on('data', data => { output += data })
const base = `http://127.0.0.1:${port}`
try {
  let ready = false
  for (let i = 0; i < 200; i++) {
    if (child.exitCode !== null) throw new Error(output)
    try { ready = (await fetch(base + '/api/health')).ok } catch {}
    if (ready) break
    await wait(100)
  }
  assert.ok(ready, output)
  vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] },
    proxy: { '/api': { target: base, changeOrigin: false }, '/uploads': { target: base, changeOrigin: false } } } })
  await vite.listen()
  browser = await chromium.launch({ headless: true })
  mkdirSync(evidence, { recursive: true })
  const results = []
  for (const host of ['localhost', '127.0.0.1']) {
    const context = await browser.newContext({ viewport: { width: 1440, height: 960 } })
    const page = await context.newPage()
    page.setDefaultTimeout(15000)
    const origin = `http://${host}:${vite.httpServer.address().port}`
    const requests = [], errors = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('request', request => {
      if (new URL(request.url()).pathname.startsWith('/api/')) requests.push({ url: request.url(), redirect: !!request.redirectedFrom() })
    })
    await page.goto(origin + '/questions')
    await page.getByPlaceholder('用户名', { exact: true }).fill('trace-test')
    await page.getByPlaceholder('密码', { exact: true }).fill(password)
    await page.getByRole('button', { name: '登录', exact: true }).click()
    await page.getByRole('button', { name: '导出', exact: true }).waitFor()
    const probes = await page.evaluate(async () => {
      const { default: client } = await import('/src/api/client.ts')
      const output = []
      for (const endpoint of ['/questions/?page=bad', '/v1/questions/?page=bad', '/__test__/trace-error']) {
        try { await client.get(endpoint) }
        catch (error) { output.push({ status: error.response.status, message: error.message, id: error.response.headers['x-request-id'] }) }
      }
      return output
    })
    assert.deepEqual(probes.map(p => p.status), [422, 422, 500])
    for (const probe of probes) {
      assert.match(probe.id, /^[0-9a-f-]{36}$/)
      assert.ok(probe.message.includes(probe.id))
    }
    await page.locator('.el-message--error').filter({ hasText: probes[2].id }).waitFor()
    await page.waitForTimeout(400)
    await page.screenshot({ path: path.join(evidence, host + '-errors.png'), animations: 'disabled' })
    // A true backend authentication failure must still expire the local session.
    await page.evaluate(async () => {
      localStorage.setItem('auth_token', 'expired-fixture-token')
      const { default: client } = await import('/src/api/client.ts')
      try { await client.get('/imports/history') } catch {}
    })
    await page.getByPlaceholder('用户名', { exact: true }).waitFor()
    assert.equal(await page.evaluate(() => localStorage.getItem('auth_token')), null)
    await page.getByPlaceholder('用户名', { exact: true }).fill('trace-test')
    await page.getByPlaceholder('密码', { exact: true }).fill(password)
    await page.getByRole('button', { name: '登录', exact: true }).click()
    await page.getByRole('button', { name: '导出', exact: true }).waitFor()
    assert.ok(requests.length >= 8)
    assert.ok(requests.every(r => new URL(r.url).origin === origin && !r.redirect))
    assert.deepEqual(errors, [])
    results.push({ host, requests: requests.length, probes })
    await context.close()
  }
  for (const result of results) for (const probe of result.probes) assert.ok(output.includes(probe.id))
  console.log(JSON.stringify({ passed: true, results, fixture: root }))
} finally {
  await browser?.close()
  await vite?.close()
  if (child.exitCode === null) child.kill('SIGTERM')
  await exited
}
