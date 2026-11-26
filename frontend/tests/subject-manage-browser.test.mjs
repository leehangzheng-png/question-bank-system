import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'

/**
 * 科目管理：题库页左侧分类面板里新增「＋科目」，用来自己加别的学科和章节。
 *
 * 之前只有拖拽移动，没有任何新建入口——「数学 → 年级 → 章」那棵树只能是脚本灌进去的，
 * 想加物理/化学这类别的学科只能改数据库。这里钉住四件事：
 *   1) 只有管理员看得到入口，普通用户看不到；
 *   2) 新增学科 = POST /subjects/ {name, parent_id: null}，树里立刻出现；
 *   3) 在节点上加子科目/改名走同一套 API，parent_id 指向点开的那个节点；
 *   4) 有题目的科目删除被后端 409 拒绝时，界面给出提示且节点不消失。
 */
const question = (id, text) => ({id, type: 1, difficulty: 3, content: text, options: ['A', 'B'],
  images: [], subject_name: '数学', answer: 'A', answer_status: 'confirmed'})

const SUBJECTS = () => [
  {id: 5, name: '数学', parent_id: null, sort: 0, question_count: 4136},
  {id: 6, name: '七年级', parent_id: 5, sort: 0, question_count: 1437},
  {id: 12, name: '1 有理数', parent_id: 6, sort: 1, question_count: 303},
]

const toTree = flat => {
  const byId = new Map(flat.map(s => [s.id, {...s, children: []}]))
  const roots = []
  for (const node of byId.values()) {
    const parent = node.parent_id === null ? null : byId.get(node.parent_id)
    if (parent) parent.children.push(node); else roots.push(node)
  }
  return roots
}

