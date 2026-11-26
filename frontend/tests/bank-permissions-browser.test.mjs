import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { mkdirSync, realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { clickMoreAction, moreActionNames } from './headerActions.mjs'

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const evidence = process.env.BANK_PERMISSION_SCREENSHOTS
const question = { id: 1, content: '共享只读题目', type: 1, difficulty: 3, subject_id: 1,
  options: ['甲', '乙'], answer: 'A', explanation: '', images: [], tags: [{ id: 7, name: '已有标签' }],
  created_at: '', updated_at: '' }
const listing = { items: [question], total: 1, page: 1, page_size: 10 }
const reply = (route, data) => route.fulfill({ contentType: 'application/json',
  body: JSON.stringify({ code: 0, msg: 'ok', data }) })

test('shared question bank administrator policy', async t => {
  const vite = await createServer({ root: frontend, server: { host: '127.0.0.1', port: 0,
    fs: { allow: [frontend, realpathSync(path.join(frontend, 'node_modules'))] } } })
  await vite.listen()
  const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
  const browser = await chromium.launch({ headless: true })
  const scenario = async (name, user, run) => t.test(name, { skip: !!process.env.BANK_PERMISSION_CASE
    && !new RegExp(process.env.BANK_PERMISSION_CASE).test(name) }, async () => {
    const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } })
    const page = await context.newPage()
    const errors = []
    page.on('pageerror', error => { errors.push(String(error)); console.error('browser error:', error) })
    page.on('console', message => { if (message.type() === 'error') console.error('browser console:', message.text()) })
    page.setDefaultTimeout(5000)
    await page.addInitScript(value => {
      localStorage.setItem('auth_token', 'bank-permission-fixture')
      if (value !== null) localStorage.setItem('auth_user', value)
    }, user)
    const requests = []
    const tagItems = [{ id: 7, name: '已有标签' }]
    await page.route('**/api/**', async route => {
      const request = route.request()
      const url = new URL(request.url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      requests.push({ method: request.method(), path: url.pathname,
        body: request.postData() ? request.postDataJSON() : null })
      let data = []
      if (url.pathname === '/api/questions/') data = listing
      if (url.pathname === '/api/questions/1') data = question
      if (url.pathname === '/api/tags/') {
        if (request.method() === 'POST') tagItems.push({ id: 8, name: request.postDataJSON().name })
        data = request.method() === 'POST' ? tagItems.at(-1) : tagItems
      }
      if (url.pathname === '/api/tags/7' && request.method() === 'PUT') {
        tagItems[0].name = request.postDataJSON().name
        data = tagItems[0]
      }
      if (url.pathname === '/api/tags/8' && request.method() === 'DELETE') tagItems.pop()
      if (url.pathname.startsWith('/api/subjects/')) data = [{ id: 1, name: '共享科目', parent_id: null, sort: 0, children: [] }]
      if (url.pathname === '/api/analyze/batch') data = { results: [], applied_tags: 0, applied_subjects: 0 }
      if (url.pathname === '/api/analyze/1') data = { knowledge_points: ['只读知识点'], suggested_tags: [], suggested_subject: '' }
      if (url.pathname === '/api/solve/1') data = { solution: '只读解答' }
      if (url.pathname === '/api/papers/') data = { items: [], total: 0 }
      if (url.pathname === '/api/practice/stats') data = { total_sessions: 0, total_answers: 0, total_correct: 0, wrong_count: 0 }
      if (url.pathname === '/api/exports/preview-count') data = { count: 1 }
      if (url.pathname === '/api/exports/tasks') data = { items: [], total: 0 }
      await reply(route, data)
    })
    try {
      await page.goto(origin + '/questions')
      await page.locator('.question-table-wrap').getByText(question.content, { exact: true }).waitFor()
      await run(page, requests)
      assert.deepEqual(errors, [], 'browser should not have uncaught runtime errors')
      if (evidence) {
        mkdirSync(evidence, { recursive: true })
        await page.evaluate(async () => {
          const finite = document.getAnimations().filter(a => a.effect?.getTiming().iterations !== Infinity)
          await Promise.all(finite.map(a => a.finished.catch(() => {})))
        })
        await page.screenshot({ path: path.join(evidence, name + '.png') })
      }
    } finally { await context.close() }
  })
  const stored = role => JSON.stringify({ id: 1, username: role, role })
  try {
    await scenario('user_browses_without_question_write_controls', stored('user'), async (page, requests) => {
      for (const name of ['导入', '新建题目', '编辑', '删除']) {
        assert.equal(await page.getByRole('button', { name, exact: true }).count(), 0, name)
      }
      // 备份/记录/题库包已收进「更多」：普通账号在菜单里也必须看不到
      assert.deepEqual(await moreActionNames(page), ['标签', '设置'])
      assert.equal(await page.getByRole('button', { name: /批量删除/ }).count(), 0)
      await page.getByPlaceholder('搜索题目...').fill('只读')
      await page.getByPlaceholder('搜索题目...').press('Enter')
      await page.locator('.question-table-wrap').getByText(question.content, { exact: true }).click()
      const detail = page.getByRole('dialog', { name: '题目详情', exact: true })
      await detail.getByText('答案：', { exact: true }).waitFor()
      assert.equal(await detail.getByRole('button', { name: /编\s*辑/ }).count(), 0)
      assert.equal(await detail.getByRole('button', { name: /分享/ }).isVisible(), true)
      assert.equal(await detail.getByRole('button', { name: /AI 解答/ }).isVisible(), true)
      assert.deepEqual(requests.filter(r => ['POST', 'PUT', 'DELETE'].includes(r.method)), [])
    })
    await scenario('editor_lists_tags_and_filters_subjects_without_writes', stored('editor'), async (page, requests) => {
      await clickMoreAction(page, '标签')
      const tags = page.getByRole('dialog', { name: '标签管理', exact: true })
      await tags.getByText('已有标签', { exact: true }).waitFor()
      assert.equal(await tags.getByRole('button', { name: '添加', exact: true }).count(), 0)
      assert.equal(await tags.getByRole('button', { name: '编辑', exact: true }).count(), 0)
      assert.equal(await tags.getByRole('button', { name: '删除', exact: true }).count(), 0)
      await tags.locator('.el-dialog__headerbtn').click()
      await tags.waitFor({ state: 'hidden' })
      assert.equal(await page.locator('.subject-tree [draggable="true"]').count(), 0)
      await Promise.all([
        page.waitForResponse(r => r.url().includes('/api/questions/?') && r.url().includes('subject_id=1')),
        page.locator('.subject-tree').getByText('共享科目', { exact: true }).click(),
      ])
      assert.deepEqual(requests.filter(r => ['POST', 'PUT', 'DELETE'].includes(r.method)), [])
    })
    for (const [name, user] of [
      ['missing_identity', null], ['malformed_identity', '{broken'],
      ['null_identity', 'null'], ['array_identity', '[{"role":"admin"}]'],
      ['unknown_role', stored('owner')], ['missing_role', '{"id":1,"username":"无角色"}'],
    ]) {
      await scenario(name + '_fails_closed', user, async (page, requests) => {
        for (const label of ['导入', '新建题目', '编辑', '删除']) {
          assert.equal(await page.getByRole('button', { name: label, exact: true }).count(), 0, label)
        }
        assert.deepEqual(await moreActionNames(page), ['标签', '设置'])
        assert.equal(await page.getByRole('button', { name: /批量删除/ }).count(), 0)
        assert.equal(await page.locator('.subject-tree [draggable="true"]').count(), 0)
        await clickMoreAction(page, '标签')
        const dialog = page.getByRole('dialog', { name: '标签管理', exact: true })
        await dialog.getByText('已有标签', { exact: true }).waitFor()
        assert.equal(await dialog.getByRole('button', { name: '添加', exact: true }).count(), 0)
        assert.equal(await dialog.getByRole('button', { name: '编辑', exact: true }).count(), 0)
        assert.equal(await dialog.getByRole('button', { name: '删除', exact: true }).count(), 0)
        assert.deepEqual(requests.filter(r => ['POST', 'PUT', 'DELETE'].includes(r.method)), [])
      })
    }
    await scenario('admin_retains_shared_bank_controls_and_tag_writes', stored('admin'), async (page, requests) => {
      for (const label of ['导入', '新建题目', '编辑', '删除']) {
        assert.equal(await page.getByRole('button', { name: label, exact: true }).isVisible(), true, label)
      }
      // 管理员在「更多」里应看到全部四个低频动作
      assert.deepEqual(await moreActionNames(page), ['题库包', '标签', '公式体检', '备份', '记录', '设置'])
      assert.equal(await page.getByRole('button', { name: /批量删除/ }).isVisible(), true)
      assert.ok(await page.locator('.subject-tree [draggable="true"]').count() > 0)
      await clickMoreAction(page, '标签')
      const tags = page.getByRole('dialog', { name: '标签管理', exact: true })
      await tags.getByPlaceholder('输入新标签名，回车添加').fill('管理员标签')
      await tags.getByRole('button', { name: '添加', exact: true }).click()
      await tags.getByText('管理员标签', { exact: true }).waitFor()
      const original = tags.locator('.el-table__row').filter({ hasText: '已有标签' })
      await original.getByRole('button', { name: '编辑', exact: true }).click()
      await original.getByRole('textbox').fill('管理员更新标签')
      await original.getByRole('textbox').press('Enter')
      await tags.getByText('管理员更新标签', { exact: true }).waitFor()
      await tags.locator('.el-table__row').filter({ hasText: '管理员标签' }).getByRole('button', { name: '删除', exact: true }).click()
      await page.getByRole('button', { name: '确定', exact: true }).click()
      await tags.getByText('管理员标签', { exact: true }).waitFor({ state: 'hidden' })
      assert.deepEqual(requests.filter(r => r.method !== 'GET').map(r => [r.method, r.path]), [
        ['POST', '/api/tags/'], ['PUT', '/api/tags/7'], ['DELETE', '/api/tags/8'],
      ])
    })
    await scenario('user_retains_readonly_ai_export_practice_and_papers', stored('user'), async (page, requests) => {
      await page.locator('.question-table-wrap .el-table__body-wrapper .el-table__row .el-checkbox').first().click()
      await page.getByRole('button', { name: /AI 分析 \(1\)/ }).click()
      await page.getByText('AI 分析完成（仅查看，不修改题库）', { exact: true }).waitFor()
      assert.deepEqual(requests.find(r => r.path === '/api/analyze/batch').body, { question_ids: [1], apply: false })
      await page.locator('.question-table-wrap').getByText(question.content, { exact: true }).click()
      const detail = page.getByRole('dialog', { name: '题目详情', exact: true })
      await detail.getByRole('button', { name: /AI 解答/ }).click()
      await detail.getByText('只读解答', { exact: true }).waitFor()
      await detail.getByRole('button', { name: /AI 分析/ }).click()
      await detail.getByText(/只读知识点/).waitFor()
      await detail.getByRole('button', { name: /^关\s*闭$/ }).click()
      await detail.waitFor({ state: 'hidden' })
      await page.getByRole('button', { name: '导出', exact: true }).click()
      const exports = page.getByRole('dialog', { name: '导出题目', exact: true })
      await exports.getByRole('button', { name: '查询数量', exact: true }).click()
      await exports.getByText(/将导出.*1.*道题目/).waitFor()
      await exports.getByRole('button', { name: '关闭', exact: true }).click()
      await exports.waitFor({ state: 'hidden' })
      await page.getByRole('link', { name: '练习', exact: true }).click()
      await page.waitForURL('**/practice')
      await page.getByRole('button', { name: '开始练习', exact: true }).waitFor()
      await page.getByRole('link', { name: '试卷', exact: true }).click()
      await page.waitForURL('**/papers')
      await page.getByRole('button', { name: '新建试卷', exact: true }).waitFor()
      assert.equal(await page.getByRole('button', { name: '新建试卷', exact: true }).isVisible(), true)
      assert.equal(requests.filter(r => ['POST', 'PUT', 'DELETE'].includes(r.method)
        && /^\/api\/(questions|tags|subjects|import)/.test(r.path)).length, 0)
    })
    await scenario('stale_admin_controls_do_not_write_after_role_change', stored('admin'), async (page, requests) => {
      await clickMoreAction(page, '标签')
      const tags = page.getByRole('dialog', { name: '标签管理', exact: true })
      await tags.getByPlaceholder('输入新标签名，回车添加').fill('不应添加')
      await page.evaluate(() => localStorage.setItem('auth_user', JSON.stringify({ id: 1, role: 'user' })))
      await tags.getByRole('button', { name: '添加', exact: true }).click()
      await tags.locator('.el-dialog__headerbtn').click()
      await tags.waitFor({ state: 'hidden' })
      for (const label of ['导入', '新建题目', '备份', '记录']) {
        const button = page.getByRole('button', { name: label, exact: true })
        if (await button.count()) await button.click()
      }
      assert.equal(await page.getByRole('dialog').count(), 0)
      assert.deepEqual(requests.filter(r => ['POST', 'PUT', 'DELETE'].includes(r.method)), [])
    })
    await scenario('stale_admin_layout_and_row_controls_recheck_role', stored('admin'), async (page, requests) => {
      // 顶栏动作分两层：导入/新建题目是按钮，题库包/备份/记录在「更多」菜单里
      for (const name of ['导入', '新建题目', '编辑', '删除']) {
        assert.equal(await page.getByRole('button', { name, exact: true }).isVisible(), true, name)
      }
      assert.deepEqual(await moreActionNames(page), ['题库包', '标签', '公式体检', '备份', '记录', '设置'])
      await page.evaluate(() => localStorage.setItem('auth_user', JSON.stringify({ id: 1, role: 'user' })))
      // 降级后顶栏按钮消失；「更多」里可能还是降级前渲染的那一份（v-if 只在渲染时求值），
      // 所以真正的保证在执行处：逐个点残留项，必须既不弹窗也不发写请求。
      for (const name of ['导入', '新建题目', '编辑', '删除']) {
        const button = page.getByRole('button', { name, exact: true })
        if (await button.count()) await button.click()
      }
      for (const name of ['题库包', '备份', '记录']) {
        const trigger = page.getByTestId('more-actions')
        await trigger.click()
        const menu = page.locator('.el-dropdown-menu').last()
        await menu.waitFor({ state: 'visible' })
        const item = menu.locator('.el-dropdown-menu__item')
          .filter({ hasText: new RegExp('^' + name + '$') })
        if (await item.count()) await item.first().click()
        else await trigger.click()
      }
      assert.equal(await page.getByRole('dialog').count(), 0)
      assert.deepEqual(requests.filter(r => ['POST', 'PUT', 'DELETE'].includes(r.method)), [])
    })
    await scenario('stale_admin_detail_edit_rechecks_role', stored('admin'), async (page, requests) => {
      await page.locator('.question-table-wrap').getByText(question.content, { exact: true }).click()
      const detail = page.getByRole('dialog', { name: '题目详情', exact: true })
      await detail.getByText('答案：', { exact: true }).waitFor()
      const edit = detail.getByRole('button', { name: /编\s*辑/ })
      assert.equal(await edit.isVisible(), true)
      await page.evaluate(() => localStorage.setItem('auth_user', JSON.stringify({ id: 1, role: 'editor' })))
      await edit.click()
      assert.equal(await detail.isVisible(), true)
      assert.equal(await page.getByRole('dialog', { name: '编辑题目', exact: true }).count(), 0)
      assert.deepEqual(requests.filter(r => ['POST', 'PUT', 'DELETE'].includes(r.method)), [])
    })
    await scenario('question_delete_confirmation_rechecks_role_before_write', stored('admin'), async (page, requests) => {
      await page.locator('.question-table-wrap .el-table__row').getByRole('button', { name: '删除', exact: true }).click()
      await page.getByRole('button', { name: '确定', exact: true }).waitFor()
      await page.evaluate(() => localStorage.setItem('auth_user', JSON.stringify({ id: 1, role: 'editor' })))
      await page.getByRole('button', { name: '确定', exact: true }).click()
      await page.locator('.el-message-box').waitFor({ state: 'hidden' })
      assert.deepEqual(requests.filter(r => ['POST', 'PUT', 'DELETE'].includes(r.method)), [])
    })
  } finally { await browser.close(); await vite.close() }
})