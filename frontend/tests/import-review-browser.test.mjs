import assert from 'node:assert/strict'
import { mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import { test } from 'node:test'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const question = { token: 'row_2', row: 2, index: 1, type: 1, type_name: '单选题',
  difficulty: 3, content: '完整题干', content_full: '完整题干', options: ['原选项一', '原选项二'],
  answer: 'A', explanation: '原解析', uncertain: false, image_count: 0, image_urls: [], is_duplicate: false }

for (const scenario of ['file', 'file-array', 'quick-warning', 'quick-heuristic', 'quick-mixed', 'quick-clean', 'smart-edit', 'doc-context']) test(`UI03 ${scenario}`, async () => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  let browser
  try {
    browser = await chromium.launch({ headless: true })
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
    page.setDefaultTimeout(5000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'isolated-ui-test')
      localStorage.setItem('auth_user', JSON.stringify({ username: 'tester', role: 'admin' }))
    })
    let confirmed = null
    const docConfirmations = []
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      let data = []
      if (url.pathname.endsWith('/questions/')) data = { items: [], total: 0, page: 1, page_size: 10 }
      if (url.pathname.endsWith('/subjects/')) data = [{ id: 7, name: '复核科目' }, { id: 8, name: '另一个科目' }]
      if (url.pathname.endsWith('/tags/')) data = [{ id: 9, name: '复核标签' }]
      if (url.pathname.endsWith('/imports/preview')) data = { filename: 'review.csv', format: 'csv',
        source_fingerprint: 'b'.repeat(64), total_count: 1, duplicate_count: 0,
        parse_error_count: 0, parse_errors: [], items: [scenario === 'file-array'
          ? { ...question, type: 2, options: ['甲,乙', '甲', '乙', '丙'], answer: ['甲,乙', '丙'] } : question] }
      if (url.pathname.endsWith('/imports/smart-parse')) data = { draft_id: 'c'.repeat(32), version: 1,
        mode: scenario === 'quick-heuristic' ? 'heuristic' : scenario === 'quick-mixed' ? 'mixed' : 'ai',
        warning: scenario === 'quick-warning' ? '正文校验失败，请人工复核' : undefined,
        total_count: 1, questions: [question] }
      if (url.pathname.endsWith('/imports/smart-doc')) data = { session_id: 'd'.repeat(12), total_count: 1, questions: [question] }
      if (url.pathname.endsWith('/imports/smart-doc/' + 'd'.repeat(12))) data = { session_id: 'd'.repeat(12), status: 'ready', result: null, confirmation: null }
      if (url.pathname.endsWith('/confirm')) {
        confirmed = route.request().postData()
        if (url.pathname.endsWith('/imports/smart-doc/confirm')) {
          docConfirmations.push(JSON.parse(confirmed))
          if (docConfirmations.length === 1) return route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ code: 500, msg: '隔离测试模拟确认断线' }) })
        }
        data = { import_id: 1, filename: 'review.csv', format: 'csv', total: 1, success: 1, fail: 0 }
      }
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ code: 0, msg: 'ok', data }) })
    })
    await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`)
    await page.getByRole('button', { name: '导入', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '导入题目', exact: true })
    if (scenario === 'doc-context') {
      await dialog.getByText('文档导入', { exact: true }).click()
      await dialog.locator('label').filter({ hasText: '导入科目' }).locator('.el-select').click()
      await page.getByText('复核科目', { exact: true }).last().click()
      await dialog.locator('label').filter({ hasText: '导入标签' }).locator('.el-select').click()
      await page.getByText('复核标签', { exact: true }).last().click()
      await page.keyboard.press('Escape')
      await dialog.locator('input[type="file"][accept=".doc,.docx,.pdf"]').setInputFiles({ name: 'review.docx', mimeType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', buffer: Buffer.from('isolated mock') })
      await dialog.locator('.el-table__header-wrapper .el-checkbox').click()
      await dialog.getByRole('button', { name: /确认导入/ }).click()
      await page.getByText('隔离测试模拟确认断线', { exact: true }).first().waitFor()
      await dialog.getByRole('button', { name: '查询上次导入状态', exact: true }).click()
      await dialog.getByRole('button', { name: '重试上次确认', exact: true }).waitFor()
      await dialog.locator('label').filter({ hasText: '导入科目' }).locator('.el-select').click()
      await page.getByText('另一个科目', { exact: true }).last().click()
      await dialog.getByRole('button', { name: '重试上次确认', exact: true }).click()
      await dialog.getByText('成功 1 条，包含图片', { exact: true }).waitFor()
      assert.equal(docConfirmations.length, 2)
      assert.deepEqual(docConfirmations[1], docConfirmations[0], '重试必须使用第一次确认时的科目、标签')
      assert.equal(docConfirmations[1].subject_id, 7)
      assert.deepEqual(docConfirmations[1].tag_ids, [9])
    } else if (scenario.startsWith('quick-') || scenario === 'smart-edit') {
      await dialog.locator('textarea').fill('1. 完整题干 A.原选项一 B.原选项二 答案：A')
      if (scenario !== 'smart-edit') await dialog.getByText(/快速录入/).click()
      await dialog.getByRole('button', { name: /AI 智能解析/ }).click()
      if (scenario === 'quick-clean') {
        await dialog.getByText('成功 1 条', { exact: false }).waitFor()
        assert.equal(JSON.parse(confirmed).draft_id, 'c'.repeat(32))
        return
      }
      if (scenario === 'quick-warning') await dialog.getByText('正文校验失败，请人工复核', { exact: true }).waitFor()
      await dialog.getByText('识别到 1 道题目', { exact: true }).waitFor()
      assert.equal(confirmed, null, '有警告或降级的解析结果不得自动入库')
      await dialog.getByRole('button', { name: '完整复核', exact: true }).waitFor()
      if (scenario === 'smart-edit') {
        await dialog.getByRole('button', { name: '完整复核', exact: true }).click()
        const editor = page.getByRole('dialog', { name: '完整复核题目', exact: true })
        await editor.getByLabel('选项 2', { exact: true }).fill('文本修正选项')
        await editor.getByLabel('答案', { exact: true }).fill('B')
        await editor.getByLabel('解析', { exact: true }).fill('文本修正解析')
        await editor.getByRole('button', { name: '完成复核', exact: true }).click()
        await editor.waitFor({ state: 'hidden' })
        await dialog.locator('.el-table__header-wrapper .el-checkbox').click()
        await dialog.getByRole('button', { name: /确认导入/ }).click()
        await dialog.getByText('成功 1 条', { exact: false }).waitFor()
        const payload = JSON.parse(confirmed)
        assert.deepEqual(payload.questions[0].options, ['原选项一', '文本修正选项'])
        assert.equal(payload.questions[0].answer, 'B')
        assert.equal(payload.questions[0].explanation, '文本修正解析')
      }
    } else {
      await dialog.getByText('文件导入', { exact: true }).click()
      await dialog.locator('input[type="file"][accept=".xlsx,.csv,.json,.docx"]').setInputFiles({
        name: 'review.csv', mimeType: 'text/csv', buffer: Buffer.from('content,answer\nQ,A\n') })
      if (scenario === 'file-array') {
        await dialog.getByRole('button', { name: /确认导入/ }).click()
        await dialog.getByText('成功 1 条，失败 0 条', { exact: false }).waitFor()
        const json = confirmed.match(/name="edited_questions"\r\n\r\n([^\r]*)/)[1]
        assert.deepEqual(JSON.parse(json)[0].answer, ['甲,乙', '丙'], '原数组答案不得因逗号显示转换而改变含义')
        return
      }
      await dialog.getByRole('button', { name: '完整复核', exact: true }).click()
      const editor = page.getByRole('dialog', { name: '完整复核题目', exact: true })
      await editor.getByLabel('题干', { exact: true }).fill('编辑后的完整正文与尾部')
      await editor.getByLabel('选项 1', { exact: true }).fill('修正选项一')
      await editor.getByLabel('答案', { exact: true }).fill('B')
      await editor.getByLabel('解析', { exact: true }).fill('修正解析末尾')
      const screenshots = process.env.IMPORT_REVIEW_SCREENSHOTS
      if (screenshots) {
        mkdirSync(screenshots, { recursive: true })
        await page.evaluate(async () => { await Promise.all(document.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity).map(a => a.finished.catch(() => {}))) })
        await page.screenshot({ path: path.join(screenshots, 'file-review.png') })
        await editor.locator('.el-dialog__body').evaluate(el => { el.scrollTop = 0 })
        await page.screenshot({ path: path.join(screenshots, 'file-review-source.png') })
      }
      await editor.getByRole('button', { name: '完成复核', exact: true }).click()
      await editor.waitFor({ state: 'hidden' })
      await dialog.locator('label').filter({ hasText: '导入科目' }).locator('.el-select').click()
      await page.getByText('复核科目', { exact: true }).last().click()
      await dialog.locator('label').filter({ hasText: '导入标签' }).locator('.el-select').click()
      await page.getByText('复核标签', { exact: true }).last().click()
      await page.keyboard.press('Escape')
      await dialog.getByRole('button', { name: /确认导入/ }).click()
      await dialog.getByText('成功 1 条，失败 0 条', { exact: false }).waitFor()
      assert.match(confirmed, /name="edited_questions"/)
      for (const value of ['编辑后的完整正文与尾部', '修正选项一', '修正解析末尾']) assert.ok(confirmed.includes(value))
      assert.match(confirmed, /name="subject_id"\r\n\r\n7/)
      assert.match(confirmed, /name="tag_ids"\r\n\r\n\[9\]/)
    }
  } finally { await browser?.close(); await vite.close() }
})
