import assert from 'node:assert/strict'
import { openMoreFilters } from './headerActions.mjs'
import { test } from 'node:test'
import { mkdirSync, mkdtempSync, realpathSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const screenshots = process.env.ANALYSIS_SCREENSHOTS
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

test('AI03 immutable application/retry and metadata refresh', async t => {
  const temp = mkdtempSync(path.join(os.tmpdir(), 'ai03-browser-'))
  const vite = await createServer({ root, cacheDir: path.join(temp, 'vite-cache'),
    server: { host: '127.0.0.1', port: 0, fs: { allow: [root, realpathSync(path.join(root, 'node_modules'))] } } })
  let browser
  try {
    await vite.listen()
    const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
    browser = await chromium.launch({ headless: true })
    const modes = ['success', 'lost-response-selection', 'reload-retry', 'version-conflict',
      'in-flight', 'http-uuid', 'tag-race', 'two-tabs', 'viewer']
    for (const [index, mode] of modes.entries()) await t.test(mode, async () => {
      const context = await browser.newContext({ viewport: { width: 1500, height: 1000 } })
      const page = await context.newPage()
      // 首个用例要等 Vite 依赖优化触发的整页 reload：这是工具链冷启动开销，
      // 不是产品行为，CI 上 4s 会在首屏渲染前就超时。
      page.setDefaultTimeout(index === 0 ? 20000 : 4000)
      page.setDefaultNavigationTimeout(15000)
      await page.addInitScript(role => {
        if (!localStorage.getItem('auth_token')) {
          localStorage.setItem('auth_token', 'isolated-ai03-browser')
          localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'fixture', role }))
        }
      }, mode === 'viewer' ? 'user' : 'admin')
      if (mode === 'http-uuid') await page.addInitScript(() => { Object.defineProperty(crypto, 'randomUUID', { value: undefined }) })
      const errors = [], requests = []
      page.on('pageerror', error => errors.push(error.message))
      let tagsChanged = false, tagReads = 0, release
      const gate = new Promise(resolve => { release = resolve })
      const questions = [1, 2].map(id => ({ id, type: 3, content: `分析原题 ${id}`, difficulty: 3, answer: false,
        answer_status: 'confirmed', subject_id: 1, subject_name: '原科目', tag_names: [] }))
      await context.route('**/api/**', async route => {
        const url = new URL(route.request().url())
        if (!url.pathname.startsWith('/api/')) return route.continue()
        let data = []
        if (url.pathname === '/api/questions/') data = { items: questions, total: 2, page: 1, page_size: 10 }
        if (url.pathname === '/api/subjects/') data = [{ id: 1, name: '原科目', parent_id: null, sort: 0 }]
        if (url.pathname === '/api/tags/') {
          tagReads++
          const old = tagReads === 1
          if (mode === 'tag-race' && old) await gate
          data = tagsChanged && !old ? [{ id: 8, name: '已应用标签' }] : []
        }
        if (url.pathname === '/api/analyze/batch') {
          const body = route.request().postDataJSON()
          requests.push(body)
          if (mode === 'two-tabs' && body.question_ids[0] === 1) await gate
          if (mode === 'two-tabs' && body.question_ids[0] === 2 && requests.length === 2) return route.abort('failed')
          if (requests.length === 1 && ['lost-response-selection', 'reload-retry'].includes(mode)) {
            tagsChanged = true
            return route.abort('failed')
          }
          if (mode === 'in-flight' && requests.length === 1) await gate
          if (mode === 'version-conflict' && requests.length === 1) return route.fulfill({ status: 409,
            contentType: 'application/json', body: JSON.stringify({ code: 409, msg: '分析期间题目已修改，本批建议未应用',
              data: { error_code: 'analysis_stale', retryable: false } }) })
          tagsChanged = true
          data = { results: body.question_ids.map(id => ({ question_id: id, knowledge_points: ['知识点'], suggested_tags: ['已应用标签'],
            suggested_subject: '建议科目', difficulty_assessment: 3 })), applied_tags: body.apply ? 1 : 0, applied_subjects: 0,
            request_id: body.request_id ?? null }
        }
        return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ code: 0, msg: 'ok', data }) })
      })
      const select = index => page.locator('.question-table-wrap .el-table__body-wrapper .el-table__row .el-checkbox').nth(index).click()
      try {
        await page.goto(origin + '/questions')
        await page.getByText('分析原题 1', { exact: true }).waitFor()
        let other
        if (mode === 'two-tabs') {
          other = await context.newPage()
          other.setDefaultTimeout(4000)
          other.setDefaultNavigationTimeout(15000)
          await other.goto(origin + '/questions')
          await other.getByText('分析原题 2', { exact: true }).waitFor()
        }
        await select(0)
        await page.getByRole('button', { name: /AI 分析 \(1\)/ }).click()
        if (mode === 'two-tabs') {
          await other.locator('.question-table-wrap .el-table__body-wrapper .el-table__row .el-checkbox').nth(1).click()
          await other.getByRole('button', { name: /AI 分析 \(1\)/ }).click()
          await other.getByRole('button', { name: '重试原批分析', exact: true }).waitFor()
          release()
          await page.getByText('AI 分析完成：新增 1 个标签关联，科目建议仅供参考', { exact: true }).waitFor()
          await other.reload()
          await other.getByRole('button', { name: '重试原批分析', exact: true }).click()
          await other.getByText('AI 分析完成：新增 1 个标签关联，科目建议仅供参考', { exact: true }).waitFor()
          assert.deepEqual(requests[2], requests[1], 'another tab must not erase this tab’s uncertain application')
          assert.notEqual(requests[1].request_id, requests[0].request_id)
          await other.close()
        } else if (['lost-response-selection', 'reload-retry'].includes(mode)) {
          const retry = page.getByRole('button', { name: '重试原批分析', exact: true })
          await retry.waitFor()
          if (screenshots) {
            mkdirSync(screenshots, { recursive: true })
            await page.screenshot({ path: path.join(screenshots, `${mode}-pending.png`), fullPage: true })
          }
          if (mode === 'reload-retry') {
            await page.reload()
            await page.getByText('分析原题 1', { exact: true }).waitFor()
            await retry.waitFor()
          } else { await select(0); await select(1) }
          await retry.click()
          await retry.waitFor({ state: 'hidden' })
          // 按钮隐藏只说明进入了"分析中"，请求可能还在下一个微任务里；等它真的发出来再比。
          const deadline = Date.now() + 5000
          while (requests.length < 2 && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 25))
          assert.deepEqual(requests[1], requests[0], 'retry must retain IDs, mode and UUID despite selection/reload')
        } else if (mode === 'in-flight') {
          await page.waitForFunction(() => document.querySelector('.el-button.is-loading'))
          await select(1)
          assert.equal(await page.getByRole('button', { name: /AI 分析 \(2\)/ }).isDisabled(), true)
          release()
        } else if (mode === 'version-conflict') {
          await page.getByText('分析期间题目已修改，本批建议未应用', { exact: true }).first().waitFor()
          await page.getByRole('button', { name: /AI 分析 \(1\)/ }).click()
          await page.getByText('AI 分析完成：新增 1 个标签关联，科目建议仅供参考', { exact: true }).waitFor()
          assert.notEqual(requests[1].request_id, requests[0].request_id)
        }
        if (mode === 'viewer') {
          await page.getByText('AI 分析完成（仅查看，不修改题库）', { exact: true }).waitFor()
          assert.deepEqual(requests[0], { question_ids: [1], apply: false })
        } else {
          await page.getByText('AI 分析完成：新增 1 个标签关联，科目建议仅供参考', { exact: true }).waitFor()
          assert.match(requests[0].request_id || '', uuid)
          assert.deepEqual(requests[0].question_ids, [1])
          assert.ok(tagReads >= 2, 'tag filters must reload after committed application')
          if (mode === 'tag-race') {
            release()
            await page.waitForTimeout(150)
            await openMoreFilters(page)
            await page.locator('.filter-bar .el-select').last().click()
            await page.getByRole('option', { name: '已应用标签', exact: true }).waitFor()
          }
          assert.equal(await page.getByRole('button', { name: '重试原批分析', exact: true }).count(), 0)
        }
        assert.deepEqual(errors, [])
        if (screenshots) {
          mkdirSync(screenshots, { recursive: true })
          await page.screenshot({ path: path.join(screenshots, `${mode}.png`), fullPage: true })
        }
      } finally { release(); await context.close() }
    })
  } finally { await browser?.close(); await vite.close(); rmSync(temp, { recursive: true, force: true }) }
})