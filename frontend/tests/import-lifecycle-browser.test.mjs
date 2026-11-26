import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { mkdirSync, realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const screenshots = process.env.IMPORT_UI_SCREENSHOTS
const question = (id, content) => ({ id, content, type: 1, difficulty: 3,
  subject_id: 1, options: ['甲', '乙'], answer: 'A', explanation: '', images: [], tags: [],
  created_at: '', updated_at: '' })
const listing = rows => ({ items: rows, total: rows.length, page: 1, page_size: 10 })
const reply = (route, data, status = 200) => route.fulfill({ status, contentType: 'application/json',
  body: JSON.stringify({ code: status === 200 ? 0 : status, msg: status === 200 ? 'ok' : '测试读取失败', data }) })

function heldReply(route, data, status = 200) {
  let release
  const gate = new Promise(resolve => { release = resolve })
  const done = gate.then(async () => {
    // A superseded request may already be cancelled by the browser.
    try { await reply(route, data, status) } catch (error) {
      if (!/closed|disposed|Invalid InterceptionId|already handled|Target page|Response has been disposed/i.test(String(error))) throw error
    }
  })
  return { done, release: async () => { release(); await done } }
}
async function settle(page) {
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
}
async function until(check) {
  const deadline = Date.now() + 5000
  while (!await check()) {
    assert.ok(Date.now() < deadline, 'expected UI/request state did not appear')
    await new Promise(resolve => setTimeout(resolve, 20))
  }
}
async function capture(page, name) {
  if (!screenshots) return
  mkdirSync(screenshots, { recursive: true })
  await page.evaluate(async () => {
    const finite = document.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity)
    await Promise.all(finite.map(a => a.finished.catch(() => {})))
  })
  await page.screenshot({ path: path.join(screenshots, name + '.png') })
}

test('import work belongs to its current dialog and preview', async t => {
  const vite = await createServer({ root: frontend, server: { host: '127.0.0.1', port: 0,
    fs: { allow: [frontend, realpathSync(path.join(frontend, 'node_modules'))] } } })
  await vite.listen()
  const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
  const browser = await chromium.launch({ headless: true })
  const scenario = (name, run, options = {}) => t.test(name, { skip: Boolean(process.env.IMPORT_UI_CASE)
    && !new RegExp(process.env.IMPORT_UI_CASE).test(name) }, async () => {
    const context = await browser.newContext({ viewport: { width: 1440, height: 960 } })
    const page = await context.newPage()
    page.setDefaultTimeout(5000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'owned-read-order-fixture')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: '读取顺序测试', role: 'admin' }))
    })
    if (options.pending) await page.addInitScript(sessionId => {
      sessionStorage.setItem('question-bank:pending-smart-doc-confirm', JSON.stringify({ sessionId, indices: [1] }))
    }, options.pending)
    const held = []
    let initialTags
    let intercept = async () => false
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (options.delayInitialTags && url.pathname === '/api/tags/' && !initialTags) {
        initialTags = heldReply(route, [])
        held.push(initialTags)
        return
      }
      if (await intercept(route, url)) return
      let data = []
      if (options.pending && url.pathname === '/api/imports/smart-doc/' + options.pending) data = { session_id: options.pending, status: 'ready', result: null, confirmation: null }
      if (url.pathname === '/api/questions/') data = listing([question(1, '第一题'), question(2, '第二题')])
      if (/\/questions\/\d+$/.test(url.pathname)) data = question(Number(url.pathname.split('/').at(-1)), '默认题干')
      if (url.pathname === '/api/subjects/') data = [{ id: 1, name: '测试科目', parent_id: null, sort: 0 }]
      await reply(route, data)
    })
    const hold = (route, data, status) => { const response = heldReply(route, data, status); held.push(response); return response }
    try {
      await page.goto(origin + '/questions')
      if (!options.delayInitialTags) await page.getByText('第一题', { exact: true }).waitFor()
      const search = async text => {
        await page.getByPlaceholder('搜索题目...').fill(text)
        await page.getByPlaceholder('搜索题目...').press('Enter')
      }
      await page.getByRole('button', { name: '导入', exact: true }).click()
      const dialog = page.getByRole('dialog', { name: '导入题目', exact: true })
      await dialog.waitFor()
      await run({ page, dialog, search, hold, initialTags: () => initialTags, intercept: fn => { intercept = fn } })
    } finally {
      for (const response of held) await response.release()
      await context.close()
    }
  })

