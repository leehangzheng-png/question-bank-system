import assert from 'node:assert/strict'
import { mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const user = { id: 1, username: 'tester', role: 'admin' }
const ok = data => ({ code: 0, msg: '成功', data })
const errorBody = { code: 401, msg: '登录已过期', data: null }
const locked = { id: 1, content: '', type: 3, type_name: '判断', options: null,
  answer: '', explanation: null, images: [], share_token: null, need_password: true }
const reply = (route, body, status = 200) => route.fulfill({ status,
  contentType: 'application/json', body: JSON.stringify(body) })
const settle = page => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))

async function setup(run, { signedIn = true, url = '/questions?from=auth#saved' } = {}) {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
    await context.addInitScript(({ signedIn, user }) => {
      if (!localStorage.getItem('auth-fixture-seeded')) {
        localStorage.setItem('auth-fixture-seeded', '1')
        if (signedIn) {
          localStorage.setItem('auth_token', 'old-token')
          localStorage.setItem('auth_user', JSON.stringify(user))
          localStorage.setItem('auth_session', 'old-session')
          localStorage.setItem('export-tasks:v1:1', 'preserved-pending-task')
        }
      }
      window.authClearEvents = 0
      window.addEventListener('auth-cleared', () => window.authClearEvents++)
      window.heldStorageEvents = []
      window.addEventListener('storage', event => {
        if (!window.holdStorageEnabled) return
        window.heldStorageEvents.push(event)
        event.stopImmediatePropagation()
      })
    }, { signedIn, user })
    let handler = async () => false
    await context.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (await handler(route, url)) return
      let data = []
      if (url.pathname === '/api/questions/' || url.pathname === '/api/papers/') data = { items: [], total: 0, page: 1, page_size: 10 }
      if (url.pathname === '/api/v1/auth/login') data = { token: { access_token: 'new-token', token_type: 'bearer' }, user }
      if (url.pathname === '/api/share/locked') data = locked
      await reply(route, ok(data))
    })
    const page = await context.newPage()
    page.setDefaultTimeout(4500)
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    const base = `http://127.0.0.1:${vite.httpServer.address().port}`
    await page.goto(base + url)
    await page.evaluate(async () => {
      const { default: router } = await import('/src/router/index.ts')
      await router.isReady()
    })
    await run({ page, context, base, intercept: value => { handler = value } })
    assert.deepEqual(errors, [])
  } finally { await browser.close(); await vite.close() }
}

async function login(page) {
  await page.getByPlaceholder('用户名', { exact: true }).fill('tester')
  await page.getByPlaceholder('密码', { exact: true }).fill('test-secret')
  await page.getByRole('button', { name: '登录', exact: true }).click()
}
async function privateRead(page, blob = false) {
  return page.evaluate(async blob => {
    const { default: client } = await import('/src/api/client.ts')
    try { await client.get('/imports/history', blob ? { responseType: 'blob' } : {}) }
    catch { /* Observe user-visible state after rejection. */ }
  }, blob)
}
async function capture(page, name) {
  if (!process.env.AUTH_SCREENSHOTS) return
  mkdirSync(process.env.AUTH_SCREENSHOTS, { recursive: true })
  await settle(page)
  await page.evaluate(async () => {
    await Promise.all(document.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity)
      .map(a => a.finished.catch(() => {})))
  })
  await page.screenshot({ path: path.join(process.env.AUTH_SCREENSHOTS, name + '.png') })
}

const pendingExports = [1, 2].map(index => ({
  request_id: `00000000-0000-4000-8000-00000000000${index}`,
  format: 'json', watermark: false, selection: { scope: 'all' },
}))

for (const change of ['unmount', 'switch-account', 'same-user-new-session', 'before-dispatch']) {
  test(`UI09 export recovery stops on ${change}`, () => setup(async ctx => {
    const sent = []
    let releaseFirst
    const firstResponse = new Promise(resolve => { releaseFirst = resolve })
    ctx.intercept(async (route, url) => {
      if (!url.pathname.startsWith('/api/exports/tasks')) return false
      const request = route.request()
      sent.push([request.method(), request.headers().authorization, request.postDataJSON()?.request_id])
      if (change !== 'before-dispatch' && sent.length === 1) await firstResponse
      await reply(route, ok(request.method() === 'POST' ? { id: 'a'.repeat(32), status: 'succeeded' } : { items: [] }))
      return true
    })
    const started = change === 'before-dispatch' ? null : ctx.page.waitForRequest(request =>
      request.method() === 'POST' && new URL(request.url()).pathname === '/api/exports/tasks')
    await ctx.page.evaluate(async ({ requests, change }) => {
      const { startRecovery } = await import('/tests/fixtures/exportRecovery.ts')
      localStorage.setItem('export-tasks:v1:1', JSON.stringify({ version: 1, requests }))
      window.recovery = startRecovery(1)
      if (change === 'before-dispatch') {
        localStorage.setItem('auth_token', 'new-token')
        localStorage.setItem('auth_user', JSON.stringify({ id: 2 }))
      }
    }, { requests: pendingExports, change })
    if (started) {
      await started
      await ctx.page.evaluate(change => {
        if (change === 'unmount') window.recovery.stop()
        if (change === 'switch-account') {
          localStorage.setItem('auth_token', 'new-token')
          localStorage.setItem('auth_user', JSON.stringify({ id: 2 }))
        }
        if (change === 'same-user-new-session') localStorage.setItem('auth_session', 'second-login')
      }, change)
      releaseFirst()
    }
    await ctx.page.evaluate(async () => { await window.recovery.finished; window.recovery.stop() })
    assert.deepEqual(sent, started ? [['POST', 'Bearer old-token', pendingExports[0].request_id]] : [])
  }))
}

