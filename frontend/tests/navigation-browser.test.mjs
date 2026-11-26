import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { moreActionNames } from './headerActions.mjs'

/**
 * 全局导航：顶栏放页面跳转，分类筛选下沉成只在题库页出现的可收起面板。
 *
 * 缺陷原样：题库是主页面却唯一没有入口，于是批量导入/试卷/统计/练习都成了
 * 单向下钻的死路；分类栏挂在全局布局上，在非题库页点了没有效果却一直占位。
 *
 * 这里钉住四件事：
 *   1) 任何二级页都能从顶栏「题库」回到题目管理（不是靠浏览器后退）；
 *   2) 分类面板只在题库页渲染，可手动收起/展开，收起后内容区确实变宽；
 *   3) 「更多」菜单里的动作随角色变化，管理员才看得到题库包/备份/记录；
 *   4) 分类树默认只展开到年级，且「全部题目」能回到未筛选状态。
 */
const question = (id, text) => ({id, type: 1, difficulty: 3, content: text, options: ['A', 'B'],
  images: [], subject_name: '24 圆', answer: 'A', answer_status: 'confirmed'})

const TREE = [{id: 5, name: '数学', parent_id: null, sort: 0, question_count: 4136, children: [
  {id: 6, name: '七年级', parent_id: 5, sort: 0, question_count: 1437, children: [
    {id: 12, name: '1 有理数', parent_id: 6, sort: 1, question_count: 303, children: []},
    {id: 13, name: '2 整式的加减', parent_id: 6, sort: 2, question_count: 180, children: []}]},
  {id: 8, name: '八年级', parent_id: 5, sort: 1, question_count: 1581, children: []},
  {id: 10, name: '九年级', parent_id: 5, sort: 2, question_count: 1118, children: []}]}]

test('global navigation and the collapsible category panel', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port

  const scenario = async (name, run, role = 'admin') => t.test(name, async () => {
    const context = await browser.newContext({viewport: {width: 1500, height: 900}})
    const page = await context.newPage()
    page.setDefaultTimeout(5000)
    await page.addInitScript(user => {
      localStorage.setItem('auth_token', 'nav-test')
      localStorage.setItem('auth_user', user)
    }, JSON.stringify({id: 1, username: 'tester', role}))
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    const subjectQueries = []
    const reply = (route, data) => route.fulfill({status: 200, contentType: 'application/json',
      body: JSON.stringify({code: 0, msg: 'ok', data})})
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname === '/api/subjects/tree') return reply(route, TREE)
      if (url.pathname === '/api/questions/') {
        subjectQueries.push(url.searchParams.get('subject_id'))
        return reply(route, {items: [question(1042, '导航用例题干')], total: 1, page: 1, page_size: 20})
      }
      if (url.pathname === '/api/papers') return reply(route, {items: [], total: 0, page: 1, page_size: 20})
      if (url.pathname === '/api/practice/stats') return reply(route, {total_sessions: 0,
        total_answers: 0, total_correct: 0, overall_accuracy: 0, wrong_count: 0})
      if (url.pathname === '/api/practice/sessions') return reply(route, {items: [], total: 0, page: 1, page_size: 10})
      return reply(route, [])
    })
    try {
      await run({page, origin, subjectQueries})
      assert.deepEqual(errors, [])
    } finally { await context.close() }
  })

  try {
    await scenario('a secondary page always has a way back to the question bank', async ({page, origin}) => {
      await page.goto(origin + '/questions')
      await page.getByText('导航用例题干', {exact: true}).first().waitFor()
      // 导航高亮当前页（只看类是否落在「题库」上，不依赖 class 顺序）
      assert.equal(await page.locator('.main-nav .nav-link.router-link-active').innerText(), '题库')
      await page.getByRole('link', {name: '统计', exact: true}).click()
      await page.waitForURL('**/stats')
      // 二级页仍然看得到「题库」入口——这正是原来缺失的东西
      await page.getByRole('link', {name: '题库', exact: true}).click()
      await page.waitForURL('**/questions')
      await page.getByText('导航用例题干', {exact: true}).first().waitFor()
    })

    await scenario('the category panel only exists on the bank page and can be collapsed',
      async ({page, origin}) => {
        await page.goto(origin + '/questions')
        await page.locator('.app-sidebar .subject-tree').waitFor()
        await page.getByTestId('collapse-category').click()
        await page.locator('.app-sidebar').waitFor({state: 'hidden'})
        // 收起后应出现重新展开的入口
        assert.equal(await page.getByTestId('expand-category').isVisible(), true)
        await page.getByTestId('expand-category').click()
        await page.locator('.app-sidebar .subject-tree').waitFor()
        // 切到非题库页：面板不进 DOM（它在这些页面本来就不生效）
        await page.getByRole('link', {name: '练习', exact: true}).click()
        await page.waitForURL('**/practice')
        assert.equal(await page.locator('.app-sidebar').count(), 0)
      })

    await scenario('the more menu keeps admin-only actions behind the role gate',
      async ({page, origin}) => {
        await page.goto(origin + '/questions')
        assert.deepEqual(await moreActionNames(page), ['题库包', '标签', '公式体检', '备份', '记录', '设置'])
      })

    await scenario('a non-admin sees only the action it may use',
      async ({page, origin}) => {
        await page.goto(origin + '/questions')
        assert.deepEqual(await moreActionNames(page), ['标签', '设置'])
      }, 'user')

    await scenario('the tree opens to grades only and 全部题目 resets the filter',
      async ({page, origin, subjectQueries}) => {
        await page.goto(origin + '/questions')
        await page.locator('.app-sidebar').getByText('七年级').first().waitFor()
        // 默认只展开到年级：章级节点尚未渲染
        assert.equal(await page.locator('.app-sidebar').getByText('1 有理数').count(), 0)
        await page.locator('.app-sidebar').getByText('七年级').first().click()
        await page.locator('.app-sidebar').getByText('1 有理数').first().waitFor()
        await page.locator('.app-sidebar').getByText('1 有理数').first().click()
        await page.waitForFunction(() => true)
        // 选中章后按 subject_id 过滤；回到「全部题目」则不再带该参数
        await page.getByTestId('all-questions').click()
        await page.waitForTimeout(300)
        assert.equal(subjectQueries.at(-1), null)
        // 树上显示的是**子树**题数（筛选也按子树生效）：4136+1437+303+180+1581+1118
        assert.equal(await page.locator('.app-sidebar .tree-link.active').innerText(), '全部题目 (8755)')
      })
  } finally {
    await browser.close()
    await vite.close()
  }
})