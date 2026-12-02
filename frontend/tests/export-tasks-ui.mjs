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
const screenshots = path.resolve(process.env.EXPORT_UI_SCREENSHOTS || '../../.superpowers/sdd/2026-10-04-imp15-export-tasks/ui')
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))

async function freePort() {
  const socket = net.createServer()
  await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve))
  const port = socket.address().port
  await new Promise(resolve => socket.close(resolve))
  return port
}

async function fixture() {
  const root = mkdtempSync(path.join(os.tmpdir(), 'export-ui-'))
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

async function pageFor(context, userIndex = 0, corruptStorage = false, origin = context.url) {
  const browserContext = await context.browser.newContext({ viewport: { width: 1440, height: 960 } })
  const page = await browserContext.newPage()
  // 这套用例跑的是真实临时后端（21 个长场景共用一个 vite + 一个后端，导出 worker 在跑），
  // 4s 在 CI 上偏紧：单跑必过、套件内会偶发超时。放宽到 10s，真出问题仍会失败，只是晚 6 秒。
  page.setDefaultTimeout(10000)
  const login = context.users[userIndex]
  if (origin !== context.url) {
    // Keep a real insecure HTTP origin while bridging every request to the
    // owned loopback server; no LAN listener or external DNS is needed.
    await page.route(origin + '/**', async route => {
      const response = await route.fetch({ url: route.request().url().replace(origin, context.url) })
      await route.fulfill({ response })
    })
  }
  await page.addInitScript(login => {
    if (!localStorage.getItem('auth_token')) {
      localStorage.setItem('auth_token', login.token.access_token)
      localStorage.setItem('auth_user', JSON.stringify(login.user))
    }
  }, login)
  if (corruptStorage) await page.addInitScript(userId => localStorage.setItem(`export-tasks:v1:${userId}`, '{broken'), login.user.id)
  const navigated = await page.goto(origin + '/questions')
  assert.equal(navigated.status(), 200, await navigated.text())
  page.on('pageerror', error => console.error('pageerror', error.message))
  await page.getByRole('button', { name: '导出', exact: true }).click()
  return { page, browserContext, dialog: page.getByRole('dialog', { name: '导出题目' }) }
}

async function waitUntil(check, timeout = 10000) {
  const deadline = Date.now() + timeout
  while (!(await check())) {
    assert.ok(Date.now() < deadline, 'condition did not become true before deadline')
    await sleep(50)
  }
}
async function waitTask(context, id, status) {
  await waitUntil(async () => (await context.api(`/exports/tasks/${id}`)).status === status)
}
const taskBox = dialog => dialog.locator('section[aria-label="当前导出任务"]')
const taskId = dialog => dialog.locator('[data-testid="export-task-id"]').innerText()
const snapshot = (page, name) => page.screenshot({ path: path.join(screenshots, `${name}.png`) })

async function create(dialog, responseLoss = false) {
  await dialog.getByText('JSON (.json)', { exact: true }).click()
  await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
  const accepted = responseLoss ? undefined : dialog.page().waitForResponse(response => response.request().method() === 'POST'
    && new URL(response.url()).pathname === '/api/exports/tasks')
  await dialog.getByRole('button', { name: '创建任务', exact: true }).click()
  if (accepted) {
    const response = await accepted
    assert.equal(response.status(), 202)
    const id = (await response.json()).data.id
    await dialog.page().waitForFunction(id => document.querySelector('[data-testid="export-task-id"]')?.textContent === id, id)
  }
}

test('export task UI uses the real temporary backend', async t => {
  const scenario = (name, run) => t.test(name, { skip: Boolean(process.env.EXPORT_UI_CASE) && !new RegExp(process.env.EXPORT_UI_CASE).test(name) }, run)
  const context = await fixture()
  try {
    await scenario('filter_empty_multiselect_is_shared_by_browser_requests', async () => {
      const { page, browserContext } = await pageFor(context)
      try {
        const selection = await page.evaluate(async () => {
          const api = await import('/src/api/exports.ts')
          return api.buildExportSelection('filtered', { difficulty: [], tag_ids: [] })
        })
        assert.deepEqual(selection, { scope: 'filtered', filters: {} })
        const preview = await context.api('/exports/preview-count', 'POST', selection)
        const listing = await context.api('/questions/?difficulty=&tag_id=')
        assert.equal(preview.count, listing.total)
      } finally { await browserContext.close() }
    })
    await scenario('filter_visible_list_preview_and_download_share_multiselect', async () => {
      const ownedQuestions = [], ownedSubjects = [], ownedTags = []
      let browserContext
      try {
        const subject = await context.api('/subjects/', 'POST', { name: '筛选矩阵科目' })
        ownedSubjects.push(subject.id)
        const child = await context.api('/subjects/', 'POST', { name: '筛选矩阵子科目', parent_id: subject.id })
        ownedSubjects.push(child.id)
        const tags = []
        for (const name of ['筛选标签一', '筛选标签二']) {
          const tag = await context.api('/tags/', 'POST', { name })
          tags.push(tag.id); ownedTags.push(tag.id)
        }
        for (const [subjectId, type, difficulty, tagId] of [
          [subject.id, 1, 1, tags[0]], [subject.id, 1, 3, tags[1]],
          [child.id, 1, 1, tags[0]], [subject.id, 2, 5, tags[1]],
        ]) {
          const row = await context.api('/questions/', 'POST', { subject_id: subjectId, type, difficulty,
            content: `筛选矩阵题目 ${ownedQuestions.length + 1}`, options: ['甲', '乙'],
            answer: type === 2 ? ['A', 'B'] : 'A', tag_ids: [tagId] })
          ownedQuestions.push(row.id)
        }
        const view = await pageFor(context)
        browserContext = view.browserContext
        const { page, dialog } = view
        await dialog.getByRole('button', { name: '关闭', exact: true }).click()
        await dialog.waitFor({ state: 'hidden' })
        await waitUntil(async () => await page.locator('.question-table-wrap .el-table__row').count() === 9)
        const afterListAction = async run => {
          const response = page.waitForResponse(r => r.request().method() === 'GET'
            && new URL(r.url()).pathname === '/api/questions/', { timeout: 8000 })
          const [, listed] = await Promise.all([run(), response])
          assert.equal(listed.status(), 200)
          // 遮罩淡出期间会有两个节点（leave-from / leave-to），strict 模式会直接报错。
          // 等它被彻底移除，比等某个节点"隐藏"更贴近"列表已就绪"。
          await waitUntil(async () => await page.locator('.question-table-wrap .el-loading-mask').count() === 0)
          return listed
        }
        await afterListAction(() => page.locator('.subject-tree .el-tree-node__label').filter({ hasText: /^筛选矩阵科目/ }).first().click())
        await afterListAction(async () => {
          await page.getByPlaceholder('搜索题目...').fill('筛选矩阵')
          await page.getByPlaceholder('搜索题目...').press('Enter')
        })
        await page.locator('.filter-bar .el-select').nth(0).click()
        await afterListAction(() => page.getByRole('option', { name: '单选', exact: true }).click())
        // 1440 宽下筛选栏是窄屏布局：难度/答案/收藏夹/标签收在「更多筛选」里，先展开再用。
        const moreFilters = page.locator('[data-testid="more-filters"]')
        if (await moreFilters.count()) await moreFilters.click()
        await afterListAction(() => page.locator('.filter-bar').getByText('易', { exact: true }).click())
        await afterListAction(() => page.locator('.filter-bar').getByText('中', { exact: true }).click())
        await page.locator('[data-testid="tag-filter"]').click()
        await afterListAction(() => page.getByRole('option', { name: '筛选标签一', exact: true }).click())
        const lastList = await afterListAction(() => page.getByRole('option', { name: '筛选标签二', exact: true }).click())
        await page.locator('.filter-bar .filter-label').first().click()
        const listing = (await lastList.json()).data
        // 科目筛选是整棵子树（question_filters.expand_subject_scope）：种子里的
        // 「筛选矩阵子科目」那一题也属于本子树，所以命中 3 条而不是 2 条。
        // 第 4 条是 type=2，被题型条件排除。
        assert.equal(listing.total, 3)
        assert.deepEqual(listing.items.map(row => row.id).sort((a, b) => a - b), ownedQuestions.slice(0, 3))
        const wire = new URL(lastList.url()).searchParams
        assert.equal(wire.get('difficulty'), '1,3')
        assert.equal(wire.get('tag_id'), tags.join(','))
        await snapshot(page, 'filter-list')
        await page.getByRole('button', { name: '导出', exact: true }).click()
        await dialog.getByText('当前筛选结果', { exact: true }).click()
        const previewResponse = page.waitForResponse(r => r.request().method() === 'POST'
          && new URL(r.url()).pathname === '/api/exports/preview-count')
        await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
        const preview = await previewResponse
        assert.equal((await preview.json()).data.count, 3)
        const selection = { scope: 'filtered', filters: { keyword: '筛选矩阵', type: 1,
          subject_id: subject.id, difficulty: [1, 3], tag_ids: tags } }
        assert.deepEqual(preview.request().postDataJSON(), selection)
        await snapshot(page, 'filter-preview')
        await dialog.getByText('JSON (.json)', { exact: true }).click()
        const createResponse = page.waitForResponse(r => r.request().method() === 'POST'
          && new URL(r.url()).pathname === '/api/exports/tasks')
        await dialog.getByRole('button', { name: '创建任务', exact: true }).click()
        const accepted = await createResponse
        assert.equal(accepted.status(), 202)
        assert.deepEqual(accepted.request().postDataJSON().selection, selection)
        const id = (await accepted.json()).data.id
        await waitTask(context, id, 'succeeded')
        await taskBox(dialog).getByRole('button', { name: '下载文件' }).waitFor()
        const received = page.waitForEvent('download')
        await taskBox(dialog).getByRole('button', { name: '下载文件' }).click()
        const download = await received
        const saved = path.join(context.root, 'filter-result.json')
        await download.saveAs(saved)
        const rows = JSON.parse(readFileSync(saved, 'utf8'))
        assert.deepEqual(rows.map(row => row.id), ownedQuestions.slice(0, 3))
      } finally {
        await browserContext?.close()
        for (const id of ownedQuestions) await context.api(`/questions/${id}`, 'DELETE')
        for (const id of ownedTags) await context.api(`/tags/${id}`, 'DELETE')
        for (const id of ownedSubjects.reverse()) await context.api(`/subjects/${id}`, 'DELETE')
      }
    })
    await scenario('empty_selection_never_exports_all', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        let creates = 0
        page.on('request', request => { if (request.method() === 'POST' && /\/exports\/(tasks|)$/.test(new URL(request.url()).pathname)) creates++ })
        await dialog.getByText('手动勾选', { exact: true }).click()
        await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
        await page.getByText('请先勾选要导出的题目', { exact: true }).first().waitFor()
        assert.equal(creates, 0)
      } finally { await browserContext.close() }
    })
    await scenario('response_loss_reuses_uuid', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        const inputs = []
        await page.route('**/api/exports/tasks', async route => {
          if (route.request().method() !== 'POST') return route.continue()
          inputs.push(route.request().postDataJSON())
          if (inputs.length === 1) { await route.fetch(); await route.abort('failed') }
          else await route.continue()
        })
        await create(dialog, true)
        await dialog.getByRole('button', { name: '重试创建', exact: true }).waitFor()
        await dialog.getByRole('button', { name: '重试创建', exact: true }).click()
        await dialog.locator('[data-testid="export-task-id"]').waitFor()
        await waitUntil(() => inputs.length === 2)
        assert.equal(inputs.length, 2)
        assert.equal(inputs[0].request_id, inputs[1].request_id)
      } finally { await browserContext.close() }
    })
    await scenario('closing_and_refreshing_restores_task', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        await create(dialog)
        const id = await dialog.locator('[data-testid="export-task-id"]').innerText()
        await dialog.getByRole('button', { name: '关闭', exact: true }).click()
        await page.reload()
        await page.getByRole('button', { name: '导出', exact: true }).click()
        assert.equal(await dialog.locator('[data-testid="export-task-id"]').innerText(), id)
      } finally { await browserContext.close() }
    })
    await scenario('expired_download_shows_message', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        await create(dialog)
        await dialog.getByRole('button', { name: '下载文件', exact: true }).waitFor()
        const id = await dialog.locator('[data-testid="export-task-id"]').innerText()
        await context.control(`/__test__/expire/${id}`)
        await dialog.getByRole('button', { name: '下载文件', exact: true }).click()
        await page.getByText('导出文件已过期，请重新创建', { exact: true }).first().waitFor()
        await taskBox(dialog).getByText('已过期', { exact: true }).waitFor()
        await snapshot(page, 'expired')
      } finally { await browserContext.close() }
    })
    await scenario('uncertain_create_survives_refresh_with_same_uuid', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        const inputs = []
        await page.route('**/api/exports/tasks', async route => {
          if (route.request().method() !== 'POST') return route.continue()
          inputs.push(route.request().postDataJSON())
          if (inputs.length === 1) { await route.fetch(); await route.abort('failed') }
          else await route.continue()
        })
        await create(dialog, true)
        // create() 在"丢响应"分支不等响应，所以必须先确认那次 POST 真的发出去了；
        // 否则可能还没发请求就刷新，后面的"重放"自然无从发生（CI 上的偶发就是这么来的）。
        await waitUntil(() => inputs.length === 1)
        await dialog.getByRole('button', { name: '重试创建', exact: true }).waitFor()
        await page.reload()
        // 刷新后、打开对话框之前读存储：此刻应用还没恢复/重放；
        // 待确认请求必须原样在库里且 request_id 不变（再晚一点它会被重放成功清掉）。
        const stored = JSON.parse(await page.evaluate(id => localStorage.getItem('export-tasks:v1:' + id),
          context.users[0].user.id))
        assert.equal(stored.requests.length, 1, '刷新后待确认请求不能丢')
        // 存活的必须是"这次真的发出去过"的那个请求（客户端可能已重放过，
        // 所以不能假定它一定是 inputs[0]），并且 id 必须是同一个。
        assert.ok(inputs.some(item => item.request_id === stored.requests[0].request_id),
          '刷新后保留的 request_id 必须是此前真实发出过的')
        await page.getByRole('button', { name: '导出', exact: true }).click()
        // 重开对话框后应用会用同一个 request_id 重放（幂等），不再建第二个任务。
        await waitUntil(() => inputs.length === 2, 20000)
        assert.equal(inputs[1].request_id, inputs[0].request_id, '重放必须复用同一个 request_id')
        await waitUntil(() => page.evaluate(id => JSON.parse(localStorage.getItem(`export-tasks:v1:${id}`)).requests.length === 0, context.users[0].user.id))
      } finally { await browserContext.close() }
    })
    await scenario('parameter_changes_use_a_new_request_uuid', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        const inputs = []
        await page.route('**/api/exports/tasks', async route => {
          if (route.request().method() !== 'POST') return route.continue()
          inputs.push(route.request().postDataJSON())
          if (inputs.length === 1) { await route.fetch(); await route.abort('failed') }
          else await route.continue()
        })
        await create(dialog, true)
        await dialog.getByRole('button', { name: '重试创建', exact: true }).waitFor()
        await dialog.getByText('CSV (.csv)', { exact: true }).click()
        await dialog.getByRole('button', { name: '重试创建', exact: true }).click()
        await waitUntil(() => inputs.length === 2)
        assert.notEqual(inputs[0].request_id, inputs[1].request_id)
        assert.equal(inputs[1].format, 'csv')
      } finally { await browserContext.close() }
    })
    await scenario('confirmed_validation_rejection_allows_a_new_request', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        const inputs = []
        await page.route('**/api/exports/tasks', async route => {
          if (route.request().method() !== 'POST') return route.continue()
          inputs.push(route.request().postDataJSON())
          if (inputs.length === 1) return route.fulfill({ status: 422, contentType: 'application/json',
            body: JSON.stringify({ code: 422, msg: '题目范围已变化，请重新查询', data: null }) })
          await route.continue()
        })
        await dialog.getByText('JSON (.json)', { exact: true }).click()
        await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
        await dialog.getByRole('button', { name: '创建任务', exact: true }).click()
        await page.getByText('题目范围已变化，请重新查询', { exact: true }).first().waitFor()
        await dialog.getByRole('button', { name: '创建任务', exact: true }).waitFor()
        await dialog.getByRole('button', { name: '创建任务', exact: true }).click()
        await waitUntil(() => inputs.length === 2)
        assert.notEqual(inputs[0].request_id, inputs[1].request_id)
      } finally { await browserContext.close() }
    })
    await scenario('duplicate_click_creates_one_task_and_selected_scope_is_explicit', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        await dialog.getByRole('button', { name: '关闭', exact: true }).click()
        await page.locator('.el-table__body-wrapper .el-checkbox').first().click()
        await page.getByRole('button', { name: '导出', exact: true }).click()
        await dialog.getByText('手动勾选', { exact: true }).click()
        await dialog.getByText('JSON (.json)', { exact: true }).click()
        await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
        const inputs = []
        page.on('request', request => { if (request.method() === 'POST' && new URL(request.url()).pathname === '/api/exports/tasks') inputs.push(request.postDataJSON()) })
        await dialog.getByRole('button', { name: '创建任务', exact: true }).dblclick()
        await waitUntil(() => inputs.length > 0)
        await sleep(200)
        assert.equal(inputs.length, 1)
        assert.equal(inputs[0].selection.scope, 'selected')
        assert.equal(inputs[0].selection.question_ids.length, 1)
      } finally { await browserContext.close() }
    })
    await scenario('scope_change_discards_a_late_preview_count', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      let release
      try {
        const gate = new Promise(resolve => { release = resolve })
        let received = false
        await page.route('**/api/exports/preview-count', async route => {
          const response = await route.fetch()
          received = true
          await gate
          await route.fulfill({ response })
        })
        await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
        await waitUntil(() => received)
        await dialog.getByText('手动勾选', { exact: true }).click()
        release()
        await sleep(100)
        assert.equal(await dialog.getByRole('button', { name: '创建任务', exact: true }).isDisabled(), true)
        assert.equal(await dialog.getByText(/将导出/).count(), 0)
      } finally { release?.(); await browserContext.close() }
    })
    await scenario('damaged_storage_does_not_block_or_export_all_from_empty_selection', async () => {
      const { page, browserContext, dialog } = await pageFor(context, 0, true)
      try {
        await dialog.getByText('手动勾选', { exact: true }).click()
        await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
        await page.getByText('请先勾选要导出的题目', { exact: true }).first().waitFor()
        await dialog.getByText('全部题目', { exact: true }).click()
        await create(dialog)
      } finally { await browserContext.close() }
    })
    await scenario('queued_running_cancelling_and_download_states_are_real', async () => {
      await waitUntil(async () => (await context.api('/exports/tasks')).items.every(item => !['queued', 'running', 'cancelling'].includes(item.status)))
      await context.control('/__test__/worker?hang=true')
      const blocker = await context.api('/exports/tasks', 'POST', { request_id: randomUUID(), format: 'json', watermark: true, selection: { scope: 'all' } })
      await waitTask(context, blocker.id, 'running')
      const { page, browserContext, dialog } = await pageFor(context)
      const owned = [blocker.id]
      try {
        await create(dialog)
        const queuedId = await taskId(dialog)
        owned.push(queuedId)
        await taskBox(dialog).getByText('排队中', { exact: true }).waitFor()
        await snapshot(page, 'queued')
        let polls = 0
        page.on('request', request => { if (request.method() === 'GET' && new URL(request.url()).pathname === `/api/exports/tasks/${queuedId}`) polls++ })
        await dialog.getByRole('button', { name: '关闭', exact: true }).click()
        const before = polls
        await sleep(2200)
        assert.equal(polls, before)
        await page.getByRole('button', { name: '导出', exact: true }).click()
        await taskBox(dialog).getByText('排队中', { exact: true }).waitFor()
        assert.equal(await taskId(dialog), queuedId)
        await taskBox(dialog).getByRole('button', { name: '取消任务' }).click()
        await taskBox(dialog).getByText('已取消', { exact: true }).waitFor()
        await snapshot(page, 'cancelled-queued')
        await context.api(`/exports/tasks/${blocker.id}/cancel`, 'POST')
        await waitTask(context, blocker.id, 'cancelled')
        await create(dialog)
        const runningId = await taskId(dialog)
        owned.push(runningId)
        await taskBox(dialog).getByText('执行中', { exact: true }).waitFor()
        assert.doesNotMatch(await taskBox(dialog).innerText(), /%/)
        await snapshot(page, 'running')
        await taskBox(dialog).getByRole('button', { name: '取消任务' }).click()
        await taskBox(dialog).getByText('正在取消', { exact: true }).waitFor()
        await snapshot(page, 'cancelling')
        await taskBox(dialog).getByText('已取消', { exact: true }).waitFor()
        await snapshot(page, 'cancelled-running')
        await context.control('/__test__/worker?hang=false')
        await create(dialog)
        await taskBox(dialog).getByText('导出成功', { exact: true }).waitFor()
        await snapshot(page, 'succeeded')
        await page.evaluate(() => {
          window.exportUrls = { created: [], revoked: [] }
          const create = URL.createObjectURL.bind(URL), revoke = URL.revokeObjectURL.bind(URL)
          URL.createObjectURL = blob => { const url = create(blob); window.exportUrls.created.push(url); return url }
          URL.revokeObjectURL = url => { window.exportUrls.revoked.push(url); revoke(url) }
        })
        const received = page.waitForEvent('download')
        await taskBox(dialog).getByRole('button', { name: '下载文件' }).click()
        assert.match((await received).suggestedFilename(), /\.json$/)
        const urls = await page.evaluate(() => window.exportUrls)
        assert.equal(urls.created.length, 1)
        assert.deepEqual(urls.revoked, urls.created)
      } finally {
        await context.control('/__test__/worker?hang=false')
        for (const id of owned) {
          const task = await context.api(`/exports/tasks/${id}`)
          if (['queued', 'running', 'cancelling'].includes(task.status)) await context.api(`/exports/tasks/${id}/cancel`, 'POST')
        }
        await browserContext.close()
      }
    })
    await scenario('poll_failures_back_off_and_recover_without_new_jobs', async () => {
      await context.control('/__test__/worker?hang=true')
      const { page, browserContext, dialog } = await pageFor(context)
      let id
      try {
        await create(dialog)
        id = await taskId(dialog)
        await taskBox(dialog).getByText('执行中', { exact: true }).waitFor()
        const attempts = []
        await page.route(`**/api/exports/tasks/${id}`, async route => {
          if (route.request().method() !== 'GET') return route.continue()
          attempts.push(Date.now())
          if (attempts.length <= 2) await route.abort('failed')
          else await route.continue()
        })
        await waitUntil(() => attempts.length >= 3, 18000)
        assert.ok(attempts[1] - attempts[0] >= 3500)
        assert.ok(attempts[2] - attempts[1] >= 7500 && attempts[2] - attempts[1] < 10500)
        await taskBox(dialog).getByRole('button', { name: '取消任务' }).click()
        await taskBox(dialog).getByText('已取消', { exact: true }).waitFor()
      } finally {
        await context.control('/__test__/worker?hang=false')
        if (id && ['queued', 'running'].includes((await context.api(`/exports/tasks/${id}`)).status)) await context.api(`/exports/tasks/${id}/cancel`, 'POST')
        await browserContext.close()
      }
    })
    await scenario('logout_clears_only_current_user_and_other_login_cannot_see_task', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        await create(dialog)
        const id = await taskId(dialog), other = context.users[1]
        await page.evaluate(otherId => localStorage.setItem(`export-tasks:v1:${otherId}`, JSON.stringify({ version: 1, requests: [] })), other.user.id)
        await dialog.getByRole('button', { name: '关闭', exact: true }).click()
        await page.getByRole('button', { name: '退出', exact: true }).click()
        assert.equal(await page.evaluate(id => localStorage.getItem(`export-tasks:v1:${id}`), context.users[0].user.id), null)
        assert.notEqual(await page.evaluate(id => localStorage.getItem(`export-tasks:v1:${id}`), other.user.id), null)
        await page.evaluate(other => {
          localStorage.setItem('auth_token', other.token.access_token)
          localStorage.setItem('auth_user', JSON.stringify(other.user))
          localStorage.setItem(`export-tasks:v1:${other.user.id}`, JSON.stringify({ version: 1, taskId: other.foreignTask, requests: [] }))
        }, { ...other, foreignTask: id })
        await page.goto(context.url + '/questions')
        await page.getByRole('button', { name: '导出', exact: true }).click()
        await dialog.getByText('暂无导出任务', { exact: true }).waitFor()
        assert.equal(await dialog.locator('[data-testid="export-task-id"]').count(), 0)
      } finally { await browserContext.close() }
    })
    await scenario('blob_401_clears_credentials_pending_requests_and_task_display', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        await create(dialog)
        await taskBox(dialog).getByRole('button', { name: '下载文件' }).waitFor()
        const id = await taskId(dialog)
        await page.route(`**/api/exports/tasks/${id}/download`, route => route.fulfill({ status: 401,
          contentType: 'application/json', body: JSON.stringify({ code: 401, msg: '登录已失效', data: null }) }))
        await taskBox(dialog).getByRole('button', { name: '下载文件' }).click()
        await page.getByText('登录已失效', { exact: true }).waitFor()
        const state = await page.evaluate(id => [localStorage.getItem('auth_token'), localStorage.getItem('auth_user'), localStorage.getItem(`export-tasks:v1:${id}`)], context.users[0].user.id)
        assert.deepEqual(state, [null, null, null])
        assert.equal(await dialog.locator('[data-testid="export-task-id"]').count(), 0)
      } finally { await browserContext.close() }
    })
    await scenario('real_output_budget_failure_has_no_download_button', async () => {
      const large = await context.control('/__test__/oversize')
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        await create(dialog)
        await taskBox(dialog).getByText('导出失败', { exact: true }).waitFor()
        assert.equal(await taskBox(dialog).getByRole('button', { name: '下载文件' }).count(), 0)
        await snapshot(page, 'failed')
      } finally {
        await context.api(`/questions/${large.id}`, 'DELETE')
        await browserContext.close()
      }
    })
    const many = await context.control('/__test__/many')
    await scenario('http_origin_creates_and_retries_with_a_secure_uuid', async () => {
      const { page, browserContext, dialog } = await pageFor(context, 0, false, context.httpUrl)
      try {
        assert.deepEqual(await page.evaluate(() => [isSecureContext, typeof crypto.randomUUID, typeof crypto.getRandomValues]),
          [false, 'undefined', 'function'])
        const inputs = []
        await page.route(context.httpUrl + '/api/exports/tasks', async route => {
          if (route.request().method() !== 'POST') return route.fallback()
          inputs.push(route.request().postDataJSON())
          if (inputs.length === 1) { await route.fetch({ url: route.request().url().replace(context.httpUrl, context.url) }); await route.abort('failed') }
          else await route.fallback()
        })
        await create(dialog, true)
        if (!inputs.length) throw new Error(await dialog.locator('.export-message').innerText())
        await dialog.getByRole('button', { name: '重试创建', exact: true }).waitFor()
        await dialog.getByRole('button', { name: '重试创建', exact: true }).click()
        await taskBox(dialog).getByText('导出成功', { exact: true }).waitFor({ timeout: 10000 })
        await waitUntil(() => inputs.length === 2)
        assert.equal(inputs.length, 2)
        assert.match(inputs[0].request_id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/)
        assert.equal(inputs[0].request_id, inputs[1].request_id)
      } finally { await browserContext.close() }
    })
    await scenario('configured_limit_recovers_uncertain_selected_request_above_500', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        const request = { request_id: randomUUID(), format: 'json', watermark: true,
          selection: { scope: 'selected', question_ids: many.ids } }
        const accepted = await context.api('/exports/tasks', 'POST', request)
        await waitTask(context, accepted.id, 'succeeded')
        await page.evaluate(({ userId, request }) => localStorage.setItem(`export-tasks:v1:${userId}`,
          JSON.stringify({ version: 1, requests: [request] })), { userId: context.users[0].user.id, request })
        const retried = page.waitForRequest(r => r.method() === 'POST'
          && new URL(r.url()).pathname === '/api/exports/tasks', { timeout: 4000 })
        await page.reload()
        await page.getByRole('button', { name: '导出', exact: true }).click()
        assert.deepEqual((await retried).postDataJSON(), request)
        await waitUntil(async () => await taskId(dialog) === accepted.id)
      } finally { await browserContext.close() }
    })
    await scenario('configured_limit_allows_all_scope_above_500', async () => {
      const { page, browserContext, dialog } = await pageFor(context)
      try {
        await dialog.getByRole('button', { name: '查询数量', exact: true }).click()
        await dialog.getByText('506', { exact: true }).waitFor()
        await waitUntil(() => dialog.getByRole('button', { name: '创建任务', exact: true }).isEnabled())
        await create(dialog)
        await taskBox(dialog).getByText('导出成功', { exact: true }).waitFor({ timeout: 10000 })
        assert.equal((await context.api(`/exports/tasks/${await taskId(dialog)}`)).total_count, 506)
      } finally { await browserContext.close() }
    })
  } finally { await context.close() }
})
