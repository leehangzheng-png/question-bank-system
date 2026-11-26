import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'

/**
 * 收藏夹：星标加入收藏、收藏夹页展示/备注/取消收藏。
 * 列表行里的星标点击不能触发行点击（否则会顺手打开详情）。
 */
const folder = { id: 1, name: '易错题', note: '期末复习', sort: 0, items_count: 1,
  created_at: '2026-11-14T10:00:00', updated_at: '2026-11-14T10:00:00' }
const item = { id: 11, folder_id: 1, question_id: 947, note: '粗心错', sort: 1,
  created_at: '2026-11-14T10:00:00', type: 4, content: '收藏的题干 $x^2$', options: null,
  images: null, difficulty: 3, answer_status: 'confirmed', subject_name: '数学' }
const item2 = { ...item, id: 12, question_id: 3843, content: '第二道收藏题', sort: 2, note: null }

test('favorites: star toggles membership and the folder page manages items', async t => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port

  const scenario = async (name, run) => t.test(name, async () => {
    const context = await browser.newContext({ viewport: { width: 1500, height: 950 } })
    const page = await context.newPage()
    page.setDefaultTimeout(6000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'favorites-test')
      localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'admin', role: 'admin' }))
    })
    const calls = []
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    const reply = (route, data) => route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ code: 0, msg: 'ok', data }) })
    const memberships = new Set()
    let itemExists = true
    let order = [item, item2]
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      const method = route.request().method()
      calls.push(method + ' ' + url.pathname)
      if (url.pathname === '/api/subjects/tree') return reply(route, [])
      if (url.pathname === '/api/tags') return reply(route, [])
      if (url.pathname === '/api/questions/') return reply(route, { items: [
        { id: 947, type: 4, difficulty: 3, content: '列表里的题干', answer_status: 'confirmed', tag_names: [] },
      ], total: 1, page: 1, page_size: 10 })
      if (url.pathname === '/api/favorites/folders') {
        if (method === 'POST') return reply(route, { ...folder, id: 2, name: '新夹', items_count: 0 })
        return reply(route, [{ ...folder, items_count: memberships.size }])
      }
      if (url.pathname === '/api/favorites/status') {
        return reply(route, memberships.size
          ? [{ question_id: 947, folder_ids: [...memberships] }] : [])
      }
      if (url.pathname === '/api/favorites/folders/1/items') return reply(route, itemExists
        ? { items: order, total: order.length, page: 1, page_size: 20 }
        : { items: [], total: 0, page: 1, page_size: 20 })
      if (url.pathname === '/api/favorites/items/reorder' && method === 'POST') {
        const ids = route.request().postDataJSON().item_ids
        order = ids.map(id => order.find(row => row.id === id))
        return reply(route, null)
      }
      if (url.pathname === '/api/favorites/items' && method === 'POST') {
        memberships.add(1)
        return reply(route, { id: 11, folder_id: 1, question_id: 947, note: null, sort: 1, created: true })
      }
      if (url.pathname === '/api/favorites/items/1/947' && method === 'DELETE') {
        memberships.delete(1)
        order = order.filter(row => row.question_id !== 947)
        itemExists = order.length > 0
        return reply(route, null)
      }
      if (/^\/api\/favorites\/items\/\d+$/.test(url.pathname) && method === 'PATCH') {
        return reply(route, { id: 11, note: '更新后的备注', sort: 1 })
      }
      return reply(route, [])
    })
    try {
      await run({ page, origin, calls, memberships, order: () => order })
      assert.deepEqual(errors, [])
    } finally { await context.close() }
  })

  try {
    await scenario('list star joins a folder without opening the row detail', async ({ page, origin, calls, memberships }) => {
      await page.goto(origin + '/questions')
      await page.locator('.el-table__row').first().waitFor()
      const row = page.locator('.el-table__row').first()
      await row.getByTestId('favorite-trigger').click()
      const pop = page.locator('.favorite-popover:visible').first()
      await pop.waitFor()
      await pop.getByText('易错题').click()
      await page.waitForFunction(() => document.querySelector('[data-testid="favorite-trigger"]')?.innerText.includes('★'))
      assert.ok(calls.includes('POST /api/favorites/items'), '应调用加入收藏接口')
      assert.ok(memberships.size === 1)
      assert.equal(await page.locator('.el-dialog:visible').count(), 0, '点星标不应打开题目详情')
    })

    await scenario('folder page shows items, saves a note and removes the favorite', async ({ page, origin, calls }) => {
      await page.goto(origin + '/favorites')
      await page.locator('.folder-row').first().waitFor()
      const card = page.locator('.item-card').first()
      await card.waitFor()
      assert.match(await card.innerText(), /收藏的题干/)

      await card.getByRole('button', { name: '备注' }).click()
      const dialog = page.locator('.el-dialog:visible').first()
      await dialog.waitFor()
      await dialog.locator('textarea').fill('更新后的备注')
      const patched = page.waitForResponse(r => r.request().method() === 'PATCH'
        && r.url().includes('/api/favorites/items/'))
      await dialog.getByRole('button', { name: '保存' }).click()
      await patched
      assert.ok(calls.some(call => call.startsWith('PATCH /api/favorites/items/')), '应保存备注')

      await card.getByRole('button', { name: '取消收藏' }).click()
      await page.waitForFunction(() => document.querySelectorAll('.item-card').length === 1)
      assert.ok(calls.includes('DELETE /api/favorites/items/1/947'))
    })

    await scenario('dragging a card reorders the folder and persists the new order', async ({ page, origin, calls, order }) => {
      await page.goto(origin + '/favorites')
      await page.locator('.item-card').nth(1).waitFor()
      const cards = page.locator('.item-card')
      assert.equal(await cards.nth(0).getAttribute('data-qid'), '947')
      await cards.nth(0).dragTo(cards.nth(1))
      await page.waitForFunction(() => document.querySelector('.item-card')?.getAttribute('data-qid') === '3843')
      assert.ok(calls.includes('POST /api/favorites/items/reorder'), '拖拽后应保存顺序')
      assert.deepEqual(order().map(row => row.question_id), [3843, 947])
    })
  } finally {
    await browser.close()
    await vite.close()
  }
})
