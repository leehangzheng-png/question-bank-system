import assert from 'node:assert/strict'
import { mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import { test } from 'node:test'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const summary = (over = {}) => ({
  batch_id: 'a'.repeat(32), status: 'running', corpus_root: 'E:\\学科题目\\数学专题',
  source_version_policy: 'analysis_only', dedup_scope: 'global', duplicate_policy: 'skip',
  subject_id: 1, tag_ids: [], auto_review: true,
  budget_snapshot: { smart_doc_max_images: 100, smart_doc_max_upload_mb: 30 },
  total_items: 60, succeeded: 19, skipped: 41, failed: 0, pending: 0,
  questions_expected: 696, questions_imported: 639, questions_skipped: 57,
  marker_mismatch: 2, by_skip_code: { version_policy: 26, budget: 4, structure: 9, formula: 1, no_importable_rows: 1 },
  elapsed_sec: 88.4, created_at: '2026-11-11T04:20:00', started_at: '2026-11-11T04:20:05',
  finished_at: null, error_code: null, lease_until: null, can_resume: false, ...over,
})

const itemRow = (over = {}) => ({
  ordinal: 1, rel_path: '培优专题/专题1.4 有理数的乘除（人教版）（解析版）.docx',
  sha256: 'b'.repeat(64), container: 'docx', status: 'imported', policy_decision: 'include',
  skip_code: null, skip_reason: null, error_code: null, error_message: null,
  preview_questions: 23, imported_questions: 21, skipped_questions: 2,
  blocked_rows: 0, unknown_answer_rows: 2, numbering_markers: 23, split_blocks: 21,
  row_skip_codes: { 4: 'answer_unknown', 9: 'answer_unknown' },
  elapsed_sec: 1.2, session_id: 'c'.repeat(32), import_record_id: 41, backup_id: '2', ...over,
})

// 详情区断言：原为显式 skip（P3 留痕），本轮按要求查实根因后启用。
for (const role of ['admin', 'viewer']) test(`BATCH01 ledger page as ${role}`,
  async () => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  let browser
  try {
    browser = await chromium.launch({ headless: true })
    const page = await browser.newPage({ viewport: { width: 1500, height: 1000 } })
    page.setDefaultTimeout(6000)
    await page.addInitScript(r => {
      localStorage.setItem('auth_token', 'isolated-batch-test')
      localStorage.setItem('auth_user', JSON.stringify({ username: 'tester', role: r }))
    }, role)

    const seen = []
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      const method = route.request().method()
      seen.push(`${method} ${url.pathname}${url.search}`)
      if (url.pathname.endsWith('/subjects/')) {
        return route.fulfill({ status: 200, contentType: 'application/json',
          body: JSON.stringify({ code: 0, msg: 'ok', data: [{ id: 1, name: '初中数学' }] }) })
      }
      if (url.pathname === '/api/imports/batch' && method === 'GET') {
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
          code: 0, msg: 'ok', data: { batches: [{ batch_id: 'a'.repeat(32), status: 'running',
            corpus_root: 'E:\\学科题目\\数学专题', source_version_policy: 'analysis_only',
            auto_review: true, total_items: 60, succeeded: 19, skipped: 41, failed: 0,
            created_at: '2026-11-11T04:20:00Z', started_at: null, finished_at: null }],
            total: 1 } }) })
      }
      if (url.pathname === '/api/imports/batch' && method === 'POST') {
        const body = JSON.parse(route.request().postData() || '{}')
        assert.equal(body.corpus_root, 'E:\\学科题目\\数学专题')
        assert.deepEqual(body.patterns, ['*.docx', '*.pdf'])
        assert.match(body.request_id, /^[0-9a-f]{32}$/)
        return route.fulfill({ status: 200, contentType: 'application/json',
          body: JSON.stringify({ code: 0, msg: 'ok', data: summary() }) })
      }
      if (/\/api\/imports\/batch\/[0-9a-f]{32}\/items$/.test(url.pathname)) {
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
          code: 0, msg: 'ok', data: { items: [itemRow(), itemRow({
            ordinal: 2, rel_path: '培优专题/专题1.5 有理数的乘方（人教版）（原卷版）.docx',
            status: 'skipped', skip_code: 'version_policy',
            skip_reason: '来源版本策略排除：同族已有另一版本', preview_questions: 0,
            imported_questions: 0, skipped_questions: 0, row_skip_codes: {}, backup_id: null,
          })], total: 2 } }) })
      }
      if (/\/api\/imports\/batch\/[0-9a-f]{32}$/.test(url.pathname) && method === 'GET') {
        return route.fulfill({ status: 200, contentType: 'application/json',
          body: JSON.stringify({ code: 0, msg: 'ok', data: summary() }) })
      }
      if (url.pathname.endsWith('/resume')) {
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
          code: 0, msg: 'ok', data: summary({ status: 'queued', can_resume: true }) }) })
      }
      if (url.pathname.endsWith('/cancel')) {
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
          code: 0, msg: 'ok', data: summary({ status: 'cancelling', can_resume: true }) }) })
      }
      return route.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ code: 0, msg: 'ok', data: [] }) })
    })

    await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/batch-import`)
    const main = page.locator('.app-main')
    await main.getByText('批量导入批次', { exact: true }).waitFor()

    // 点「查看台账」会派生两个请求：批次详情 + 逐件台账。断言必须等这两个响应真的回来。
    // P3 当时写的是等页面上的 '60'，而列表行的件数列也叫 60，于是详情还没到就断言，
    // 把「测试等错了元素」误判成「详情区没渲染」。这里改为等响应，断言本身一字不放宽。
    const detailResponse = page.waitForResponse(r =>
      /\/api\/imports\/batch\/[0-9a-f]{32}(\?.*)?$/.test(r.url()) && r.status() === 200)
    const itemsResponse = page.waitForResponse(r =>
      /\/api\/imports\/batch\/[0-9a-f]{32}\/items(\?.*)?$/.test(r.url()) && r.status() === 200)
    await page.getByRole('button', { name: '查看台账', exact: true }).first().click()
    await Promise.all([detailResponse, itemsResponse])

    // 三栏与原因分布必须可见，且数字来自台账而不是前端拼的
    await main.getByText('跳过原因分布', { exact: false }).first().waitFor()
    await main.getByText('60', { exact: true }).first().waitFor()
    assert.ok((await main.innerText()).includes('跳过原因分布'))
    assert.ok((await main.innerText()).includes('version_policy 26 件'))
    assert.ok((await main.innerText()).includes('逐行跳过 57'))

    // 逐行原因必须在台账表里看得见（这是 P4 整改清单的输入）
    const rows = await main.locator('table').last().innerText()
    assert.ok(rows.includes('answer_unknown') || (await main.innerText()).includes('2 行被挡'), rows)

    if (role === 'admin') {
      const created = page.waitForResponse(r => r.request().method() === 'POST'
        && r.url().endsWith('/api/imports/batch') && r.status() === 200)
      await main.getByRole('button', { name: '创建批次', exact: true }).click()
      await created
      assert.ok(seen.some(entry => entry.startsWith('POST /api/imports/batch')), seen.join('\n'))
    } else {
      // 非管理员必须连按钮都没有；.first() 返回 Locator，没有 .catch，之前那行一旦执行必抛
      assert.equal(await main.getByRole('button', { name: '创建批次', exact: true }).count(), 0)
      assert.ok((await main.innerText()).includes('当前账号不是管理员'))
      assert.ok(!seen.some(entry => entry.startsWith('POST /api/imports/batch')))
    }

    const shots = process.env.BATCH_SCREENSHOTS
    if (shots) {
      mkdirSync(shots, { recursive: true })
      await page.screenshot({ path: path.join(shots, `batch-${role}.png`), fullPage: true })
    }
  } finally {
    await browser?.close()
    await vite.close()
  }
})

test('BATCH02 lease wait is shown instead of a silent disabled button', async () => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  let browser
  try {
    browser = await chromium.launch({ headless: true })
    const page = await browser.newPage({ viewport: { width: 1500, height: 1000 } })
    page.setDefaultTimeout(6000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'isolated-batch-test')
      localStorage.setItem('auth_user', JSON.stringify({ username: 'tester', role: 'admin' }))
    })
    const leaseUntil = new Date(Date.now() + 9 * 60 * 1000).toISOString()
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      let data = []
      if (url.pathname === '/api/imports/batch') data = { batches: [{ batch_id: 'd'.repeat(32),
        status: 'running', corpus_root: 'E:/x', source_version_policy: 'analysis_only',
        auto_review: true, total_items: 60, succeeded: 3, skipped: 30, failed: 0,
        created_at: null, started_at: null, finished_at: null }], total: 1 }
      if (url.pathname.endsWith('/subjects/')) data = [{ id: 1, name: '初中数学' }]
      if (/\/api\/imports\/batch\/[0-9a-f]{32}\/items$/.test(url.pathname)) data = { items: [], total: 0 }
      if (/\/api\/imports\/batch\/[0-9a-f]{32}$/.test(url.pathname)) {
        data = summary({ batch_id: 'd'.repeat(32), status: 'running', pending: 27,
          succeeded: 3, skipped: 30, lease_until: leaseUntil, can_resume: false })
      }
      await route.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ code: 0, msg: 'ok', data }) })
    })
    await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/batch-import`)
    await page.getByRole('button', { name: '查看台账', exact: true }).first().click()
    const main = page.locator('.app-main')
    await main.getByText(/租约要到/).waitFor()
    const resume = main.getByRole('button', { name: /开始执行|撤销取消并继续/ }).first()
    assert.equal(await resume.isDisabled(), true, '租约未到期时续跑必须禁用')
    assert.ok((await main.innerText()).includes('27'), '未跑件数要可见')
  } finally {
    await browser?.close()
    await vite.close()
  }
})