test('UI09 share password 401/403 does not clear the account or export tasks', () => setup(async ctx => {
  const headers = []
  ctx.intercept(async (route, url) => {
    if (url.pathname !== '/api/share/locked/verify') return false
    headers.push(route.request().headers().authorization)
    const password = route.request().postDataJSON().password
    await reply(route, { code: password ? 403 : 401, msg: password ? '密码错误' : '请输入访问密码', data: null }, password ? 403 : 401)
    return true
  })
  await ctx.page.evaluate(async () => {
    const { verifySharePassword } = await import('/src/api/share.ts')
    for (const password of ['', 'wrong']) { try { await verifySharePassword('locked', password) } catch {} }
  })
  assert.equal(await ctx.page.evaluate(() => localStorage.getItem('auth_token')), 'old-token')
  assert.equal(await ctx.page.evaluate(() => localStorage.getItem('export-tasks:v1:1')), 'preserved-pending-task')
  assert.equal(await ctx.page.evaluate(() => window.authClearEvents), 0)
  assert.deepEqual(headers, [undefined, undefined])
  await capture(ctx.page, 'share-challenge')
}, { url: '/share/locked' }))

for (const blob of [false, true]) test(`UI09 ${blob ? 'blob' : 'JSON'} expiry returns to the original page after login`, () => setup(async ctx => {
  ctx.intercept(async (route, url) => {
    if (url.pathname !== '/api/imports/history') return false
    await reply(route, errorBody, 401); return true
  })
  await privateRead(ctx.page, blob)
  await ctx.page.waitForURL('**/login?**')
  const query = new URL(ctx.page.url()).searchParams
  assert.equal(query.get('redirect'), '/questions?from=auth#saved')
  assert.equal(await ctx.page.evaluate(() => localStorage.getItem('auth_token')), null)
  assert.equal(await ctx.page.evaluate(() => localStorage.getItem('export-tasks:v1:1')), null)
  await capture(ctx.page, 'expired-login')
  await login(ctx.page)
  await ctx.page.waitForURL('**/questions?from=auth#saved')
  assert.equal(await ctx.page.evaluate(() => localStorage.getItem('auth_token')), 'new-token')
  await capture(ctx.page, 'restored-page')
}))

test('UI09 concurrent 401 clears once and does not nest login redirects', () => setup(async ctx => {
  const pending = []
  ctx.intercept(async (route, url) => {
    if (url.pathname !== '/api/imports/history') return false
    await new Promise(resolve => {
      pending.push(async () => { await reply(route, errorBody, 401); resolve() })
      if (pending.length === 3) void Promise.all(pending.map(release => release()))
    })
    return true
  })
  await ctx.page.evaluate(async () => {
    const { default: client } = await import('/src/api/client.ts')
    await Promise.allSettled([1, 2, 3].map(() => client.get('/imports/history')))
  })
  await ctx.page.waitForURL('**/login?**')
  assert.equal(await ctx.page.evaluate(() => window.authClearEvents), 1)
  assert.equal(new URL(ctx.page.url()).searchParams.get('redirect'), '/questions?from=auth#saved')
  assert.equal(await ctx.page.locator('.el-message--error').count(), 1)
}))

test('UI09 delayed old-session 401 cannot clear a new session even with the same token', () => setup(async ctx => {
  let release, arrived
  const started = new Promise(resolve => { arrived = resolve })
  ctx.intercept(async (route, url) => {
    if (url.pathname !== '/api/imports/history') return false
    await new Promise(resolve => {
      release = async () => { await reply(route, errorBody, 401); resolve() }
      arrived()
    }); return true
  })
  const request = privateRead(ctx.page)
  await started
  await ctx.page.evaluate(() => {
    localStorage.setItem('auth_session', 'replacement-session')
    localStorage.setItem('export-tasks:v1:1', 'new-pending-task')
  })
  await release(); await request; await settle(ctx.page)
  assert.equal(await ctx.page.evaluate(() => localStorage.getItem('auth_token')), 'old-token')
  assert.equal(await ctx.page.evaluate(() => localStorage.getItem('export-tasks:v1:1')), 'new-pending-task')
  assert.equal(await ctx.page.evaluate(() => window.authClearEvents), 0)
  assert.equal(await ctx.page.locator('.el-message--error').count(), 0)
  assert.ok(ctx.page.url().includes('/questions'))
}))