const smartQuestion = content => ({ index: 1, type: 1, type_name: '单选题', difficulty: 3, content, content_full: content, options: ['甲', '乙'], answer: 'A', explanation: null, token: content, uncertain: false })
const preview = name => ({ filename: name + '.csv', format: 'csv', source_fingerprint: name,
  total_count: 1, duplicate_count: 0, parse_error_count: 0, parse_errors: [],
  items: [{ token: name, row: 1, content: name, is_duplicate: false }] })
async function fileInput(dialog, tab, filename) {
  await dialog.getByRole('tab', { name: tab, exact: true }).click()
  const pane = dialog.getByRole('tabpanel', { name: tab, exact: true })
  await pane.locator('input[type=file]').setInputFiles({ name: filename, mimeType: 'text/csv', buffer: Buffer.from('content,answer\n测试,A') })
}
  try {
    for (const delayed of [false, true]) await scenario(delayed
      ? 'closed_document_preview_does_not_create_a_late_object_url'
      : 'document_preview_uses_authenticated_blob_and_releases_it_on_close',
      async ({ page, dialog, intercept }) => {
        const id = 'd'.repeat(32)
        const url = `/uploads/smart_doc/${id}/img_0.png`
        const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEUlEQVR4nGP8z4AATEhsPBwAM9EBBzDn4UwAAAAASUVORK5CYII=', 'base64')
        let received, release
        const gate = new Promise(resolve => { release = resolve })
        await page.evaluate(() => {
          window.previewBlobs = { created: [], revoked: [] }
          const create = URL.createObjectURL.bind(URL), revoke = URL.revokeObjectURL.bind(URL)
          URL.createObjectURL = blob => { const url = create(blob); window.previewBlobs.created.push(url); return url }
          URL.revokeObjectURL = url => { window.previewBlobs.revoked.push(url); revoke(url) }
        })
        await page.route('**/uploads/smart_doc/**', async route => {
          received = route.request().headers()
          if (delayed) await gate
          try { await route.fulfill({ contentType: 'image/png', body: png }) }
          catch (error) { if (!/closed|disposed|already handled|Invalid InterceptionId/i.test(String(error))) throw error }
        })
        intercept(async (route, parsed) => {
          if (parsed.pathname === '/api/imports/smart-doc') {
            await reply(route, { total_count: 1, session_id: id, questions: [{ ...smartQuestion('受保护文档图片'), image_urls: [url] }] })
            return true
          }
          return false
        })
        try {
          await fileInput(dialog, '文档导入', 'preview.docx')
          await until(() => received)
          assert.equal(received.authorization, 'Bearer owned-read-order-fixture')
          if (!delayed) {
            await until(() => page.evaluate(() => {
              const image = [...document.querySelectorAll('img')].find(img => img.src.startsWith('blob:'))
              return image?.complete && image.naturalWidth > 0
            }))
            await capture(page, 'authenticated-document-preview')
          }
          await dialog.getByRole('button', { name: '取消', exact: true }).click()
          release()
          await settle(page)
          const blobs = await page.evaluate(() => window.previewBlobs)
          if (delayed) assert.deepEqual(blobs.created, [])
          else { assert.equal(blobs.created.length, 1); assert.deepEqual(blobs.revoked, blobs.created) }
        } finally { release() }
      })
    await scenario('older_file_preview_cannot_replace_latest_upload_or_confirm_source', async ({ page, dialog, hold, intercept }) => {
      let old, latest, confirmed
      intercept(async (route, url) => {
        if (url.pathname === '/api/imports/preview') {
          if (!old) old = hold(route, preview('旧文件'))
          else latest = hold(route, preview('新文件'))
          return true
        }
        if (url.pathname === '/api/imports/confirm') {
          confirmed = route.request().postDataBuffer().toString('utf8')
          await reply(route, { filename: '新文件.csv', format: 'csv', total: 1, success: 1, fail: 0 }); return true
        }
        return false
      })
      await fileInput(dialog, '文件导入', '旧文件.csv'); await until(() => old)
      await fileInput(dialog, '文件导入', '新文件.csv'); await until(() => latest)
      await latest.release()
      await dialog.getByText('新文件', { exact: true }).waitFor()
      await old.release(); await settle(page)
      assert.equal(await dialog.getByText('新文件', { exact: true }).count(), 1)
      assert.equal(await dialog.getByText('旧文件', { exact: true }).count(), 0)
      await dialog.getByRole('button', { name: '确认导入', exact: true }).click()
      await until(() => confirmed)
      assert.ok(confirmed.includes('filename="新文件.csv"'))
      assert.ok(confirmed.includes('["新文件"]'))
      assert.ok(!confirmed.includes('旧文件'))
      await dialog.getByText('导入完成', { exact: true }).waitFor()
    })

    await scenario('closed_doc_parse_is_released_without_polluting_reopened_dialog', async ({ page, dialog, hold, intercept }) => {
      let old
      const cancelled = []
      intercept(async (route, url) => {
        if (url.pathname === '/api/imports/smart-doc' && route.request().method() === 'POST') {
          old = hold(route, { session_id: 'aaaaaaaaaaaa', total_count: 1, questions: [smartQuestion('旧文档')] }); return true
        }
        if (url.pathname.startsWith('/api/imports/smart-doc/') && route.request().method() === 'DELETE') {
          cancelled.push(url.pathname.split('/').at(-1)); await reply(route, {}); return true
        }
        return false
      })
      await fileInput(dialog, '文档导入', '旧文档.docx'); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      await page.getByRole('button', { name: '导入', exact: true }).click()
      await dialog.getByRole('tab', { name: '文档导入', exact: true }).click()
      await old.release(); await settle(page)
      await until(() => cancelled.includes('aaaaaaaaaaaa'))
      assert.equal(await dialog.getByText('旧文档', { exact: true }).count(), 0)
      await dialog.getByText('拖拽文档到此处或', { exact: false }).waitFor()
      await capture(page, 'closed-doc-return')
    })

    await scenario('closed_smart_parse_cannot_trigger_quick_import_in_new_dialog', async ({ page, dialog, hold, intercept }) => {
      let old, confirmations = 0
      intercept(async (route, url) => {
        if (url.pathname === '/api/imports/smart-parse') {
          old = hold(route, { mode: 'ai', draft_id: 'aaaaaaaaaaaa', version: 1, total_count: 1, questions: [smartQuestion('旧智能题目')] }); return true
        }
        if (url.pathname === '/api/imports/smart-parse/confirm') {
          confirmations++; await reply(route, { success: 1, fail: 0 }); return true
        }
        return false
      })
      const text = dialog.locator('textarea')
      await dialog.getByRole('tab', { name: '智能识别', exact: true }).click()
      await text.fill('第一份智能识别文本足够长度')
      await dialog.getByRole('button', { name: /AI 智能解析/ }).click(); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      await page.getByRole('button', { name: '导入', exact: true }).click()
      await dialog.getByRole('tab', { name: '智能识别', exact: true }).click()
      await text.fill('新窗口的文本保持原样')
      await dialog.getByText('快速录入（仅无警告且答案明确时自动导入）', { exact: true }).click()
      await old.release(); await settle(page)
      assert.equal(confirmations, 0)
      assert.equal(await text.inputValue(), '新窗口的文本保持原样')
      assert.equal(await dialog.getByText('旧智能题目', { exact: true }).count(), 0)
    })

    await scenario('late_doc_confirmation_keeps_new_pending_record_and_preview', async ({ page, dialog, hold, intercept }) => {
      let oldConfirm, newConfirm, uploads = 0
      const result = { filename: '文档.docx', format: 'docx', total: 1, success: 1, fail: 0 }
      const cancelled = []
      intercept(async (route, url) => {
        if (url.pathname === '/api/imports/smart-doc') {
          uploads++
          await reply(route, { session_id: uploads === 1 ? 'aaaaaaaaaaaa' : 'bbbbbbbbbbbb', total_count: 1, questions: [smartQuestion(uploads === 1 ? '第一份文档' : '第二份文档')] }); return true
        }
        if (url.pathname === '/api/imports/smart-doc/confirm') {
          const body = route.request().postDataJSON()
          assert.deepEqual(body.selected_indices, [1])
          if (body.session_id === 'aaaaaaaaaaaa') oldConfirm = hold(route, result)
          else newConfirm = hold(route, result)
          return true
        }
        if (url.pathname === '/api/imports/smart-doc/aaaaaaaaaaaa') {
          if (route.request().method() === 'DELETE') { cancelled.push('aaaaaaaaaaaa'); await reply(route, {}) }
          else await reply(route, { session_id: 'aaaaaaaaaaaa', status: 'ready', result: null, confirmation: null })
          return true
        }
        return false
      })
      await fileInput(dialog, '文档导入', '第一份.docx')
      await dialog.getByText('第一份文档', { exact: true }).waitFor()
      await dialog.locator('.el-table__body .el-checkbox').click()
      await dialog.getByRole('button', { name: '确认导入（1 条）', exact: true }).click(); await until(() => oldConfirm)
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      assert.equal(cancelled.length, 0)
      await page.getByRole('button', { name: '导入', exact: true }).click()
      await dialog.getByRole('button', { name: '放弃上次会话', exact: true }).click()
      await fileInput(dialog, '文档导入', '第二份.docx')
      await dialog.getByText('第二份文档', { exact: true }).waitFor()
      await dialog.locator('.el-table__body .el-checkbox').click()
      await dialog.getByRole('button', { name: '确认导入（1 条）', exact: true }).click(); await until(() => newConfirm)
      await oldConfirm.release(); await settle(page)
      assert.equal(await dialog.getByText('第二份文档', { exact: true }).count(), 1)
      assert.deepEqual(await page.evaluate(() => JSON.parse(sessionStorage.getItem('question-bank:pending-smart-doc-confirm'))), { sessionId: 'bbbbbbbbbbbb', indices: [1], subjectId: null, tagIds: [] })
      assert.equal(await dialog.getByRole('button', { name: '确认导入（1 条）', exact: true }).isDisabled(), true)
      await newConfirm.release()
      await dialog.getByText('导入完成', { exact: true }).waitFor()
      assert.equal(await page.evaluate(() => sessionStorage.getItem('question-bank:pending-smart-doc-confirm')), null)
      await capture(page, 'doc-confirm-result')
    })

    await scenario('late_file_confirmation_does_not_complete_new_file_preview', async ({ page, dialog, hold, intercept }) => {
      let oldConfirm, uploads = 0
      intercept(async (route, url) => {
        if (url.pathname === '/api/imports/preview') { await reply(route, preview(++uploads === 1 ? '待确认旧文件' : '新窗口文件')); return true }
        if (url.pathname === '/api/imports/confirm') { oldConfirm = hold(route, { success: 1, fail: 0 }); return true }
        return false
      })
      await fileInput(dialog, '文件导入', '旧文件.csv')
      await dialog.getByText('待确认旧文件', { exact: true }).waitFor()
      await dialog.getByRole('button', { name: '确认导入', exact: true }).click(); await until(() => oldConfirm)
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      await page.getByRole('button', { name: '导入', exact: true }).click()
      await fileInput(dialog, '文件导入', '新文件.csv')
      await dialog.getByText('新窗口文件', { exact: true }).waitFor()
      await oldConfirm.release(); await settle(page)
      assert.equal(await dialog.getByText('新窗口文件', { exact: true }).count(), 1)
      assert.equal(await dialog.getByText('导入完成', { exact: true }).count(), 0)
    })

    await scenario('latest_recovery_status_owns_retry_actions', async ({ page, dialog, hold, intercept }) => {
      let old, queries = 0
      await dialog.getByRole('button', { name: '重试上次确认', exact: true }).waitFor()
      intercept(async (route, url) => {
        if (url.pathname !== '/api/imports/smart-doc/aaaaaaaaaaaa') return false
        queries++
        const status = { session_id: 'aaaaaaaaaaaa', status: queries === 1 ? 'ready' : 'confirming', result: null, confirmation: null }
        if (queries === 1) old = hold(route, status)
        else await reply(route, status)
        return true
      })
      await dialog.getByRole('button', { name: '查询上次导入状态', exact: true }).click(); await until(() => old)
      await dialog.getByRole('button', { name: '查询上次导入状态', exact: true }).click()
      await until(() => queries === 2)
      await until(async () => await dialog.getByRole('button', { name: '重试上次确认', exact: true }).count() === 0)
      await old.release(); await settle(page)
      assert.equal(await dialog.getByRole('button', { name: '重试上次确认', exact: true }).count(), 0)
      assert.equal(await dialog.getByRole('button', { name: '放弃上次会话', exact: true }).count(), 0)
      assert.deepEqual(await page.evaluate(() => JSON.parse(sessionStorage.getItem('question-bank:pending-smart-doc-confirm'))), { sessionId: 'aaaaaaaaaaaa', indices: [1] })
      await capture(page, 'pending-confirming')
    }, { pending: 'aaaaaaaaaaaa' })

    await scenario('leaving_smart_tab_prevents_late_automatic_confirmation', async ({ page, dialog, hold, intercept }) => {
      let old, confirmations = 0
      intercept(async (route, url) => {
        if (url.pathname === '/api/imports/smart-parse') { old = hold(route, { mode: 'ai', draft_id: 'aaaaaaaaaaaa', version: 1, total_count: 1, questions: [smartQuestion('离开页签前的题目')] }); return true }
        if (url.pathname === '/api/imports/smart-parse/confirm') { confirmations++; await reply(route, { success: 1, fail: 0 }); return true }
        return false
      })
      await dialog.getByRole('tab', { name: '智能识别', exact: true }).click()
      await dialog.locator('textarea').fill('旧页签的快速录入足够字符')
      await dialog.getByText('快速录入（仅无警告且答案明确时自动导入）', { exact: true }).click()
      await dialog.getByRole('button', { name: /AI 智能解析/ }).click(); await until(() => old)
      await dialog.getByRole('tab', { name: '文件导入', exact: true }).click()
      await old.release(); await settle(page)
      assert.equal(confirmations, 0)
      await dialog.getByRole('tab', { name: '智能识别', exact: true }).click()
      assert.equal(await dialog.locator('textarea').inputValue(), '旧页签的快速录入足够字符')
      assert.equal(await dialog.getByRole('button', { name: /AI 智能解析/ }).isEnabled(), true)
    })

    await scenario('late_subject_choices_cannot_replace_new_dialog_metadata', async ({ page, dialog, hold, intercept }) => {
      let old, reads = 0
      intercept(async (route, url) => {
        if (url.pathname !== '/api/subjects/') return false
        if (++reads === 1) old = hold(route, [{ id: 1, name: '旧窗口科目', parent_id: null, sort: 0 }])
        else await reply(route, [{ id: 2, name: '当前窗口科目', parent_id: null, sort: 0 }])
        return true
      })
      await dialog.getByRole('tab', { name: '智能识别', exact: true }).click()
      await dialog.locator('.import-meta-row .el-select').first().click(); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      await page.getByRole('button', { name: '导入', exact: true }).click()
      await dialog.locator('.import-meta-row .el-select').first().click()
      await page.getByRole('option', { name: '当前窗口科目', exact: true }).waitFor()
      await old.release(); await settle(page)
      assert.equal(await page.getByRole('option', { name: '当前窗口科目', exact: true }).count(), 1)
      assert.equal(await page.getByRole('option', { name: '旧窗口科目', exact: true }).count(), 0)
    })

    await scenario('late_doc_failure_does_not_show_an_error_in_new_dialog', async ({ page, dialog, hold, intercept }) => {
      let old
      intercept(async (route, url) => {
        if (url.pathname !== '/api/imports/smart-doc') return false
        old = hold(route, null, 500); return true
      })
      await fileInput(dialog, '文档导入', '失败旧文档.docx'); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      await page.getByRole('button', { name: '导入', exact: true }).click()
      await old.release(); await settle(page)
      assert.equal(await page.locator('.el-message--error:visible').count(), 0)
      await dialog.getByText('拖拽文档到此处或', { exact: false }).waitFor()
    })

    await scenario('double_doc_upload_releases_old_session_and_keeps_latest_loading', async ({ page, dialog, hold, intercept }) => {
      let old, latest
      const cancelled = []
      intercept(async (route, url) => {
        if (url.pathname === '/api/imports/smart-doc') {
          if (!old) old = hold(route, { session_id: 'aaaaaaaaaaaa', total_count: 1, questions: [smartQuestion('旧上传')] })
          else latest = hold(route, { session_id: 'bbbbbbbbbbbb', total_count: 1, questions: [smartQuestion('最新上传')] })
          return true
        }
        if (url.pathname.startsWith('/api/imports/smart-doc/') && route.request().method() === 'DELETE') {
          cancelled.push(url.pathname.split('/').at(-1))
          // Expiry may have cleaned the directory before the browser cleanup arrives.
          await reply(route, null, 404); return true
        }
        return false
      })
      await fileInput(dialog, '文档导入', '旧上传.docx'); await until(() => old)
      await fileInput(dialog, '文档导入', '最新上传.docx'); await until(() => latest)
      await old.release(); await until(() => cancelled.includes('aaaaaaaaaaaa'))
      await dialog.getByText('正在提取并识别题目，扫描文档处理可能需要约 2 分钟...', { exact: false }).waitFor()
      assert.equal(await dialog.getByText('旧上传', { exact: true }).count(), 0)
      await capture(page, 'latest-doc-loading')
      await latest.release()
      await dialog.getByText('最新上传', { exact: true }).waitFor()
      await capture(page, 'latest-doc-preview')
      await dialog.getByRole('button', { name: '返回', exact: true }).click()
      await until(() => cancelled.includes('bbbbbbbbbbbb'))
      assert.equal(await page.locator('.el-message--error:visible').count(), 0)
      assert.equal(await dialog.getByText('最新上传', { exact: true }).count(), 0)
      await dialog.getByText('拖拽文档到此处或', { exact: false }).waitFor()
    })
    await scenario('ready_doc_session_is_released_when_dialog_closes', async ({ dialog, intercept }) => {
      let cancelled
      intercept(async (route, url) => {
        if (url.pathname === '/api/imports/smart-doc') { await reply(route, { session_id: 'cccccccccccc', total_count: 1, questions: [smartQuestion('关闭前预览')] }); return true }
        if (url.pathname === '/api/imports/smart-doc/cccccccccccc' && route.request().method() === 'DELETE') { cancelled = true; await reply(route, {}); return true }
        return false
      })
      await fileInput(dialog, '文档导入', '关闭.docx')
      await dialog.getByText('关闭前预览', { exact: true }).waitFor()
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await until(() => cancelled)
    })
    await scenario('smart_confirmation_captures_edited_payload_and_cannot_complete_new_preview', async ({ page, dialog, hold, intercept }) => {
      let old, confirmations = 0, parses = 0
      intercept(async (route, url) => {
        if (url.pathname === '/api/imports/smart-parse') {
          await reply(route, { mode: 'ai', draft_id: ++parses === 1 ? 'aaaaaaaaaaaa' : 'bbbbbbbbbbbb', version: 1, total_count: 1, questions: [smartQuestion(parses === 1 ? '原智能题干' : '新智能题干')] }); return true
        }
        if (url.pathname === '/api/imports/smart-parse/confirm') {
          confirmations++
          const body = route.request().postDataJSON()
          assert.equal(body.draft_id, 'aaaaaaaaaaaa')
          assert.equal(body.questions[0].content_full, '已修正的题干')
          assert.equal(body.questions[0].answer, 'B')
          old = hold(route, { success: 1, fail: 0 }); return true
        }
        return false
      })
      await dialog.getByRole('tab', { name: '智能识别', exact: true }).click()
      await dialog.locator('textarea').fill('智能题目第一份足够长度')
      await dialog.getByRole('button', { name: /AI 智能解析/ }).click()
      await dialog.getByText('原智能题干', { exact: true }).waitFor()
      await dialog.getByPlaceholder('编辑 LaTeX 源码').fill('已修正的题干')
      await dialog.locator('.el-table__body .el-input__inner').last().fill('B')
      await dialog.locator('.el-table__body .el-checkbox').click()
      await dialog.getByRole('button', { name: '确认导入（1 条）', exact: true }).dblclick(); await until(() => old)
      assert.equal(await dialog.getByRole('button', { name: '返回修改', exact: true }).isDisabled(), true)
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      await page.getByRole('button', { name: '导入', exact: true }).click()
      await dialog.locator('textarea').fill('智能题目第二份足够长度')
      await dialog.getByRole('button', { name: /AI 智能解析/ }).click()
      await dialog.getByText('新智能题干', { exact: true }).waitFor()
      await old.release(); await settle(page)
      assert.equal(confirmations, 1)
      assert.equal(await dialog.getByText('新智能题干', { exact: true }).count(), 1)
      assert.equal(await dialog.getByText('导入完成', { exact: true }).count(), 0)
      await capture(page, 'new-smart-preview')
    })
    await scenario('lost_doc_confirmation_is_recovered_after_reopening', async ({ page, dialog, hold, intercept }) => {
      let old
      const cancelled = []
      intercept(async (route, url) => {
        if (url.pathname === '/api/imports/smart-doc') { await reply(route, { session_id: 'aaaaaaaaaaaa', total_count: 1, questions: [smartQuestion('待恢复题目')] }); return true }
        if (url.pathname === '/api/imports/smart-doc/confirm') { old = hold(route, null, 500); return true }
        if (url.pathname === '/api/imports/smart-doc/aaaaaaaaaaaa') {
          if (route.request().method() === 'DELETE') { cancelled.push('aaaaaaaaaaaa'); await reply(route, {}) }
          else await reply(route, { session_id: 'aaaaaaaaaaaa', status: 'completed', result: { success: 1, fail: 0 }, confirmation: { selected_indices: [1], subject_id: null, tag_ids: [] } })
          return true
        }
        return false
      })
      await fileInput(dialog, '文档导入', '待恢复.docx')
      await dialog.getByText('待恢复题目', { exact: true }).waitFor()
      await dialog.locator('.el-table__body .el-checkbox').click()
      await dialog.getByRole('button', { name: '确认导入（1 条）', exact: true }).click(); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      await old.release(); await settle(page)
      assert.deepEqual(await page.evaluate(() => JSON.parse(sessionStorage.getItem('question-bank:pending-smart-doc-confirm'))), { sessionId: 'aaaaaaaaaaaa', indices: [1], subjectId: null, tagIds: [] })
      assert.equal(cancelled.length, 0)
      assert.equal(await page.locator('.el-message--error:visible').count(), 0)
      await page.getByRole('button', { name: '导入', exact: true }).click()
      await dialog.getByText('导入完成', { exact: true }).waitFor()
      assert.equal(await page.evaluate(() => sessionStorage.getItem('question-bank:pending-smart-doc-confirm')), null)
      await capture(page, 'recovered-doc-result')
    })
    await scenario('current_doc_parse_failure_remains_visible_and_upload_can_retry', async ({ page, dialog, intercept }) => {
      intercept(async (route, url) => {
        if (url.pathname !== '/api/imports/smart-doc') return false
        await reply(route, null, 500); return true
      })
      await fileInput(dialog, '文档导入', '当前失败.docx')
      await page.getByText('测试读取失败', { exact: true }).first().waitFor()
      await until(async () => await dialog.getByText('正在提取并识别题目，扫描文档处理可能需要约 2 分钟...', { exact: false }).count() === 0)
      await dialog.getByText('拖拽文档到此处或', { exact: false }).waitFor()
      assert.equal(await dialog.getByRole('button', { name: /确认导入/ }).count(), 0)
    })
    await scenario('background_cleanup_401_still_clears_authentication', async ({ page, dialog, hold, intercept }) => {
      let old
      intercept(async (route, url) => {
        if (url.pathname === '/api/imports/smart-doc') { old = hold(route, { session_id: 'aaaaaaaaaaaa', total_count: 1, questions: [smartQuestion('认证过期前的解析')] }); return true }
        if (url.pathname === '/api/imports/smart-doc/aaaaaaaaaaaa') { await reply(route, null, 401); return true }
        return false
      })
      await fileInput(dialog, '文档导入', '认证.docx'); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      await old.release()
      await until(async () => await page.evaluate(() => localStorage.getItem('auth_token')) === null)
      assert.equal(await page.evaluate(() => localStorage.getItem('auth_user')), null)
      await page.getByText('测试读取失败', { exact: true }).waitFor()
    })
  } finally { await browser.close(); await vite.close() }
})
