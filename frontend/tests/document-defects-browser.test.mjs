// 审核页必须把 P2 的行级缺陷（defects / blocked_indices）显示出来并挡住勾选。
// 判据只在后端 preview_defects 一处：这里给的数据就是产品会给的形状，前端只负责翻译与拦选择。
import assert from 'node:assert/strict'
import path from 'node:path'
import { mkdirSync, realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const sid = '7'.repeat(32)
const imageUrl = `/uploads/smart_doc/${sid}/img_0.png`

function draftState() {
  return {
    session_id: sid, version: 3, status: 'ready', expires_at: '2026-11-11T12:00:00Z',
    image_urls: [imageUrl], image_count: 1, unassigned_image_urls: [],
    remaining: 1, reviewed: 1, blocked_indices: [2], batches: {},
    questions: [
      { index: 1, type: 1, type_name: '单选题', difficulty: 3, content: '第1题',
        content_full: '第1题 {{img:0}}', options: ['A. 甲', 'B. 乙', 'C. 丙'], answer: 'A',
        explanation: '', uncertain: false, defects: [], answer_status: 'reviewed',
        imported: false, import_blocked: false, image_urls: [imageUrl], token: '' },
      { index: 2, type: 1, type_name: '单选题', difficulty: 3, content: '第2题',
        content_full: '第2题 {{img:0}}', options: ['A. 甲', 'B. 乙', ''], answer: 'B',
        explanation: '', uncertain: false, defects: ['choice_options_missing'],
        answer_status: 'pending', imported: false, import_blocked: true, image_urls: [imageUrl], token: '' },
    ],
  }
}

test('DOC01 defective rows are named, tagged and unselectable', async () => {
  const vite = await createServer({ root, server: { host: '127.0.0.1', port: 0,
    fs: { allow: [root, realpathSync(path.join(root, 'node_modules'))] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  const confirms = []
  try {
    const page = await browser.newPage({ viewport: { width: 1500, height: 1100 } })
    page.setDefaultTimeout(9000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'fixture')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, role: 'admin', username: 'review' }))
    })
    await page.route('**/uploads/**', r => r.fulfill({ contentType: 'image/png',
      body: Buffer.from('89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000a49444154789c6300010000050001' +
        '0d0a2db40000000049454e44ae426082', 'hex') }))
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      const name = url.pathname
      // 只拦真 API：Vite 的 /src/api/*.ts 模块请求也含 /api/，误拦会让页面白屏
      if (!name.startsWith('/api/')) return route.continue()
      const send = (data) => route.fulfill({ contentType: 'application/json',
        body: JSON.stringify({ code: 0, msg: 'ok', data }) })
      if (name === '/api/subjects/tree' || name === '/api/tags/') return send([])
      if (name === '/api/subjects/') return send([{ id: 1, name: '初中数学' }])
      if (name === '/api/questions/') return send({ items: [], total: 0, page: 1, page_size: 20 })
      if (name === '/api/imports/smart-doc') {
        const state = draftState()
        return send({ ...state, total_count: 2, review_available: true,
          questions: state.questions, blocked_indices: [2], session_id: sid })
      }
      if (name === `/api/imports/smart-doc/${sid}/draft`) return send(draftState())
      if (name === '/api/imports/smart-doc/confirm') {
        confirms.push(route.request().postDataJSON())
        return send({ import_id: 9, filename: 'fixture.docx', format: 'docx',
          total: 1, success: 1, fail: 0 })
      }
      return send([])
    })

    await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`)
    await page.getByRole('button', { name: '导入', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '导入题目', exact: true })
    await dialog.getByRole('tab', { name: '文档导入', exact: true }).click()
    await dialog.getByRole('tabpanel', { name: '文档导入', exact: true })
      .locator('input[type=file]').setInputFiles({ name: 'fixture.docx',
        mimeType: 'application/octet-stream', buffer: Buffer.from('fixture') })

    // 1) 汇总行点名题号
    const summary = dialog.locator('.defect-summary')
    await summary.first().waitFor()
    assert.match(await summary.innerText(), /被门禁挡下 1 题（题号 2）/)

    // 2) 逐行「门禁」列：第 2 题挂出缺陷标签
    const rows = dialog.locator('.el-table__body-wrapper tbody tr')
    await rows.first().waitFor()
    assert.equal(await rows.count(), 2)
    assert.match(await rows.nth(1).innerText(), /缺选项/)
    assert.ok(!(await rows.nth(0).innerText()).includes('缺选项'))
    // tooltip 里是完整人话，不是裸缺陷码
    await rows.nth(1).getByText('缺选项').hover()
    await page.locator('.el-tooltip__popper, .el-popper').filter({ hasText: '缺少完整选项' })
      .first().waitFor()

    // 3) 缺陷行不可勾选，正常行可勾选
    assert.ok(await rows.nth(1).locator('.el-checkbox').first().evaluate(
      el => el.classList.contains('is-disabled')), '被门禁挡下的行必须不可勾选')
    assert.ok(!(await rows.nth(0).locator('.el-checkbox').first().evaluate(
      el => el.classList.contains('is-disabled'))))

    // 4) 「选择已审核题目」不得把缺陷行一起带走；确认只提交可入库行
    await dialog.getByRole('button', { name: '选择已审核题目', exact: true }).click()
    assert.equal(await dialog.locator('.el-table__body-wrapper tbody tr').nth(1)
      .locator('.el-checkbox.is-checked').count(), 0, '缺陷行不得被批量选择勾中')
    // 按钮文案自带条数：这里必须只统计到 1 条（缺陷行没被批量选择带走）
    const confirmButton = dialog.getByRole('button', { name: /确认导入（1 条）/ })
    await confirmButton.waitFor()
    assert.ok(await confirmButton.isEnabled(), '有 1 条可入库时确认按钮必须可用')
    const confirmResponse = page.waitForResponse(r => r.url().endsWith('/api/imports/smart-doc/confirm'))
    await confirmButton.click()
    await confirmResponse
    assert.equal(confirms.length, 1, JSON.stringify(confirms))
    assert.deepEqual(confirms[0].selected_indices, [1])

    const shots = process.env.DOC_DEFECT_SHOTS
    if (shots) {
      mkdirSync(shots, { recursive: true })
      await page.screenshot({ path: path.join(shots, 'document-defects.png'), fullPage: true })
    }
  } finally {
    await browser.close()
    await vite.close()
  }
})
