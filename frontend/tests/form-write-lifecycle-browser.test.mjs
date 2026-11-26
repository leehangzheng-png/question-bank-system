import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { mkdirSync, realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const screenshots = process.env.FORM_UI_SCREENSHOTS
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

test('form writes belong to their originating dialog', async t => {
  const vite = await createServer({ root: frontend, server: { host: '127.0.0.1', port: 0,
    fs: { allow: [frontend, realpathSync(path.join(frontend, 'node_modules'))] } } })
  await vite.listen()
  const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
  const browser = await chromium.launch({ headless: true })
  const scenario = (name, run, options = {}) => t.test(name, { skip: Boolean(process.env.FORM_UI_CASE)
    && !new RegExp(process.env.FORM_UI_CASE).test(name) }, async () => {
    const context = await browser.newContext({ viewport: { width: 1440, height: 960 } })
    const page = await context.newPage()
    page.setDefaultTimeout(5000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'owned-read-order-fixture')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: '读取顺序测试', role: 'admin' }))
    })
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
      if (url.pathname === '/api/questions/') data = listing([question(1, '第一题'), question(2, '第二题')])
      if (/\/questions\/\d+$/.test(url.pathname)) data = question(Number(url.pathname.split('/').at(-1)), '默认题干')
      if (url.pathname === '/api/subjects/') data = options.subjects || [{ id: 1, name: '测试科目', parent_id: null, sort: 0 }]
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
      await run({ page, search, hold, initialTags: () => initialTags, intercept: fn => { intercept = fn } })
    } finally {
      for (const response of held) await response.release()
      await context.close()
    }
  })

  const contentOf = dialog => dialog.getByPlaceholder('输入题目内容。图片用 {{img:0}}、{{img:1}} 引用')
  const edit = async (page, label) => {
    await page.locator('.el-table__row').filter({ hasText: label }).getByRole('button', { name: '编辑', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: '编辑题目', exact: true })
    await until(async () => await dialog.getByRole('button', { name: '保存', exact: true }).isEnabled())
    return dialog
  }
  try {
    await scenario('old_save_success_refreshes_list_without_closing_reopened_form', async ({ page, hold, intercept }) => {
      let old, updates = [], listReads = 0
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/' && route.request().method() === 'GET') listReads++
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') {
          updates.push(route.request().postDataJSON())
          old = hold(route, question(1, '第一题已保存')); return true
        }
        return false
      })
      const dialog = await edit(page, '第一题')
      await contentOf(dialog).fill('第一题修改')
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      // Wait for ready fields rather than the save button: the old implementation leaks saving.
      await page.locator('.el-table__row').filter({ hasText: '第二题' }).getByRole('button', { name: '编辑', exact: true }).click()
      await until(async () => await contentOf(dialog).inputValue() === '默认题干')
      await contentOf(dialog).fill('第二题未保存草稿')
      await old.release(); await settle(page)
      assert.equal(await dialog.isVisible(), true)
      assert.equal(await contentOf(dialog).inputValue(), '第二题未保存草稿')
      assert.equal(updates.length, 1)
      assert.equal(updates[0].content, '第一题修改')
      await until(() => listReads > 0)
      await capture(page, 'reopened-form-after-old-save')
    })

    await scenario('old_subject_creation_cannot_change_reopened_form', async ({ page, hold, intercept }) => {
      let old
      intercept(async (route, url) => {
        if (url.pathname !== '/api/subjects/' || route.request().method() !== 'POST') return false
        assert.deepEqual(route.request().postDataJSON(), { name: '旧窗口新科目' })
        old = hold(route, { id: 2, name: '旧窗口新科目', parent_id: null, sort: 0 }); return true
      })
      const dialog = await edit(page, '第一题')
      const name = dialog.getByPlaceholder('输入新科目名，回车创建')
      await name.fill('旧窗口新科目'); await name.press('Enter'); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      await edit(page, '第二题')
      await name.fill('新窗口待创建科目')
      await old.release(); await settle(page)
      assert.equal(await name.inputValue(), '新窗口待创建科目')
      assert.equal(await dialog.locator('.el-select').first().innerText(), '测试科目')
      assert.equal(await dialog.getByText('旧窗口新科目', { exact: true }).count(), 0)
      await capture(page, 'new-form-after-old-subject')
    })

    await scenario('subject_creation_keeps_later_manual_selection_even_when_changed_back', async ({ page, hold, intercept }) => {
      let pending, saved
      intercept(async (route, url) => {
        if (url.pathname === '/api/subjects/' && route.request().method() === 'POST') { pending = hold(route, { id: 3, name: '新建候选科目', parent_id: null, sort: 0 }); return true }
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') { saved = route.request().postDataJSON(); await reply(route, question(1, '默认题干')); return true }
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByPlaceholder('输入新科目名，回车创建').fill('新建候选科目')
      await dialog.getByRole('button', { name: '新建', exact: true }).click(); await until(() => pending)
      assert.equal(await dialog.getByRole('button', { name: '保存', exact: true }).isDisabled(), true)
      await dialog.locator('.el-select').first().click()
      await page.getByRole('option', { name: '另一个科目', exact: true }).click()
      await dialog.locator('.el-select').first().click()
      await page.getByRole('option', { name: '测试科目', exact: true }).click()
      await pending.release(); await settle(page)
      assert.equal(await dialog.locator('.el-select').first().innerText(), '测试科目')
      await dialog.locator('.el-select').first().click()
      await page.getByRole('option', { name: '新建候选科目', exact: true }).waitFor()
      await dialog.locator('.el-select').first().click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await until(() => saved)
      assert.equal(saved.subject_id, 1)
    }, { subjects: [{ id: 1, name: '测试科目', parent_id: null, sort: 0 }, { id: 2, name: '另一个科目', parent_id: null, sort: 0 }] })

    await scenario('two_immediate_save_clicks_submit_one_validated_snapshot', async ({ page, hold, intercept }) => {
      const writes = []
      const held = []
      intercept(async (route, url) => {
        if (url.pathname !== '/api/questions/1' || route.request().method() !== 'PUT') return false
        writes.push(route.request().postDataJSON()); held.push(hold(route, question(1, '已验证的快照'))); return true
      })
      const dialog = await edit(page, '第一题')
      await contentOf(dialog).fill('已验证的快照')
      const save = dialog.getByRole('button', { name: '保存', exact: true })
      // Two actual DOM clicks in one turn reproduce the validation gap before loading renders.
      await save.evaluate(button => { button.click(); button.click() })
      await until(() => writes.length > 0); await settle(page)
      assert.equal(writes.length, 1)
      assert.equal(writes[0].content, '已验证的快照')
      assert.equal(writes[0].subject_id, 1)
      assert.equal(await contentOf(dialog).isDisabled(), true)
      await capture(page, 'saving-form-locked')
      await held[0].release()
      await dialog.waitFor({ state: 'hidden' })
    })

    await scenario('late_save_failure_does_not_report_an_error_on_new_form', async ({ page, hold, intercept }) => {
      let old
      intercept(async (route, url) => {
        if (url.pathname !== '/api/questions/1' || route.request().method() !== 'PUT') return false
        old = hold(route, null, 500); return true
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      await edit(page, '第二题')
      await contentOf(dialog).fill('失败后仍保留新草稿')
      await old.release(); await settle(page)
      assert.equal(await page.locator('.el-message--error:visible').count(), 0)
      assert.equal(await contentOf(dialog).inputValue(), '失败后仍保留新草稿')
      assert.equal(await dialog.getByRole('button', { name: '保存', exact: true }).isEnabled(), true)
    })

    await scenario('old_save_cannot_unlock_new_pending_save_and_current_save_closes_normally', async ({ page, hold, intercept }) => {
      let old, latest
      const writes = []
      intercept(async (route, url) => {
        if (!/^\/api\/questions\/\d+$/.test(url.pathname) || route.request().method() !== 'PUT') return false
        writes.push({ id: Number(url.pathname.split('/').at(-1)), ...route.request().postDataJSON() })
        if (writes.length === 1) old = hold(route, question(1, '第一题保存成功'))
        else latest = hold(route, question(2, '第二题保存成功'))
        return true
      })
      const dialog = await edit(page, '第一题')
      await contentOf(dialog).fill('第一题最终内容')
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      await edit(page, '第二题')
      await contentOf(dialog).fill('第二题最终内容')
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await until(() => latest)
      await old.release(); await settle(page)
      assert.equal(await dialog.getByRole('button', { name: '保存', exact: true }).isDisabled(), true)
      assert.equal(await contentOf(dialog).isDisabled(), true)
      assert.equal(await contentOf(dialog).inputValue(), '第二题最终内容')
      assert.deepEqual(writes.map(({ id, content }) => ({ id, content })), [{ id: 1, content: '第一题最终内容' }, { id: 2, content: '第二题最终内容' }])
      await latest.release(); await dialog.waitFor({ state: 'hidden' })
      await page.getByText('题目已更新', { exact: true }).waitFor()
    })
    await scenario('old_question_creation_does_not_close_a_new_create_draft', async ({ page, hold, intercept }) => {
      let old, created
      intercept(async (route, url) => {
        if (url.pathname !== '/api/questions/' || route.request().method() !== 'POST') return false
        created = route.request().postDataJSON(); old = hold(route, question(3, '已创建题目')); return true
      })
      await page.getByRole('button', { name: '新建题目', exact: true }).click()
      const dialog = page.getByRole('dialog', { name: '新建题目', exact: true })
      await until(async () => await dialog.getByRole('button', { name: '创建', exact: true }).isEnabled())
      await dialog.locator('.el-select').first().click(); await page.getByRole('option', { name: '测试科目', exact: true }).click()
      await contentOf(dialog).fill('旧窗口创建内容')
      await dialog.getByPlaceholder('选项内容（图片用 {{img:N}} 引用）').nth(0).fill('甲')
      await dialog.getByPlaceholder('选项内容（图片用 {{img:N}} 引用）').nth(1).fill('乙')
      await dialog.getByText('A. 甲', { exact: true }).click()
      await dialog.getByRole('button', { name: '创建', exact: true }).click(); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      await page.getByRole('button', { name: '新建题目', exact: true }).click()
      await until(async () => await dialog.getByRole('button', { name: '创建', exact: true }).isEnabled())
      await contentOf(dialog).fill('新窗口独立草稿')
      await old.release(); await settle(page)
      assert.equal(await contentOf(dialog).inputValue(), '新窗口独立草稿')
      assert.equal(await dialog.isVisible(), true)
      assert.equal(created.content, '旧窗口创建内容')
      assert.equal(created.subject_id, 1)
      await capture(page, 'create-draft-after-old-create')
    })
    await scenario('current_save_failure_keeps_values_and_allows_retry', async ({ page, intercept }) => {
      let writes = 0
      intercept(async (route, url) => {
        if (url.pathname !== '/api/questions/1' || route.request().method() !== 'PUT') return false
        writes++
        await reply(route, writes === 1 ? null : question(1, '保留的修订'), writes === 1 ? 500 : 200); return true
      })
      const dialog = await edit(page, '第一题')
      await contentOf(dialog).fill('保留的修订')
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await page.getByText('测试读取失败', { exact: true }).waitFor()
      await until(async () => await dialog.getByRole('button', { name: '保存', exact: true }).isEnabled())
      assert.equal(await contentOf(dialog).inputValue(), '保留的修订')
      assert.equal(await contentOf(dialog).isEnabled(), true)
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      assert.equal(writes, 2)
    })
    await scenario('invalid_form_does_not_write_or_keep_submit_locked', async ({ page, intercept }) => {
      let writes = 0
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') writes++
        return false
      })
      const dialog = await edit(page, '第一题')
      await contentOf(dialog).fill('')
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.getByText('请输入题目内容', { exact: true }).waitFor()
      assert.equal(writes, 0)
      await until(async () => await dialog.getByRole('button', { name: '保存', exact: true }).isEnabled())
      await contentOf(dialog).fill('重新补全题干')
      assert.equal(await contentOf(dialog).isEnabled(), true)
    })
    await scenario('old_subject_completion_keeps_new_subject_operation_locked', async ({ page, hold, intercept }) => {
      let old, latest
      const names = []
      intercept(async (route, url) => {
        if (url.pathname !== '/api/subjects/' || route.request().method() !== 'POST') return false
        const { name } = route.request().postDataJSON(); names.push(name)
        if (names.length === 1) old = hold(route, { id: 2, name, parent_id: null, sort: 0 })
        else latest = hold(route, { id: 3, name, parent_id: null, sort: 0 })
        return true
      })
      const dialog = await edit(page, '第一题')
      const name = dialog.getByPlaceholder('输入新科目名，回车创建')
      await name.fill('第一窗口新科目')
      await dialog.getByRole('button', { name: '新建', exact: true }).evaluate(button => { button.click(); button.click() }); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      await edit(page, '第二题')
      assert.equal(await name.inputValue(), '')
      await name.fill('第二窗口新科目')
      await dialog.getByRole('button', { name: '新建', exact: true }).click(); await until(() => latest)
      await old.release(); await settle(page)
      assert.equal(await name.inputValue(), '第二窗口新科目')
      assert.equal(await name.isDisabled(), true)
      assert.equal(await dialog.getByRole('button', { name: '保存', exact: true }).isDisabled(), true)
      assert.deepEqual(names, ['第一窗口新科目', '第二窗口新科目'])
      await latest.release(); await settle(page)
      assert.equal(await name.inputValue(), '')
      assert.equal(await dialog.locator('.el-select').first().innerText(), '第二窗口新科目')
      assert.equal(await dialog.getByRole('button', { name: '保存', exact: true }).isEnabled(), true)
      await capture(page, 'current-subject-selected')
    })
    await scenario('late_subject_failure_does_not_change_new_form_or_show_error', async ({ page, hold, intercept }) => {
      let old
      intercept(async (route, url) => {
        if (url.pathname !== '/api/subjects/' || route.request().method() !== 'POST') return false
        old = hold(route, null, 500); return true
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByPlaceholder('输入新科目名，回车创建').fill('旧失败科目')
      await dialog.getByRole('button', { name: '新建', exact: true }).click(); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      await edit(page, '第二题')
      await contentOf(dialog).fill('新的修订')
      await old.release(); await settle(page)
      assert.equal(await page.locator('.el-message--error:visible').count(), 0)
      assert.equal(await contentOf(dialog).inputValue(), '新的修订')
      assert.equal(await dialog.getByRole('button', { name: '保存', exact: true }).isEnabled(), true)
    })
    await scenario('late_save_401_still_clears_authentication', async ({ page, hold, intercept }) => {
      let old
      intercept(async (route, url) => {
        if (url.pathname !== '/api/questions/1' || route.request().method() !== 'PUT') return false
        old = hold(route, null, 401); return true
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await until(() => old)
      await dialog.getByRole('button', { name: '取消', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      await edit(page, '第二题')
      await old.release()
      await until(async () => await page.evaluate(() => localStorage.getItem('auth_token')) === null)
      assert.equal(await page.evaluate(() => localStorage.getItem('auth_user')), null)
      await page.getByText('测试读取失败', { exact: true }).waitFor()
    })

    await scenario('saving_locks_option_removal_after_payload_capture', async ({ page, hold, intercept }) => {
      let pending, payload
      intercept(async (route, url) => {
        if (url.pathname !== '/api/questions/1' || route.request().method() !== 'PUT') return false
        payload = route.request().postDataJSON(); pending = hold(route, question(1, '已保存')); return true
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByRole('button', { name: '+ 添加选项', exact: true }).click()
      const options = dialog.getByPlaceholder('选项内容（图片用 {{img:N}} 引用）')
      await options.nth(2).fill('丙')
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await until(() => pending)
      const remove = dialog.locator('button.el-button--danger').first()
      assert.equal(await remove.isDisabled(), true)
      assert.equal(await options.count(), 3)
      assert.deepEqual(payload.options, ['甲', '乙', '丙'])
      await capture(page, 'save-options-locked')
      await pending.release(); await dialog.waitFor({ state: 'hidden' })
    })
    await scenario('loading_edit_disables_new_subject_controls', async ({ page, hold, intercept }) => {
      let pending
      intercept(async (route, url) => {
        if (url.pathname !== '/api/questions/1' || route.request().method() !== 'GET') return false
        pending = hold(route, question(1, '默认题干')); return true
      })
      await page.locator('.el-table__row').filter({ hasText: '第一题' }).getByRole('button', { name: '编辑', exact: true }).click()
      const dialog = page.getByRole('dialog', { name: '编辑题目', exact: true })
      await until(() => pending)
      assert.equal(await dialog.getByPlaceholder('输入新科目名，回车创建').isDisabled(), true)
      assert.equal(await dialog.getByRole('button', { name: '新建', exact: true }).isDisabled(), true)
      await pending.release()
      await until(async () => await dialog.getByRole('button', { name: '保存', exact: true }).isEnabled())
      assert.equal(await dialog.getByPlaceholder('输入新科目名，回车创建').isEnabled(), true)
      assert.equal(await dialog.getByRole('button', { name: '新建', exact: true }).isEnabled(), true)
    })
  } finally { await browser.close(); await vite.close() }
})
