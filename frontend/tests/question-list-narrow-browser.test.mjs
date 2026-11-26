import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'

/**
 * 窄屏（1366/1280）题库列表不能挤成一团。
 *
 * 缺陷原样：宽版全部列要 1294px，而 1366 屏的表格区只有 1098px。结果是表格必须横向滚动，
 * 固定的「操作」列盖住「收藏」列——用户看不到星标、点不到收藏，标签还会溢出列边界。
 *
 * 这里钉住：
 *   1) 表格区 < 1300px 时折叠「答案状态/难度/标签」三个独立列，信息并到题目上方的 meta 行；
 *   2) 折叠后不出现横向滚动，收藏星标与编辑/删除按钮都在视口内；
 *   3) 表格区足够宽时恢复独立列，meta 行消失；
 *   4) 窗口变宽后（ResizeObserver）即时切换，不需要刷新页面。
 */
const QUESTIONS = [
  { id: 9001, type: 1, difficulty: 3, answer_status: 'unknown',
    tag_names: ['知识点:角平分线的性质', '章:12 全等三角形', '知识点:全等三角形的判定', '知识点:全等三角形的性质'],
    content: '如图，△ABC 中，AD⊥BC 交 BC 于点 D，AE 平分 ∠BAC，求 △CDE 面积的最大值。',
    images: [], options: ['A. 1', 'B. 2'] },
  { id: 9002, type: 2, difficulty: 5, answer_status: 'confirmed', tag_names: ['章:12 全等三角形'],
    content: '若 m、n 是有理数，方程解的情况是（ ）', images: [], options: null },
]