test('BATCH03 maintenance-mode polling keeps the page usable', async () => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  let browser
  try {
    browser = await chromium.launch({ headless: true })
    const page = await browser.newPage({ viewport: { width: 1500, height: 1000 } })
    page.setDefaultTimeout(6000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'isolated-batch-test')
      localStorage.setItem('auth_user', JSON.stringify({ username: 'tester', role: 'admin' }))
    })
    let statusCalls = 0
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (/\/api\/imports\/batch\/[0-9a-f]{32}$/.test(url.pathname)) {
        statusCalls++
        if (statusCalls === 1) {
          return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({
            code: 'maintenance_mode', msg: 'backup_create', data: null }) })
        }
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
          code: 0, msg: 'ok', data: summary({ batch_id: 'e'.repeat(32), status: 'completed',
            pending: 0, can_resume: false }) }) })
      }
      let data = []
      if (url.pathname === '/api/imports/batch') data = { batches: [{ batch_id: 'e'.repeat(32),
        status: 'completed', corpus_root: 'E:/x', source_version_policy: 'analysis_only',
        auto_review: true, total_items: 60, succeeded: 19, skipped: 41, failed: 0,
        created_at: null, started_at: null, finished_at: null }], total: 1 }
      if (url.pathname.endsWith('/subjects/')) data = [{ id: 1, name: '初中数学' }]
      if (url.pathname.endsWith('/items')) data = { items: [], total: 0 }
      await route.fulfill({ status: 200, contentType: 'application/json',
        body: JSON.stringify({ code: 0, msg: 'ok', data }) })
    })
    await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/batch-import`)
    await page.getByRole('button', { name: '查看台账', exact: true }).first().click()
    const main = page.locator('.app-main')
    // 第一次读到维护模式：页面不得崩，必须给出解释并自动重试到真实状态
    await main.getByText('639', { exact: false }).waitFor({ timeout: 15000 })
    assert.ok(statusCalls >= 2, `应当重试过：${statusCalls}`)
    assert.ok(!(await main.innerText()).includes('请求失败（HTTP 503）'))
  } finally {
    await browser?.close()
    await vite.close()
  }
})
