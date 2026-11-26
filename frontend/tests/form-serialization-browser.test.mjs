import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { mkdirSync, realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { clickMoreAction, moreActionNames } from './headerActions.mjs'

const frontend = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const screenshots = process.env.UI02_SCREENSHOTS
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

test('form serialization preserves user intent', async t => {
  const vite = await createServer({ root: frontend, server: { host: '127.0.0.1', port: 0,
    fs: { allow: [frontend, realpathSync(path.join(frontend, 'node_modules'))] } } })
  await vite.listen()
  const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
  const browser = await chromium.launch({ headless: true })
  const scenario = (name, run, options = {}) => t.test(name, { skip: Boolean(process.env.UI02_CASE)
    && !new RegExp(process.env.UI02_CASE).test(name) }, async () => {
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
      if (/\/questions\/\d+$/.test(url.pathname)) data = options.question || question(Number(url.pathname.split('/').at(-1)), '默认题干')
      if (url.pathname === '/api/tags/') data = options.tags || []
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
    await scenario('clearing_all_tags_sends_an_explicit_empty_list', async ({ page, intercept }) => {
      let payload
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') payload = route.request().postDataJSON()
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.locator('.el-select').nth(1).locator('.el-tag__close').click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      assert.deepEqual(payload.tag_ids, [])
    }, { question: { ...question(1, '默认题干'), tags: [{ id: 7, name: '原有标签' }] }, tags: [{ id: 7, name: '原有标签' }] })
    await scenario('typed_tag_text_cannot_become_a_fake_tag_id', async ({ page }) => {
      const dialog = await edit(page, '第一题')
      const tags = dialog.locator('.el-select').nth(1)
      await tags.getByRole('combobox').fill('尚未创建的标签')
      await settle(page)
      assert.equal(await page.getByRole('option', { name: '尚未创建的标签', exact: true }).count(), 0)
    })
    await scenario('deleting_an_earlier_option_keeps_the_selected_option_meaning', async ({ page, intercept }) => {
      let payload
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') payload = route.request().postDataJSON()
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByRole('button', { name: '删除', exact: true }).first().click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      assert.deepEqual(payload.options, ['乙', '丙'])
      assert.equal(payload.answer, 'B')
    }, { question: { ...question(1, '默认题干'), options: ['甲', '乙', '丙'], answer: 'C' } })
    await scenario('deleting_the_correct_option_requires_a_new_answer', async ({ page, intercept }) => {
      let writes = 0
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') writes++
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByRole('button', { name: '删除', exact: true }).first().click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await until(async () => writes > 0 || await dialog.getByText('请选择有效的答案', { exact: true }).count() > 0)
      assert.equal(writes, 0)
      assert.equal(await dialog.isVisible(), true)
      await dialog.getByText('A. 乙', { exact: true }).click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      assert.equal(writes, 1)
    }, { question: { ...question(1, '默认题干'), options: ['甲', '乙', '丙'], answer: 'A' } })
    await scenario('empty_option_is_rejected_instead_of_removed_from_payload', async ({ page, intercept }) => {
      let writes = 0
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') writes++
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByPlaceholder('选项内容（图片用 {{img:N}} 引用）').nth(1).fill('   ')
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await until(async () => writes > 0 || await dialog.getByText('选择题需要2至8个非空选项', { exact: true }).count() > 0)
      assert.equal(writes, 0)
      assert.equal(await dialog.isVisible(), true)
      await dialog.getByPlaceholder('选项内容（图片用 {{img:N}} 引用）').nth(1).fill('补全的乙')
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      assert.equal(writes, 1)
    }, { question: { ...question(1, '默认题干'), options: ['甲', '乙', '丙'], answer: 'C' } })
    await scenario('changing_question_type_requires_reentering_the_answer', async ({ page, intercept }) => {
      let writes = 0
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') writes++
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByText('简答', { exact: true }).click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await until(async () => writes > 0 || await dialog.getByText('请选择有效的答案', { exact: true }).count() > 0)
      assert.equal(writes, 0)
      assert.equal(await dialog.isVisible(), true)
      assert.equal(await dialog.getByPlaceholder('输入答案').inputValue(), '')
      await dialog.getByPlaceholder('输入答案').fill('重新填写的简答答案')
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      assert.equal(writes, 1)
    })
    await scenario('deleting_one_correct_multi_option_requires_answer_review', async ({ page, intercept }) => {
      let writes = 0
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') writes++
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByRole('button', { name: '删除', exact: true }).first().click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await until(async () => writes > 0 || await dialog.getByText('请选择有效的答案', { exact: true }).count() > 0)
      assert.equal(writes, 0)
      assert.equal(await dialog.isVisible(), true)
      await dialog.getByText('B. 丙', { exact: true }).click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      assert.equal(writes, 1)
    }, { question: { ...question(1, '默认题干'), type: 2, options: ['甲', '乙', '丙'], answer: ['A', 'C'] } })
    await scenario('partly_unmappable_legacy_answer_is_not_silently_truncated', async ({ page, intercept }) => {
      let writes = 0
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') writes++
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await until(async () => writes > 0 || await dialog.getByText('请选择有效的答案', { exact: true }).count() > 0)
      assert.equal(writes, 0)
      assert.equal(await dialog.isVisible(), true)
      await dialog.getByText('B. 乙', { exact: true }).click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      assert.equal(writes, 1)
    }, { question: { ...question(1, '默认题干'), type: 2, answer: ['A', '历史全文答案'] } })

    await scenario('existing_tags_remain_numeric_and_tag_manager_creation_can_be_selected', async ({ page, intercept }) => {
      let payload, created = false
      const existing = [{ id: 7, name: '原有标签' }]
      intercept(async (route, url) => {
        if (url.pathname === '/api/tags/') {
          if (route.request().method() === 'POST') {
            assert.equal(route.request().postDataJSON().name, '管理中创建的新标签')
            created = true; await reply(route, { id: 8, name: '管理中创建的新标签' }); return true
          }
          await reply(route, created ? [...existing, { id: 8, name: '管理中创建的新标签' }] : existing); return true
        }
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') payload = route.request().postDataJSON()
        return false
      })
      await clickMoreAction(page, '标签')
      const manager = page.getByRole('dialog', { name: '标签管理', exact: true })
      await manager.getByPlaceholder('输入新标签名，回车添加').fill('管理中创建的新标签')
      await manager.getByRole('button', { name: '添加', exact: true }).click()
      await manager.getByText('管理中创建的新标签', { exact: true }).waitFor()
      await manager.locator('button.el-dialog__headerbtn').click()
      await manager.waitFor({ state: 'hidden' })
      const dialog = await edit(page, '第一题')
      await dialog.locator('.el-select').nth(1).click()
      await page.getByRole('option', { name: '管理中创建的新标签', exact: true }).click()
      await dialog.getByText('题目内容', { exact: true }).click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      assert.deepEqual(payload.tag_ids, [7, 8])
    }, { question: { ...question(1, '默认题干'), tags: [{ id: 7, name: '原有标签' }] }, tags: [{ id: 7, name: '原有标签' }] })
    await scenario('deleting_middle_unselected_option_remaps_all_multi_answers', async ({ page, intercept }) => {
      let payload
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') payload = route.request().postDataJSON()
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByRole('button', { name: '删除', exact: true }).nth(1).click()
      assert.equal(await dialog.getByRole('checkbox', { name: 'A. 甲', exact: true }).isChecked(), true)
      assert.equal(await dialog.getByRole('checkbox', { name: 'B. 丙', exact: true }).isChecked(), true)
      await capture(page, 'multi-answer-after-delete')
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      assert.deepEqual(payload.options, ['甲', '丙'])
      assert.deepEqual(payload.answer, ['A', 'B'])
    }, { question: { ...question(1, '默认题干'), type: 2, options: ['甲', '乙', '丙'], answer: ['A', 'C'] } })
    await scenario('blank_option_and_missing_answer_keep_new_question_unsaved', async ({ page, intercept }) => {
      let writes = 0
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/' && route.request().method() === 'POST') writes++
        return false
      })
      await page.getByRole('button', { name: '新建题目', exact: true }).click()
      const dialog = page.getByRole('dialog', { name: '新建题目', exact: true })
      await until(async () => await dialog.getByRole('button', { name: '创建', exact: true }).isEnabled())
      await dialog.locator('.el-select').first().click()
      await page.getByRole('option', { name: '测试科目', exact: true }).click()
      await contentOf(dialog).fill('新的选择题')
      await dialog.getByPlaceholder('选项内容（图片用 {{img:N}} 引用）').first().fill('甲')
      await dialog.getByText('A. 甲', { exact: true }).click()
      await dialog.getByRole('button', { name: '创建', exact: true }).click()
      await dialog.getByText('选择题需要2至8个非空选项', { exact: true }).waitFor()
      assert.equal(writes, 0)
      await capture(page, 'blank-option-save-blocked')
      await dialog.getByPlaceholder('选项内容（图片用 {{img:N}} 引用）').nth(1).fill('乙')
      await dialog.getByRole('button', { name: '创建', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      assert.equal(writes, 1)
    })
    await scenario('switching_to_judgment_requires_explicit_false_and_preserves_it', async ({ page, intercept }) => {
      let payload
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') payload = route.request().postDataJSON()
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByText('判断', { exact: true }).click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.getByText('请选择有效的答案', { exact: true }).waitFor()
      assert.equal(payload, undefined)
      assert.equal(await dialog.getByRole('radio', { name: '错', exact: true }).isChecked(), false)
      await dialog.getByText('错', { exact: true }).click()
      await capture(page, 'explicit-judgment-answer')
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      assert.equal(payload.type, 3)
      assert.equal(payload.answer, '错')
      assert.equal(payload.options, undefined)
    })
    await scenario('canonical_false_judgment_is_loaded_without_becoming_empty', async ({ page, intercept }) => {
      let payload
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') payload = route.request().postDataJSON()
        return false
      })
      const dialog = await edit(page, '第一题')
      assert.equal(await dialog.getByRole('radio', { name: '错', exact: true }).isChecked(), true)
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      assert.equal(payload.answer, 'false')
    }, { question: { ...question(1, '默认题干'), type: 3, answer: false, options: null } })
    await scenario('switching_between_choice_types_never_reuses_old_selection', async ({ page, intercept }) => {
      let payload
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') payload = route.request().postDataJSON()
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByText('多选', { exact: true }).click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.getByText('请选择有效的答案', { exact: true }).waitFor()
      assert.equal(payload, undefined)
      await dialog.getByText('B. 乙', { exact: true }).click()
      await dialog.getByText('单选', { exact: true }).click()
      assert.equal(await dialog.getByRole('radio', { name: 'B. 乙', exact: true }).isChecked(), false)
      await dialog.getByText('A. 甲', { exact: true }).click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      assert.equal(payload.answer, 'A')
    })
    await scenario('switching_to_fill_blank_keeps_literal_text_and_no_options', async ({ page, intercept }) => {
      let payload
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') payload = route.request().postDataJSON()
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByText('填空', { exact: true }).click()
      assert.equal(await dialog.getByPlaceholder('输入答案').inputValue(), '')
      await dialog.getByPlaceholder('输入答案').fill('答案一|答案二；C')
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      assert.equal(payload.type, 4)
      assert.equal(payload.answer, '答案一|答案二；C')
      assert.equal(payload.options, undefined)
    })
    await scenario('add_delete_then_add_does_not_reuse_a_deleted_answer_identity', async ({ page, intercept }) => {
      let payload
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') payload = route.request().postDataJSON()
        return false
      })
      const dialog = await edit(page, '第一题')
      await dialog.getByRole('button', { name: '+ 添加选项', exact: true }).click()
      await dialog.getByPlaceholder('选项内容（图片用 {{img:N}} 引用）').nth(2).fill('丙')
      await dialog.getByText('C. 丙', { exact: true }).click()
      await dialog.getByRole('button', { name: '删除', exact: true }).nth(2).click()
      await dialog.getByRole('button', { name: '+ 添加选项', exact: true }).click()
      await dialog.getByPlaceholder('选项内容（图片用 {{img:N}} 引用）').nth(2).fill('丁')
      assert.equal(await dialog.getByRole('radio', { name: 'C. 丁', exact: true }).isChecked(), false)
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.getByText('请选择有效的答案', { exact: true }).waitFor()
      assert.equal(payload, undefined)
      await dialog.getByText('C. 丁', { exact: true }).click()
      await dialog.getByRole('button', { name: '保存', exact: true }).click(); await dialog.waitFor({ state: 'hidden' })
      assert.deepEqual(payload.options, ['甲', '乙', '丁'])
      assert.equal(payload.answer, 'C')
    })
    await scenario('changing_type_clears_the_old_legacy_answer_warning', async ({ page, intercept }) => {
      let payload
      intercept(async (route, url) => {
        if (url.pathname === '/api/questions/1' && route.request().method() === 'PUT') payload = route.request().postDataJSON()
        return false
      })
      const dialog = await edit(page, '第一题')
      const warning = dialog.getByText('原答案无法完整对应当前选项，请核对后重新选择', { exact: true })
      await warning.waitFor()
      await dialog.getByText('简答', { exact: true }).click()
      assert.equal(await warning.count(), 0)
      await dialog.getByPlaceholder('输入答案').fill('新题型的新答案')
      await dialog.getByRole('button', { name: '保存', exact: true }).click()
      await dialog.waitFor({ state: 'hidden' })
      assert.equal(payload.answer, '新题型的新答案')
    }, { question: { ...question(1, '默认题干'), type: 2, answer: ['A', '历史全文答案'] } })
  } finally { await browser.close(); await vite.close() }
})
