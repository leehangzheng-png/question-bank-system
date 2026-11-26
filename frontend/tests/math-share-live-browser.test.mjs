import assert from 'node:assert/strict'
import { test } from 'node:test'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { createHash } from 'node:crypto'
import { mkdirSync, mkdtempSync, realpathSync, rmSync } from 'node:fs'
import { createInterface } from 'node:readline'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const backend = path.resolve(root, '../backend')
const screenshots = process.env.MATH_TEXT_SCREENSHOTS

test('UI07 real backend, database, signed image bytes and browser consumers', async t => {
  const temp = mkdtempSync(path.join(os.tmpdir(), 'ui07-live-'))
  const python = process.env.UI07_PYTHON || process.env.QB_TEST_PYTHON
    || (process.platform === 'win32' ? path.join(backend, 'venv/Scripts/python.exe') : 'python')
  const child = spawn(python, ['-u', 'tests/ui07_live_server.py', temp], { cwd: backend, windowsHide: true,
    stdio: ['pipe', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } })
  let stderr = '', vite, browser
  child.stderr.on('data', chunk => { stderr += chunk.toString() })
  const closed = once(child, 'close')
  try {
    const lines = createInterface({ input: child.stdout })
    const fixture = await Promise.race([
      new Promise((resolve, reject) => {
        lines.on('line', line => { if (line.startsWith('{')) { try { resolve(JSON.parse(line)) } catch (error) { reject(error) } } })
        child.once('error', reject)
        child.once('exit', code => reject(new Error(`fixture exited ${code}: ${stderr}`)))
      }),
      delay(15000, undefined, { ref: false }).then(() => { throw new Error(`fixture startup timeout: ${stderr}`) }),
    ])
    const api = async (route, method = 'GET', body) => {
      const response = await fetch(fixture.origin + '/api' + route, { method,
        headers: { Authorization: `Bearer ${fixture.token}`, 'Content-Type': 'application/json' },
        body: body === undefined ? undefined : JSON.stringify(body) })
      assert.equal(response.status, 200, `${route}: ${await response.clone().text()}`)
      return (await response.json()).data
    }
    // Readiness comes from a real application request, not just an open socket.
    let ready = false
    for (let attempt = 0; attempt < 50; attempt++) {
      try { await api(`/questions/${fixture.questions[0].id}`); ready = true; break } catch { await delay(50) }
    }
    assert.ok(ready, `backend did not become ready: ${stderr}`)
    const modules = new Map()
    vite = await createServer({ root, configFile: false, plugins: [vue(), {
      name: 'ui07-live-consumer', resolveId(id) { if (id.startsWith('/live-consumer-')) return '\0' + id }, load(id) { return modules.get(id) },
    }], cacheDir: path.join(temp, 'vite-cache'), resolve: { alias: { '@': path.join(root, 'src') } },
      server: { host: '127.0.0.1', port: 0, proxy: { '/api': fixture.origin, '/uploads': fixture.origin },
        fs: { allow: [root, realpathSync(path.join(root, 'node_modules'))] } } })
    await vite.listen()
    const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
    browser = await chromium.launch({ headless: true })
    for (const question of fixture.questions) {
      const detail = await api(`/questions/${question.id}`)
      assert.ok(detail.content.includes('$x<y$'))
      assert.ok(detail.explanation.includes(String.raw`$\text{"<tag> \& value"}$`))
      for (const mode of ['detail', 'practice', 'public-share', 'protected-share']) await t.test(`type ${question.type}: ${mode}`, async () => {
        const context = await browser.newContext({ viewport: { width: 1300, height: 1200 } })
        const page = await context.newPage()
        page.setDefaultTimeout(8000)
        const errors = [], imageRequests = []
        page.on('pageerror', error => errors.push(error.message))
        page.on('request', request => { if (/\/images\/\d+\?/.test(request.url())) imageRequests.push(request.url()) })
        if (!mode.endsWith('share')) await page.addInitScript(token => {
          localStorage.setItem('auth_token', token)
          localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'ui07-fixture', role: 'admin' }))
        }, fixture.token)
        let share
        try {
          if (mode.endsWith('share')) {
            share = await api(`/share/${question.id}`, 'POST', { password: mode === 'protected-share' ? 'fixture-password' : null })
            await page.goto(origin + share.url)
            assert.equal(await page.evaluate(() => localStorage.getItem('auth_token')), null, 'share journey must be anonymous')
            if (mode === 'protected-share') {
              await page.getByPlaceholder('请输入访问密码').waitFor()
              assert.equal(await page.locator('img').count(), 0)
              assert.deepEqual(imageRequests, [])
              await page.getByPlaceholder('请输入访问密码').fill('wrong-password')
              const rejectedPassword = page.waitForResponse(response =>
                response.url().endsWith(`/api/share/${share.token}/verify`) && response.request().method() === 'POST')
              await page.getByRole('button', { name: '验证', exact: true }).click()
              const rejection = await rejectedPassword
              assert.equal(rejection.status(), 403)
              assert.equal((await rejection.json()).msg, '密码错误')
              const traceId = rejection.headers()['x-request-id']
              assert.match(traceId, /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i)
              await page.locator('.share-card').getByText(`密码错误 请求编号：${traceId}`, { exact: true }).waitFor()
              assert.equal(await page.locator('img').count(), 0)
              assert.deepEqual(imageRequests, [])
              await page.getByPlaceholder('请输入访问密码').fill('fixture-password')
              await page.getByRole('button', { name: '验证', exact: true }).click()
            }
            await page.getByRole('button', { name: '查看答案', exact: true }).click()
          } else {
            const session = mode === 'practice' ? await api('/practice/start', 'POST', { mode: 'sequential', filters: { type: question.type, count: 1 } }) : null
            const moduleName = `/live-consumer-${question.id}-${mode}.js`
            const component = mode === 'detail' ? 'QuestionDetail' : 'PracticeSessionView'
            const render = mode === 'detail'
              ? `h('main',[h('button',{onClick:()=>open.value=true},'打开详情'),h(Subject,{modelValue:open.value,questionId:${question.id}})])`
              : `h(Subject,{sessionId:${session.session.id},mode:'sequential'})`
            modules.set('\0' + moduleName, `import {createApp,h,ref} from 'vue'; import ElementPlus from 'element-plus';
              import 'element-plus/dist/index.css'; import 'katex/dist/katex.min.css'; import '/src/styles/global.css';
              import Subject from '/src/components/${component}.vue';
              createApp({setup(){const open=ref(false);return()=>${render}}}).use(ElementPlus).mount('#app');`)
            await page.route('**/consumer', route => route.fulfill({ contentType: 'text/html', body: `<div id="app"></div><script type="module" src="${moduleName}"></script>` }))
            await page.goto(origin + '/consumer')
            if (mode === 'detail') await page.getByRole('button', { name: '打开详情', exact: true }).click()
            else {
              if (question.type === 1) await page.locator('.option-item').nth(1).click()
              else await page.locator('textarea').fill('故意不同的答案，用于查看参考解答')
              await page.getByRole('button', { name: '提交答案', exact: true }).click()
            }
          }
          const fields = mode === 'detail' ? ['.paper-text', '.paper-opt', '.paper-answer', '.paper-explanation']
            : mode === 'practice' ? ['.q-content', '.option-item', '.feedback-answer', '.feedback-explanation']
              : ['.share-content', '.share-opt', '.answer-value', '.answer-explanation']
          await page.locator(fields[3]).locator('img').waitFor()
          for (const [index, formula] of [[0, 'x<y'], [3, String.raw`\text{"<tag> \& value"}`],
            ...(question.type === 1 ? [[1, 'a<b']] : [[2, String.raw`\begin{aligned}x&=1\\y&=2\end{aligned}`]])]) {
            const field = page.locator(fields[index]).first()
            assert.deepEqual(await field.locator('annotation[encoding="application/x-tex"]').allTextContents(), [formula])
            const source = await field.locator('img').getAttribute('src')
            const response = await context.request.get(new URL(source, origin).href)
            assert.equal(response.status(), 200)
            assert.equal(createHash('sha256').update(await response.body()).digest('hex'), question.images[index])
          }
          await page.waitForFunction(() => [...document.querySelectorAll('img')].every(img => img.complete && img.naturalWidth > 0))
          assert.equal(await page.locator('#app script,#app *[onerror],#app *[onclick]').count(), 0)
          assert.equal(await page.evaluate(() => window.__xss), undefined)
          assert.deepEqual(errors, [])
          if (screenshots) {
            mkdirSync(screenshots, { recursive: true })
            await page.evaluate(async () => {
              await document.fonts.ready
              await Promise.all(document.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity).map(a => a.finished.catch(() => {})))
            })
            await page.screenshot({ path: path.join(screenshots, `live-type${question.type}-${mode}.png`), fullPage: true })
          }
          if (share) {
            const previousImage = await page.locator(fields[0]).locator('img').getAttribute('src')
            await api(`/share/${share.token}`, 'DELETE')
            const revoked = await context.request.get(new URL(previousImage, origin).href)
            assert.equal(revoked.status(), 404, 'revoked live share must invalidate previously authorized images')
          }
        } finally { await context.close() }
      })
    }
  } finally {
    await browser?.close()
    await vite?.close()
    if (child.exitCode === null) child.stdin.end('stop\n')
    const exit = await Promise.race([closed, delay(5000, null, { ref: false })])
    if (!exit) { child.kill(); await closed }
    rmSync(temp, { recursive: true, force: true })
  }
})