test('subject management from the category panel', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port

  const scenario = async (name, run, role = 'admin') => t.test(name, async () => {
    const context = await browser.newContext({viewport: {width: 1500, height: 900}})
    const page = await context.newPage()
    page.setDefaultTimeout(6000)
    await page.addInitScript(user => {
      localStorage.setItem('auth_token', 'subject-test')
      localStorage.setItem('auth_user', user)
    }, JSON.stringify({id: 1, username: 'tester', role}))
    const errors = []
    page.on('pageerror', e => errors.push(e.message))

    let subjects = SUBJECTS()
    let nextId = 100
    const writes = []
    const reply = (route, data, msg = 'ok', code = 0) => route.fulfill({status: 200,
      contentType: 'application/json', body: JSON.stringify({code, msg, data})})
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      const method = route.request().method()
      if (url.pathname === '/api/subjects/tree') return reply(route, toTree(subjects))
      // 管理对话框拉的是**扁平**列表（自己建成树），/tree 才给嵌套结构
      if (url.pathname === '/api/subjects/' && method === 'GET') return reply(route, subjects)
      if (url.pathname === '/api/subjects/' && method === 'POST') {
        const body = route.request().postDataJSON()
        writes.push({method, body})
        const created = {id: nextId++, name: body.name, parent_id: body.parent_id ?? null,
          sort: 99, question_count: 0}
        subjects = [...subjects, created]
        return reply(route, created, '创建成功')
      }
      const match = url.pathname.match(/^\/api\/subjects\/(\d+)$/)
      if (match && method === 'PUT') {
        const id = Number(match[1]); const body = route.request().postDataJSON()
        writes.push({method, id, body})
        subjects = subjects.map(s => s.id === id ? {...s, ...body} : s)
        return reply(route, subjects.find(s => s.id === id), '更新成功')
      }
      if (match && method === 'DELETE') {
        const id = Number(match[1])
        writes.push({method, id})
        const node = subjects.find(s => s.id === id)
        if (node && (node.question_count || 0) > 0) {
          return route.fulfill({status: 409, contentType: 'application/json',
            body: JSON.stringify({code: 409, msg: '科目下仍有题目，不能删除；请先转移题目', data: null})})
        }
        subjects = subjects.filter(s => s.id !== id)
        return reply(route, null, '删除成功')
      }
      if (url.pathname === '/api/questions/') {
        return reply(route, {items: [question(1042, '科目管理用例题干')], total: 1, page: 1, page_size: 20})
      }
      if (url.pathname === '/api/papers') return reply(route, {items: [], total: 0, page: 1, page_size: 20})
      if (url.pathname === '/api/tags/') return reply(route, [])
      return reply(route, [])
    })

    try {
      await run({page, origin, writes, subjects: () => subjects})
      assert.deepEqual(errors, [])
    } finally { await context.close() }
  })

  try {
    await scenario('admin can open subject management from the category panel', async ({page, origin}) => {
      await page.goto(origin + '/questions')
      await page.locator('.app-sidebar .subject-tree').waitFor()
      const entry = page.getByTestId('manage-subjects')
      assert.equal(await entry.isVisible(), true, '管理员应看到「＋科目」入口')
      await entry.click()
      await page.getByTestId('subject-manage').waitFor()
      assert.equal(await page.getByTestId('add-root-subject').isVisible(), true)
    })

    await scenario('a non-admin does not get the entry', async ({page, origin}) => {
      await page.goto(origin + '/questions')
      await page.locator('.app-sidebar .subject-tree').waitFor()
      assert.equal(await page.getByTestId('manage-subjects').count(), 0)
    }, 'user')

    await scenario('新增学科后出现在树里，并且在它下面能加章节', async ({page, origin, writes, subjects}) => {
      await page.goto(origin + '/questions')
      await page.locator('.app-sidebar .subject-tree').waitFor()
      await page.getByTestId('manage-subjects').click()

      await page.getByPlaceholder('新学科名称，例如：物理').fill('物理')
      await page.getByTestId('add-root-subject').click()
      // 等的是**新节点出现**，不是节点总数——树里本来就有 3 个节点，按数量等会假通过
      await page.waitForFunction(() => document.querySelector('.manage-tree').innerText.includes('物理'))

      const rootWrite = writes.find(w => w.method === 'POST')
      assert.deepEqual(rootWrite.body, {name: '物理', parent_id: null})
      assert.match(await page.locator('.manage-tree').innerText(), /物理/)

      // 在「物理」节点上加章节（按钮按科目 id 定位，避免嵌套节点按文本误配到父节点）
      const physical = subjects().find(s => s.name === '物理')
      await page.getByTestId('add-child-' + physical.id).click()
      const box = page.locator('.el-message-box')
      await box.waitFor()
      await box.locator('input').fill('力学')
      await box.getByRole('button', {name: '新增'}).click()
      await page.waitForFunction(() => document.querySelector('.manage-tree').innerText.includes('力学'))

      const created = subjects().find(s => s.name === '力学')
      assert.ok(created, '子科目应写进数据源')
      const childWrite = writes.filter(w => w.method === 'POST').at(-1)
      assert.deepEqual(childWrite.body, {name: '力学', parent_id: created.parent_id})
      assert.equal(created.parent_id, subjects().find(s => s.name === '物理').id)
    })

    await scenario('改名与删除都走同一套接口，有题目的科目删不掉', async ({page, origin, writes}) => {
      await page.goto(origin + '/questions')
      await page.locator('.app-sidebar .subject-tree').waitFor()
      await page.getByTestId('manage-subjects').click()
      await page.locator('.manage-tree').waitFor()

      await page.getByTestId('rename-5').click()
      const box = page.locator('.el-message-box')
      await box.waitFor()
      await box.locator('input').fill('数学（改名）')
      await box.getByRole('button', {name: '保存'}).click()
      await page.waitForFunction(() => document.querySelector('.manage-tree').innerText.includes('数学（改名）'))
      const rename = writes.find(w => w.method === 'PUT')
      assert.deepEqual(rename.body, {name: '数学（改名）'})

      // 有题目：后端 409，界面必须提示且节点还在
      await page.getByTestId('remove-12').click()
      await page.locator('.el-message-box').getByRole('button', {name: '删除'}).click()
      await page.getByText('科目下仍有题目，不能删除；请先转移题目').first().waitFor()
      assert.match(await page.locator('.manage-tree').innerText(), /1 有理数/)
    })
  } finally {
    await browser.close()
    await vite.close()
  }
})
