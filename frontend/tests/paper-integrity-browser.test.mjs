import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const basePaper = {id: 1, title: '原试卷', description: '原说明', version: 4,
  question_count: 1, total_score: 5, time_limit_minutes: 60,
  created_at: '2026-01-01', updated_at: '2026-01-01',
  questions: [{qid: 1, id: 1, score: 5, content: '原题目', type: 3}]}

test('BIZ03 paper editor transaction journeys', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
  // 文件内第一次导航要等 Vite 现编译 /papers 的模块链，CI 上会超过用例自己的
  // 3500ms 默认导航超时（CI 日志：page.goto: Timeout 3500ms exceeded）。
  // 先热身一次，把编译成本挡在断言之外；热身失败不影响后面的用例。
  const warm = await browser.newContext()
  try {
    await (await warm.newPage()).goto(origin + '/papers', {waitUntil: 'load', timeout: 60000})
  } catch { /* 只为触发模块编译 */ } finally { await warm.close() }
  const scenario = async (name, config, run) => t.test(name, async () => {
    const context = await browser.newContext({viewport: {width: 1500, height: 1000}})
    const page = await context.newPage()
    page.setDefaultTimeout(3500)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'isolated-paper-test')
      localStorage.setItem('auth_user', JSON.stringify({id: 1, username: 'tester', role: 'admin'}))
    })
    const writes = [], errors = [], requests = []
    let reads = 0, releaseSave, releaseDetail
    const heldSave = new Promise(resolve => { releaseSave = resolve })
    const heldDetail = new Promise(resolve => { releaseDetail = resolve })
    page.on('pageerror', e => errors.push(e.message))
    const reply = (route, data, status = 200, msg = 'ok') => route.fulfill({status,
      contentType: 'application/json', body: JSON.stringify({code: status === 200 ? 0 : status, msg, data})})
    await page.route('**/api/**', async route => {
      const request = route.request(), url = new URL(request.url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      requests.push(`${request.method()} ${url.pathname}`)
      // 预览渲染是只读请求，不属于"写事务"，也不能混进 writes 断言里
      if (url.pathname === '/api/papers/preview-pages') {
        return reply(route, {page_count: 0, width: 0, height: 0, pages: []})
      }
      if (url.pathname === '/api/papers/' && request.method() === 'GET') {
        return reply(route, {items: config.delayDetail ? [basePaper, {...basePaper, id: 2, title: '第二份试卷', version: 9}] : [basePaper], total: config.delayDetail ? 2 : 1, page: 1, page_size: 20})
      }
      if (url.pathname === '/api/papers/1' && request.method() === 'GET') {
        reads++
        if (config.loadError) return reply(route, null, 503, '试卷暂不可用')
        if (config.delayDetail) await heldDetail
        return reply(route, reads > 1 ? {...basePaper, title: '远端新试卷', version: 5} : basePaper)
      }
      if (url.pathname === '/api/papers/2' && request.method() === 'GET') {
        return reply(route, {...basePaper, id: 2, title: '第二份试卷', version: 9})
      }
      if (url.pathname.startsWith('/api/papers/') && request.method() !== 'GET') {
        writes.push({method: request.method(), path: url.pathname, body: request.postDataJSON(), version: url.searchParams.get('version')})
        if (config.holdSave) await heldSave
        if (config.conflict) return reply(route, null, 409, '试卷已被修改，请重新加载后再保存')
        return reply(route, {...basePaper, version: 5, ...writes.at(-1).body})
      }
      if (url.pathname === '/api/questions/') return reply(route,
        {items: [], total: 0, page: 1, page_size: 50})
      return reply(route, [])
    })
    const enter = async () => {
      await page.goto(origin + '/papers')
      await page.getByRole('button', {name: '编辑', exact: true}).click()
      if (!config.loadError) {
        await page.getByPlaceholder('试卷标题').filter({visible: true}).waitFor()
        // 组卷改版：题目结构与「移除」在右栏「结构」页签里
        await page.getByTestId('tab-struct').click()
        await page.locator('.rail .item').first().waitFor()
      }
    }
    const capture = async label => {
      if (!process.env.PAPER_SCREENSHOTS) return
      mkdirSync(process.env.PAPER_SCREENSHOTS, {recursive: true})
      await page.screenshot({path: path.join(process.env.PAPER_SCREENSHOTS, `${label}.png`)})
    }
    try { await run({page, enter, writes, releaseSave, releaseDetail, capture}); assert.deepEqual(errors, []) }
    catch (error) { console.log({requests, errors, text: (await page.locator('body').innerText()).slice(0, 1200)}); throw error }
    finally { releaseSave(); releaseDetail(); await context.close() }
  })
  try {
    await scenario('editing saves metadata and scores in one versioned PUT', {}, async ({page, enter, writes}) => {
      await enter()
      await page.waitForFunction(() => document.querySelector('input[placeholder="试卷标题"]')?.value === '原试卷')
      await page.getByPlaceholder('试卷标题').fill('完整保存')
      await page.getByRole('button', {name: '保存修改', exact: true}).click()
      await page.getByText('已更新', {exact: true}).waitFor()
      assert.deepEqual(writes, [{method: 'PUT', path: '/api/papers/1', version: null,
        body: {title: '完整保存', description: '原说明', time_limit_minutes: 60,
          question_ids_order: [{qid: 1, score: 5}], version: 4}}])
    })
    await scenario('one PUT clears questions and nullable fields atomically', {}, async ({page, enter, writes, capture}) => {
      await enter()
      await page.getByPlaceholder('试卷标题').fill('空试卷')
      await page.getByPlaceholder('试卷描述（可选）').fill('')
      await page.getByRole('button', {name: '移除', exact: true}).click()
      await page.getByRole('button', {name: '不限时', exact: true}).click()
      await capture('empty-unlimited')
      await page.getByRole('button', {name: '保存修改', exact: true}).click()
      await page.getByText('已更新', {exact: true}).waitFor()
      assert.deepEqual(writes, [{method: 'PUT', path: '/api/papers/1', version: null,
        body: {title: '空试卷', description: null, time_limit_minutes: null, question_ids_order: [], version: 4}}])
    })
    await scenario('409 retains local edits and reload requires confirmation', {conflict: true}, async ({page, enter, writes, capture}) => {
      await enter()
      await page.getByPlaceholder('试卷标题').fill('本地改动')
      await page.getByRole('button', {name: '保存修改', exact: true}).click()
      await page.getByRole('button', {name: '重新加载试卷', exact: true}).waitFor()
      assert.equal(await page.getByPlaceholder('试卷标题').inputValue(), '本地改动')
      await capture('version-conflict')
      await page.getByRole('button', {name: '重新加载试卷', exact: true}).click()
      await page.getByRole('button', {name: '取消', exact: true}).last().click()
      assert.equal(await page.getByPlaceholder('试卷标题').inputValue(), '本地改动')
      assert.equal(writes.length, 1)
      await page.getByRole('button', {name: '重新加载试卷', exact: true}).click()
      await page.getByRole('button', {name: '重新加载', exact: true}).click()
      await page.waitForFunction(() => document.querySelector('input[placeholder="试卷标题"]')?.value === '远端新试卷')
    })
    await scenario('failed detail load never permits saving an empty replacement', {loadError: true}, async ({page, enter, writes}) => {
      await enter()
      await page.getByRole('button', {name: '重新加载试卷', exact: true}).waitFor()
      assert.equal(await page.getByRole('button', {name: '保存修改', exact: true}).isDisabled(), true)
      assert.equal(writes.length, 0)
    })
    await scenario('repeated save click sends only one request', {holdSave: true}, async ({page, enter, writes, releaseSave}) => {
      await enter()
      const button = page.getByRole('button', {name: '保存修改', exact: true})
      await button.dblclick()
      await page.waitForFunction(() => document.querySelector('.el-button.is-loading'))
      // 按钮进入 loading 是同步的，请求还在微任务里；等它真正发出再数请求条数。
      const deadline = Date.now() + 5000
      while (!writes.length && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 25))
      assert.equal(writes.length, 1)
      assert.equal(await page.getByPlaceholder('试卷标题').isDisabled(), true)
      assert.equal(await page.getByRole('button', {name: '移除', exact: true}).isDisabled(), true)
      releaseSave()
      await page.getByText('已更新', {exact: true}).waitFor()
    })
    await scenario('delete sends the displayed revision', {}, async ({page, writes}) => {
      await page.goto(origin + '/papers')
      await page.getByRole('button', {name: '删除', exact: true}).click()
      await page.getByRole('button', {name: '确定', exact: true}).click()
      await page.getByText('已删除', {exact: true}).waitFor()
      assert.equal(writes[0].version, '4')
    })
    await scenario('late detail from closed editor cannot overwrite another paper', {delayDetail: true}, async ({page, writes, releaseDetail}) => {
      await page.goto(origin + '/papers')
      await page.getByRole('button', {name: '编辑', exact: true}).first().click()
      await page.getByRole('button', {name: '取消', exact: true}).click()
      await page.getByRole('button', {name: '编辑', exact: true}).last().click()
      await page.waitForFunction(() => document.querySelector('input[placeholder="试卷标题"]')?.value === '第二份试卷')
      const oldReply = page.waitForResponse(response => new URL(response.url()).pathname === '/api/papers/1')
      releaseDetail()
      await oldReply
      // A DOM read alone can precede axios applying the late reply. Let the next frame settle it.
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
      assert.equal(await page.getByPlaceholder('试卷标题').inputValue(), '第二份试卷')
      await page.getByRole('button', {name: '保存修改', exact: true}).click()
      await page.getByText('已更新', {exact: true}).waitFor()
      assert.equal(writes.length, 1)
      assert.equal(writes[0].path, '/api/papers/2')
      assert.equal(writes[0].body.version, 9)
    })
  } finally { await browser.close(); await vite.close() }
})