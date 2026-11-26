import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { mkdirSync, realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const artifactRoot = process.env.IMAGE_ASSIGNMENT_ARTIFACTS || path.join(root, 'node_modules/.cache/image-assignment-test')
const reply = (route, data) => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ code: 0, msg: 'ok', data }) })

test('unassigned images can be placed, saved, reopened and reviewed in each field', async t => {
  const vite = await createServer({ root, cacheDir: path.join(artifactRoot, 'vite-cache'),
    server: { host: '127.0.0.1', port: 0, fs: { allow: [root, realpathSync(path.join(root, 'node_modules'))] } } })
  await vite.listen()
  let browser
  try {
    browser = await chromium.launch({ headless: true })
    for (const target of ['题干', '选项 B', '解析 / 来源核对']) await t.test(target, async () => {
      const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } })
      const page = await context.newPage()
      page.setDefaultTimeout(7000)
      const errors = []
      page.on('pageerror', error => errors.push(String(error)))
      const sid = 'a'.repeat(32), urls = [0, 1, 2].map(i => `/uploads/smart_doc/${sid}/img_${i}.png`)
      const state = { session_id: sid, version: 1, status: 'ready', expires_at: '2027-01-01T00:00:00Z',
        image_urls: urls, image_count: 3, unassigned_image_urls: [urls[2]], remaining: 2, reviewed: 0, batches: {},
        questions: [1, 2].map(index => ({ index, type: 1, type_name: '单选题', difficulty: 3,
          content: `题目${index}`, content_full: `题目${index} {{img:${index - 1}}}`, options: ['A. 甲', 'B. 乙'],
          answer: 'A', explanation: '', uncertain: true, image_urls: [urls[index - 1]], answer_status: 'pending', imported: false })) }
      let saves = 0, uploads = 0, confirms = 0, deletes = 0
      await page.addInitScript(() => {
        localStorage.setItem('auth_token', 'fixture')
        localStorage.setItem('auth_user', JSON.stringify({ id: 1, role: 'admin' }))
      })
      await page.route('**/*', async route => {
        const request = route.request(), url = new URL(request.url()), name = url.pathname
        assert.equal(url.hostname, '127.0.0.1', 'browser test must stay local')
        if (name.startsWith('/uploads/')) return route.fulfill({ contentType: 'image/svg+xml',
          body: '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="110"><path d="M10 90 L100 10 L190 90 Z" fill="#eef2ff" stroke="#4f46e5" stroke-width="4"/></svg>' })
        if (!name.startsWith('/api/')) return route.continue()
        if (name === '/api/questions/') return reply(route, { items: [], total: 0, page: 1, page_size: 20 })
        if (name === '/api/imports/smart-doc') { uploads++; return reply(route, { ...state, total_count: 2, review_available: true,
          warning: '识别结果请人工核验；有 1 张未归属题目的源图片，已单独展示，请核对资料配图及题目归属。' }) }
        if (name === `/api/imports/smart-doc/${sid}/draft`) {
          if (request.method() === 'PUT') {
            const body = request.postDataJSON(); assert.equal(body.version, state.version); saves++
            const q = state.questions[body.index - 1]
            Object.assign(q, body, { answer_status: 'pending', uncertain: true })
            const used = [...new Set(Array.from([q.content_full, ...q.options, q.explanation].join('\n').matchAll(/\{\{img:(\d+)\}\}/g), m => Number(m[1])))]
            q.image_urls = used.sort().map(i => urls[i]); state.version++
            state.unassigned_image_urls = used.includes(2) ? [] : [urls[2]]
          }
          return reply(route, state)
        }
        if (name.endsWith('/draft/review')) {
          assert.equal(request.postDataJSON().version, state.version)
          state.questions[0].answer_status = 'reviewed'; state.questions[0].uncertain = false
          state.version++; state.reviewed = 1; return reply(route, state)
        }
        if (name === '/api/imports/smart-doc/confirm') {
          const body = request.postDataJSON(); assert.deepEqual(body.selected_indices, [1]); assert.equal(body.review_version, state.version)
          assert.equal(state.questions[0].image_urls.length, 2); confirms++
          state.questions[0].imported = true; state.remaining = 1; state.reviewed = 0; state.version++
          return reply(route, { import_id: 1, filename: 'images.docx', format: 'docx', total: 1, success: 1, fail: 0 })
        }
        if (request.method() === 'DELETE') deletes++
        return reply(route, [])
      })
      try {
        await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`)
        await page.getByRole('button', { name: '导入', exact: true }).click()
        let dialog = page.getByRole('dialog', { name: '导入题目', exact: true })
        await dialog.getByRole('tab', { name: '文档导入', exact: true }).click()
        await dialog.getByRole('tabpanel', { name: '文档导入', exact: true }).locator('input[type=file]').setInputFiles({ name: 'images.docx', mimeType: 'application/octet-stream', buffer: Buffer.from('fixture') })
        await dialog.getByText('未归属题目的源图片（1 张）', { exact: true }).waitFor()
        await dialog.getByRole('button', { name: '查看完整题目', exact: true }).first().click()
        let detail = page.getByRole('dialog', { name: '完整题目与原图', exact: true })
        await detail.getByRole('button', { name: '编辑并审核', exact: true }).click()
        let editor = detail.locator('.document-review-editor')
        await editor.getByRole('combobox', { name: '图片加入位置', exact: true }).press('ArrowDown')
        await page.getByRole('option', { name: target, exact: true }).click()
        await page.getByRole('option', { name: target, exact: true }).waitFor({ state: 'hidden' })
        const pool = editor.getByRole('region', { name: '分配未归属源图片', exact: true })
        assert.equal(await pool.locator('img').count(), 1)
        if (process.env.IMAGE_ASSIGNMENT_ARTIFACTS) {
          mkdirSync(artifactRoot, { recursive: true })
          await pool.screenshot({ path: path.join(artifactRoot, `assignment-control-${['题干', '选项 B', '解析 / 来源核对'].indexOf(target)}.png`) })
        }
        await pool.getByRole('button', { name: '加入此题', exact: true }).click()
        assert.equal(await editor.getByRole('button', { name: '确认已人工核验', exact: true }).isDisabled(), true)
        await editor.getByRole('button', { name: '保存修改', exact: true }).click()
        await detail.locator('img[src^="blob:"]').nth(1).waitFor()
        assert.equal(await dialog.getByText('未归属题目的源图片（1 张）', { exact: true }).count(), 0)
        assert.equal(await dialog.getByText(/有 1 张未归属题目的源图片/).count(), 0)
        await dialog.getByText('识别结果请人工核验', { exact: true }).waitFor()
        const assigned = state.questions[0]
        assert.ok((target === '题干' ? assigned.content_full : target === '选项 B' ? assigned.options[1] : assigned.explanation).includes('{{img:2}}'))
        await detail.getByRole('button', { name: '关闭', exact: true }).click()
        await dialog.getByRole('button', { name: '保留草稿并关闭', exact: true }).click()
        await page.getByRole('button', { name: '导入', exact: true }).click()
        dialog = page.getByRole('dialog', { name: '导入题目', exact: true })
        await dialog.getByRole('button', { name: '查看完整题目', exact: true }).first().click()
        detail = page.getByRole('dialog', { name: '完整题目与原图', exact: true })
        await detail.locator('img[src^="blob:"]').nth(1).waitFor()
        await detail.getByRole('button', { name: '编辑并审核', exact: true }).click()
        editor = detail.locator('.document-review-editor')
        if (target === '解析 / 来源核对') {
          await editor.locator('textarea').nth(1).fill('')
          await editor.getByRole('button', { name: '保存修改', exact: true }).click()
          await dialog.getByText('未归属题目的源图片（1 张）', { exact: true }).waitFor()
          await editor.getByRole('region', { name: '分配未归属源图片', exact: true }).getByRole('button', { name: '加入此题', exact: true }).click()
          await editor.getByRole('button', { name: '保存修改', exact: true }).click()
          await detail.locator('img[src^="blob:"]').nth(1).waitFor()
        }
        if (process.env.IMAGE_ASSIGNMENT_ARTIFACTS) {
          mkdirSync(artifactRoot, { recursive: true })
          await detail.screenshot({ path: path.join(artifactRoot, `assigned-${['题干', '选项 B', '解析 / 来源核对'].indexOf(target)}.png`) })
        }
        await editor.getByRole('button', { name: '确认已人工核验', exact: true }).click()
        await detail.getByText('已人工确认', { exact: true }).waitFor()
        await detail.getByRole('button', { name: '关闭', exact: true }).click()
        await dialog.getByRole('button', { name: '选择已审核题目', exact: true }).click()
        await dialog.getByRole('button', { name: '确认导入（1 条）', exact: true }).click()
        await dialog.getByText('已导入', { exact: true }).waitFor()
        assert.equal(saves, target === '解析 / 来源核对' ? 3 : 1); assert.equal(uploads, 1); assert.equal(confirms, 1); assert.equal(deletes, 0)
        assert.deepEqual(errors, [])
      } finally { await context.close() }
    })
  } finally { await browser?.close(); await vite.close() }
})