test('UI09 signed-out navigation preserves the full destination', () => setup(async ctx => {
  assert.equal(new URL(ctx.page.url()).pathname, '/login')
  assert.equal(new URL(ctx.page.url()).searchParams.get('redirect'), '/questions?from=auth#saved')
  await login(ctx.page)
  await ctx.page.waitForURL('**/questions?from=auth#saved')
}, { signedIn: false }))

for (const destination of ['https://evil.invalid', '//evil.invalid', '/login?redirect=/login', '/share/locked', '/%2f%2fevil.invalid']) {
  test(`UI09 unsafe return path falls back: ${destination}`, () => setup(async ctx => {
    await login(ctx.page)
    await ctx.page.waitForURL('**/questions')
  }, { signedIn: false, url: '/login?redirect=' + encodeURIComponent(destination) }))
}

test('UI09 wrong login credentials keep the safe return destination', () => setup(async ctx => {
  ctx.intercept(async (route, url) => {
    if (url.pathname !== '/api/v1/auth/login') return false
    assert.equal(route.request().headers().authorization, undefined)
    await reply(route, { code: 401, msg: '用户名或密码错误', data: null }, 401); return true
  })
  await login(ctx.page)
  await ctx.page.getByText('用户名或密码错误', { exact: true }).waitFor()
  assert.equal(new URL(ctx.page.url()).searchParams.get('redirect'), '/papers')
  assert.equal(await ctx.page.evaluate(() => window.authClearEvents), 0)
}, { signedIn: false, url: '/login?redirect=%2Fpapers' }))

for (const signedIn of [true, false]) test(`UI09 logout in another tab redirects after ${signedIn ? 'existing' : 'fresh'} login`, () => setup(async ctx => {
  if (!signedIn) {
    await ctx.page.evaluate(() => { window.sameDocument = true })
    await login(ctx.page)
    await ctx.page.waitForURL('**/questions?from=auth#saved')
    assert.equal(await ctx.page.evaluate(() => window.sameDocument), true)
  }
  const other = await ctx.context.newPage()
  await other.goto(ctx.base + '/share/locked')
  // Deliver queued storage events after the other tab has finished clearing all
  // keys, as happens when this tab's main thread was busy during the logout.
  await ctx.page.evaluate(() => {
    window.holdStorageEnabled = true
  })
  await other.evaluate(() => {
    localStorage.removeItem('auth_token')
    localStorage.removeItem('auth_user')
    localStorage.removeItem('auth_session')
  })
  await ctx.page.waitForFunction(() => window.heldStorageEvents.length >= 3)
  await ctx.page.evaluate(() => {
    window.holdStorageEnabled = false
    for (const event of window.heldStorageEvents) window.dispatchEvent(new StorageEvent('storage', {
      key: event.key, oldValue: event.oldValue, newValue: event.newValue, storageArea: localStorage,
    }))
  })
  await ctx.page.waitForURL('**/login?**')
  assert.equal(new URL(ctx.page.url()).searchParams.get('redirect'), '/questions?from=auth#saved')
  assert.equal(new URL(other.url()).pathname, '/share/locked')
}, { signedIn }))

test('UI09 another tab changing account discards the mounted account page', () => setup(async ctx => {
  await ctx.page.evaluate(() => { window.oldAccountPage = true })
  const other = await ctx.context.newPage()
  await other.goto(ctx.base + '/share/locked')
  await other.evaluate(async () => {
    const { establishAuthSession } = await import('/src/utils/authSession.ts')
    establishAuthSession('another-token', { id: 2, username: 'second-user', role: 'user' })
  })
  await ctx.page.waitForFunction(() => !window.oldAccountPage && document.body.textContent.includes('second-user'))
  assert.equal(new URL(ctx.page.url()).pathname, '/questions')
  assert.equal(await ctx.page.evaluate(() => localStorage.getItem('auth_token')), 'another-token')
}))

test('UI09 login response after leaving the page cannot establish a session', () => setup(async ctx => {
  let release, arrived
  const started = new Promise(resolve => { arrived = resolve })
  ctx.intercept(async (route, url) => {
    if (url.pathname !== '/api/v1/auth/login') return false
    await new Promise(resolve => {
      release = async () => {
        await reply(route, ok({ token: { access_token: 'late-token' }, user }))
        resolve()
      }
      arrived()
    })
    return true
  })
  await login(ctx.page)
  await started
  await ctx.page.evaluate(async () => {
    const { default: router } = await import('/src/router/index.ts')
    await router.push('/share/locked')
  })
  await release()
  await settle(ctx.page)
  assert.equal(await ctx.page.evaluate(() => localStorage.getItem('auth_token')), null)
  assert.equal(new URL(ctx.page.url()).pathname, '/share/locked')
}, { signedIn: false }))
