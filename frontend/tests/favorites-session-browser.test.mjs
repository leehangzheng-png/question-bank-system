import assert from 'node:assert/strict'
import test from 'node:test'
import { mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const folder = (id, name) => ({ id, name, note: name + '-note', sort: id, items_count: 41,
  created_at: '2026-11-19T10:00:00', updated_at: '2026-11-19T10:00:00' })
const item = (id, folderId = id) => ({ id, folder_id: folderId, question_id: id,
  type: 4, type_name: '填空题', content: 'question-' + id, options: null, images: null,
  difficulty: 3, note: null, sort: 0, answer_status: 'confirmed', subject_name: null,
  created_at: '2026-11-19T10:00:00', answer: null, explanation: null })
const reply = (route, data, status = 200) => route.fulfill({ status, contentType: 'application/json',
  body: JSON.stringify(status === 200 ? { code: 0, msg: 'ok', data } : data) })
const rows = (items, page = 1, total = items.length) => ({ items, total, page, page_size: 20 })
const settle = page => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
async function capture(page, name) {
  if (!process.env.FAVORITES_SCREENSHOTS) return
  mkdirSync(process.env.FAVORITES_SCREENSHOTS, { recursive: true })
  await settle(page)
  await page.waitForFunction(() => [...document.querySelectorAll('.el-loading-mask')]
    .every(element => !element.getClientRects().length || getComputedStyle(element).display === 'none'))
  await page.evaluate(async () => {
    await Promise.all(document.getAnimations().filter(animation => animation.effect?.getTiming().iterations !== Infinity)
      .map(animation => animation.finished.catch(() => {})))
  })
  await page.screenshot({ path: path.join(process.env.FAVORITES_SCREENSHOTS, name + '.png'), fullPage: true })
}

test('favorites state belongs to the session, folder and page that requested it', async t => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port
  async function scenario(name, run) {
    await t.test(name, async () => {
      const context = await browser.newContext({ viewport: { width: 1500, height: 950 } })
      const page = await context.newPage()
      page.setDefaultTimeout(7000)
      const errors = []
      page.on('pageerror', error => errors.push(error.message))
      await page.addInitScript(() => {
        if (sessionStorage.getItem('seeded')) return
        sessionStorage.setItem('seeded', '1')
        localStorage.setItem('auth_token', 'A-token')
        localStorage.setItem('auth_session', 'A-session')
        localStorage.setItem('auth_user', JSON.stringify({ id: 1, username: 'A', role: 'admin' }))
      })
      try { await run(page); assert.deepEqual(errors, []) }
      finally { await context.close() }
    })
  }
  try {
    await scenario('logout and UI login replace cached folder names, notes and counts', async page => {
      const folderCalls = []
      await page.route(url => url.pathname.startsWith('/api/'), route => {
        const p = new URL(route.request().url()).pathname
        if (p === '/api/v1/auth/login') return reply(route, {
          token: { access_token: 'B-token', expires_in: 999 }, user: { id: 2, username: 'B', role: 'admin' } })
        if (p === '/api/favorites/folders') {
          const account = route.request().headers().authorization === 'Bearer A-token' ? 'A' : 'B'
          folderCalls.push(account)
          return reply(route, [folder(account === 'A' ? 1 : 2, account + '-private-folder')])
        }
        if (p === '/api/questions/') return reply(route, rows([item(5)]))
        return reply(route, [])
      })
      await page.goto(origin + '/questions')
      await page.waitForFunction(async () => (await import('/src/stores/favorites.ts')).useFavoritesStore().folders.length === 1)
      await page.getByRole('button', { name: '退出', exact: true }).click()
      await page.getByPlaceholder('用户名').fill('B')
      await page.getByPlaceholder('密码', { exact: true }).fill('password')
      await page.getByRole('button', { name: '登录', exact: true }).click()
      await page.waitForURL('**/questions')
      await page.locator('.el-table__row').first().waitFor()
      const cached = await page.evaluate(async () => {
        const store = (await import('/src/stores/favorites.ts')).useFavoritesStore()
        await store.loadFolders()
        return store.folders
      })
      assert.deepEqual(cached.map(row => [row.id, row.name, row.note]), [[2, 'B-private-folder', 'B-private-folder-note']])
      assert.ok(folderCalls.includes('B'))
    })

    for (const operation of ['folders', 'status', 'add', 'remove', 'default']) {
      await scenario('late ' + operation + ' cannot repopulate or continue under another account', async page => {
        let pending
        let arrive
        const started = new Promise(resolve => { arrive = resolve })
        const mutations = []
        await page.route(url => url.pathname.startsWith('/api/'), route => {
          const req = route.request(), p = new URL(req.url()).pathname
          const a = req.headers().authorization === 'Bearer A-token'
          if (req.method() !== 'GET') mutations.push([req.method(), p, req.headers().authorization])
          if (a && ((operation === 'folders' && p.endsWith('/folders'))
            || (operation === 'status' && p.endsWith('/status'))
            || (operation === 'add' && req.method() === 'POST')
            || (operation === 'remove' && req.method() === 'DELETE')
            || (operation === 'default' && req.method() === 'POST'))) { pending = route; arrive(); return }
          if (p.endsWith('/folders')) return reply(route, a ? [] : [folder(2, 'B-only')])
          if (p.endsWith('/status')) return reply(route, [{ question_id: 7, folder_ids: [2] }])
          return reply(route, [])
        })
        await page.goto(origin + '/settings')
        await page.evaluate(async operation => {
          const store = (await import('/src/stores/favorites.ts')).useFavoritesStore()
          window.operation = (operation === 'folders' ? store.loadFolders(true)
            : operation === 'status' ? store.loadStatus([7])
            : operation === 'add' ? store.setMembership(7, [1, 3])
            : operation === 'remove' ? store.remove(7, 2) : store.toggleDefault(7)).catch(() => {})
        }, operation)
        await started
        await page.evaluate(async () => {
          const { establishAuthSession } = await import('/src/utils/authSession.ts')
          establishAuthSession('B-token', { id: 2, username: 'B', role: 'admin' })
          const store = (await import('/src/stores/favorites.ts')).useFavoritesStore()
          await store.loadFolders()
          await store.loadStatus([7])
        })
        await reply(pending, operation === 'folders' ? [folder(1, 'A-private')]
          : operation === 'status' ? [{ question_id: 7, folder_ids: [1] }]
          : operation === 'default' ? folder(1, '默认收藏') : null)
        await page.evaluate(() => window.operation)
        const state = await page.evaluate(async () => {
          const s = (await import('/src/stores/favorites.ts')).useFavoritesStore()
          return { folders: s.folders.map(f => f.name), status: s.folderIdsOf(7) }
        })
        assert.deepEqual(state, { folders: ['B-only'], status: [2] })
        assert.ok(mutations.every(row => row[2] === 'Bearer A-token'), 'old operation must not send mutations as B')
      })
    }

    await scenario('a folder created by a departed account cannot favorite as the next account', async page => {
      let pending, arrive
      const started = new Promise(resolve => { arrive = resolve })
      const additions = []
      await page.route(url => url.pathname.startsWith('/api/'), route => {
        const req = route.request(), p = new URL(req.url()).pathname
        if (p === '/api/v1/auth/login') return reply(route, {
          token: { access_token: 'B-token' }, user: { id: 2, username: 'B', role: 'admin' } })
        if (p === '/api/favorites/folders' && req.method() === 'POST') { pending = route; arrive(); return }
        if (p === '/api/favorites/folders') return reply(route, [folder(2, '收藏夹')])
        if (p === '/api/questions/') return reply(route, rows([item(7)]))
        if (p === '/api/favorites/items') additions.push(req.headers().authorization)
        return reply(route, [])
      })
      await page.goto(origin + '/questions')
      await page.getByTestId('favorite-trigger').first().click()
      const pop = page.locator('.favorite-popover:visible')
      await pop.getByPlaceholder('新建收藏夹名称').fill('A-new-folder')
      await pop.getByRole('button', { name: '新建', exact: true }).click()
      await started
      await page.getByRole('button', { name: '退出', exact: true }).click()
      await page.getByPlaceholder('用户名').fill('B')
      await page.getByPlaceholder('密码', { exact: true }).fill('password')
      await page.getByRole('button', { name: '登录', exact: true }).click()
      await page.waitForURL('**/questions')
      await page.locator('.el-table__row').waitFor()
      const received = page.waitForResponse(response => response.request().method() === 'POST' && response.url().endsWith('/favorites/folders'))
      await reply(pending, folder(1, 'A-new-folder'))
      await received; await settle(page)
      assert.deepEqual(additions, [])
    })

    await scenario('switching identity before dispatch cancels the old mutation', async page => {
      const mutations = []
      await page.route(url => url.pathname.startsWith('/api/'), route => {
        if (route.request().method() !== 'GET') mutations.push(route.request().headers().authorization)
        return reply(route, [])
      })
      await page.goto(origin + '/settings')
      await page.evaluate(async () => {
        const store = (await import('/src/stores/favorites.ts')).useFavoritesStore()
        const { establishAuthSession } = await import('/src/utils/authSession.ts')
        const pending = store.add(7, 1).catch(() => {})
        establishAuthSession('B-token', { id: 2, username: 'B', role: 'admin' })
        await pending
      })
      assert.deepEqual(mutations, [])
    })

    await scenario('all public share APIs omit account credentials and retain the session on 401', async page => {
      const headers = []
      await page.route(url => url.pathname.startsWith('/api/'), route => {
        if (!new URL(route.request().url()).pathname.startsWith('/api/share/')) return reply(route, [])
        headers.push(route.request().headers().authorization)
        return reply(route, { detail: '需要验证分享密码' }, 401)
      })
      await page.goto(origin + '/settings')
      await page.evaluate(async () => {
        const api = await import('/src/api/folderShare.ts')
        await Promise.allSettled([api.getFolderShareMeta('tok'), api.verifyFolderShare('tok', 'wrong'), api.getFolderShareItems('tok', {})])
      })
      assert.equal(await page.evaluate(() => localStorage.getItem('auth_token')), 'A-token')
      assert.equal(new URL(page.url()).pathname, '/settings')
      assert.deepEqual(headers, [undefined, undefined, undefined])
    })

    await scenario('expired share access returns to password gate and can be reverified', async page => {
      let requests = 0, verifies = 0
      await page.route(url => url.pathname.startsWith('/api/'), route => {
        const p = new URL(route.request().url()).pathname
        if (p.endsWith('/tok')) return reply(route, { name: '分享夹', note: null, count: 1,
          need_password: true, password_protected: true, expires_at: null })
        if (p.endsWith('/verify')) return reply(route, { access_token: 'access-' + ++verifies, expires_in: 7200 })
        if (p.endsWith('/items')) return ++requests === 2 ? reply(route, { detail: '访问凭据失效' }, 401) : reply(route, rows([item(requests)]))
        return reply(route, [])
      })
      await page.goto(origin + '/share/folder/tok')
      await page.locator('.gate input').fill('correct')
      await page.locator('.gate button').click()
      await page.locator('.item').waitFor()
      const expired = page.waitForResponse(response => response.status() === 401)
      await page.getByText('显示答案与解析', { exact: false }).click()
      await expired; await settle(page)
      assert.equal(await page.evaluate(() => localStorage.getItem('auth_token')), 'A-token')
      await page.locator('.gate').waitFor()
      assert.equal(new URL(page.url()).pathname, '/share/folder/tok')
      assert.equal(await page.locator('.item').count(), 0)
      await capture(page, 'share-reverify')
      await page.locator('.gate input').fill('correct-again')
      await page.locator('.gate button').click()
      await page.getByText('question-3', { exact: true }).waitFor()
    })

    for (const change of ['folder', 'page']) {
      await scenario('late response cannot replace the selected ' + change, async page => {
        let pending, arrived
        const started = new Promise(resolve => { arrived = resolve })
        let count = 0
        const deletes = []
        await page.route(url => url.pathname.startsWith('/api/'), route => {
          const url = new URL(route.request().url()), p = url.pathname
          if (p === '/api/favorites/folders') return reply(route, [folder(1, 'Folder-A'), folder(2, 'Folder-B')])
          if (p.endsWith('/items')) {
            count++
            if ((change === 'folder' && count === 2) || (change === 'page' && url.searchParams.get('page') === '2')) {
              pending = route; arrived(); return
            }
            return reply(route, rows([item(change === 'folder' ? (p.includes('/2/') ? 2 : 10) : Number(url.searchParams.get('page')) * 10, p.includes('/2/') ? 2 : 1)], Number(url.searchParams.get('page')), 41))
          }
          if (route.request().method() === 'DELETE') deletes.push(p)
          return reply(route, [])
        })
        await page.goto(origin + '/favorites')
        await page.locator('.item-card').waitFor()
        await page.locator('.el-pager li').filter({ hasText: /^2$/ }).click()
        await started
        if (change === 'folder') await page.locator('.folder-row').filter({ hasText: 'Folder-B' }).click()
        else await page.locator('.el-pager li').filter({ hasText: /^3$/ }).click()
        await page.getByText(change === 'folder' ? 'question-2' : 'question-30', { exact: true }).waitFor()
        const received = page.waitForResponse(response => response.url() === pending.request().url())
        await reply(pending, rows([item(1)], change === 'folder' ? 1 : 2, 41))
        await received; await settle(page)
        assert.equal(await page.locator('.item-card').getAttribute('data-qid'), change === 'folder' ? '2' : '30')
        assert.match(await page.locator('.item-head').innerText(), change === 'folder' ? /Folder-B/ : /Folder-A/)
        await capture(page, 'selected-' + change)
        if (change === 'folder') {
          const removed = page.waitForResponse(response => response.request().method() === 'DELETE')
          await page.getByRole('button', { name: '取消收藏', exact: true }).click()
          await removed
          assert.deepEqual(deletes, ['/api/favorites/items/2/2'])
        }
      })
    }
  } finally { await browser.close(); await vite.close() }
})