test('narrow question table folds secondary columns instead of scrolling sideways', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port

  const open = async (width, height = 800) => {
    const context = await browser.newContext({viewport: {width, height}})
    const page = await context.newPage()
    page.setDefaultTimeout(8000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'narrow-test')
      localStorage.setItem('auth_user', JSON.stringify({id: 1, username: 'tester', role: 'admin'}))
    })
    const errors = []
    const lists = []
    page.on('pageerror', e => errors.push(e.message))
    const reply = (route, data) => route.fulfill({status: 200, contentType: 'application/json',
      body: JSON.stringify({code: 0, msg: 'ok', data})})
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname === '/api/subjects/tree') return reply(route, [])
      if (url.pathname === '/api/tags') return reply(route, [])
      if (url.pathname === '/api/questions/') { lists.push(url.search); return reply(route, {items: QUESTIONS,
        total: QUESTIONS.length, page: 1, page_size: 10}) }
      if (url.pathname === '/api/semantic-search/') return reply(route, QUESTIONS.map(row => ({
        question_id: row.id, content: row.content, type: row.type, difficulty: row.difficulty,
        subject_id: null, answer_status: row.answer_status, tags: [], images: [], score: 0.9 })))
      return reply(route, [])
    })
    await page.goto(origin + '/questions')
    await page.locator('.el-table__row').first().waitFor()
    return {context, page, errors, lists}
  }

  const headers = async page => {
    const texts = await page.locator('.el-table__header th').allInnerTexts()
    return texts.map(text => text.trim()).filter(Boolean)
  }
  const bodyOverflow = page => page.evaluate(() => {
    const body = document.querySelector('.el-table__body-wrapper .el-scrollbar__wrap')
      || document.querySelector('.el-table__body-wrapper')
    return body.scrollWidth - body.clientWidth
  })

  let narrow = null
  let wide = null
  try {
    await t.test('1280px: secondary columns move into the row, no sideways scroll', async () => {
      narrow = await open(1280)
      const {page, errors} = narrow
      assert.deepEqual(await headers(page), ['#', '题型', '题目内容', '收藏', '操作'],
        '窄屏只保留常驻列，答案状态/难度/标签不应再占独立列')
      assert.ok(await page.locator('[data-testid="narrow-hint"]').isVisible(), '应提示列已被折叠')

      const meta = page.locator('[data-testid="row-meta"]').first()
      await meta.waitFor()
      const metaText = await meta.innerText()
      assert.match(metaText, /未知（待补全）/, '答案状态必须还在（并到 meta 行）')
      assert.match(metaText, /难度/, '难度必须还在')
      assert.match(metaText, /知识点:角平分线的性质/, '标签必须还在')

      assert.ok(await bodyOverflow(page) <= 1, '窄屏不应再需要横向滚动')
      assert.deepEqual(errors, [])

      // 收藏星标与操作按钮必须完整落在视口内：否则用户点不到
      const fav = await page.locator('[data-testid="favorite-trigger"]').first().boundingBox()
      assert.ok(fav && fav.x >= 0 && fav.x + fav.width <= 1280, '收藏星标被挤出视口了')
      const edit = await page.locator('.el-table__row .el-button').filter({hasText: '编辑'}).first().boundingBox()
      assert.ok(edit && edit.x + edit.width <= 1280, '编辑按钮被挤出视口了')
      const del = await page.locator('.el-table__row .el-button').filter({hasText: '删除'}).first().boundingBox()
      assert.ok(del && del.x + del.width <= 1280, '删除按钮被挤出视口了')
    })

    await t.test('1600px: dedicated columns come back and the meta row disappears', async () => {
      wide = await open(1600, 900)
      const {page, errors} = wide
      const texts = await headers(page)
      for (const label of ['答案状态', '难度', '标签']) {
        assert.ok(texts.includes(label), '宽屏应有独立列：' + label + '（实际 ' + texts.join('/') + '）')
      }
      assert.equal(await page.locator('[data-testid="row-meta"]').count(), 0, '宽屏不应重复显示 meta 行')
      assert.equal(await page.locator('[data-testid="narrow-hint"]').count(), 0, '宽屏不应显示折叠提示')
      assert.ok(await bodyOverflow(page) <= 1, '宽屏也不该横向滚动')
      assert.deepEqual(errors, [])
    })

    await t.test('1280px: extra filters hide behind 更多筛选 and report the active count', async () => {
      const {page, lists} = await open(1280)
      const panel = page.locator('[data-testid="filter-more"]')
      const toggle = page.locator('[data-testid="more-filters"]')
      assert.equal(await panel.isVisible(), false, '窄屏默认收起难度/答案/收藏夹/标签')
      assert.equal(await toggle.isVisible(), true, '应收起在「更多筛选」按钮后面')

      await toggle.click()
      await panel.waitFor({state: 'visible'})
      assert.equal(await page.locator('[data-testid="favorite-filter"]').isVisible(), true,
        '展开后收藏夹筛选必须可见')

      // 勾一个难度：按钮上要显示已生效的条件数，并且真的带着条件去查
      await panel.locator('.el-checkbox').filter({hasText: '中'}).click()
      await page.waitForFunction(() => document.querySelector('[data-testid="more-filters"]')?.textContent?.includes('（1）'),
        null, {timeout: 5000})
      for (let attempt = 0; attempt < 30 && !lists.some(search => search.includes('difficulty=3')); attempt++) {
        await page.waitForTimeout(100)
      }
      assert.ok(lists.some(search => search.includes('difficulty=3')), '勾选难度后必须带 difficulty=3 重新查询')
      assert.equal(await page.locator('[data-testid="clear-more-filters"]').isVisible(), true)

      await page.locator('[data-testid="clear-more-filters"]').click()
      await page.waitForFunction(() => !document.querySelector('[data-testid="more-filters"]')?.textContent?.includes('（'),
        null, {timeout: 5000})
    })

    await t.test('1920px: every filter stays inline, no 更多筛选 button', async () => {
      const wide = await open(1920, 1000)
      try {
        assert.equal(await wide.page.locator('[data-testid="more-filters"]').count(), 0)
        assert.equal(await wide.page.locator('[data-testid="filter-more"]').isVisible(), true)
        assert.equal(await wide.page.locator('[data-testid="tag-filter"]').isVisible(), true)
      } finally { await wide.context.close() }
    })

    // 语义模式多一列「相关度」（112px），同样宽的窗口应该折列而不是滚动
    await t.test('1650px: keyword needs 1294px (wide) but semantic needs 1406px (narrow)', async () => {
      const context = await browser.newContext({viewport: {width: 1650, height: 900}})
      const page = await context.newPage()
      page.setDefaultTimeout(8000)
      await page.addInitScript(() => {
        localStorage.setItem('auth_token', 'narrow-test')
        localStorage.setItem('auth_user', JSON.stringify({id: 1, username: 'tester', role: 'admin'}))
      })
      const reply = (route, data) => route.fulfill({status: 200, contentType: 'application/json',
        body: JSON.stringify({code: 0, msg: 'ok', data})})
      await page.route('**/api/**', async route => {
        const url = new URL(route.request().url())
        if (!url.pathname.startsWith('/api/')) return route.continue()
        if (url.pathname === '/api/subjects/tree') return reply(route, [])
        if (url.pathname === '/api/tags') return reply(route, [])
        if (url.pathname === '/api/questions/') return reply(route, {items: QUESTIONS, total: QUESTIONS.length,
          page: 1, page_size: 10})
        if (url.pathname === '/api/semantic-search/') return reply(route, QUESTIONS.map(row => ({
          question_id: row.id, content: row.content, type: row.type, difficulty: row.difficulty,
          subject_id: null, answer_status: row.answer_status, tags: [], images: [], score: 0.9 })))
        return reply(route, [])
      })
      try {
        await page.goto(origin + '/questions')
        await page.locator('.el-table__row').first().waitFor()
        assert.ok((await headers(page)).includes('答案状态'), '1650px 关键词模式应能放下全部列')

        await page.locator('.el-radio-button').filter({hasText: '语义'}).click()
        const input = page.locator('.filter-bar input').first()
        await input.click()
        await input.fill('二次函数极值')
        await input.press('Enter')
        await page.locator('[data-testid="narrow-hint"]').waitFor()
        const texts = await headers(page)
        assert.ok(!texts.includes('答案状态'), '语义模式多 112px 相关度列，同宽度必须折叠（实际 ' + texts.join('/') + '）')
        assert.ok(texts.includes('题目内容') && texts.includes('收藏'), '常驻列不能丢')
        assert.ok(await bodyOverflow(page) <= 1, '语义模式也不该横向滚动')
      } finally { await context.close() }
    })

    await t.test('widening the window switches layout without a reload', async () => {
      const {page} = narrow
      await page.evaluate(() => window.scrollTo(0, 0))
      await page.setViewportSize({width: 1600, height: 900})
      await page.waitForFunction(() => {
        const texts = [...document.querySelectorAll('.el-table__header th')].map(th => th.innerText.trim())
        return texts.includes('答案状态') && !document.querySelector('[data-testid="row-meta"]')
      }, null, {timeout: 5000})
      assert.equal(await page.locator('[data-testid="narrow-hint"]').count(), 0)
    })
  } finally {
    await narrow?.context.close()
    await wide?.context.close()
    await browser.close()
    await vite.close()
  }
})
