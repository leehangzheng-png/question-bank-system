import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'

/**
 * 统计页：概览 + 题型/难度/科目 + 新增的「知识点 Top 10」「章节 Top 10」。
 *
 * 新增两块的契约：Top N 都带 limit=10；章节只统计叶子科目（上级节点不重复计数），
 * 所以列表里每行都要能看出「上级 / 章节」，同名章节不会混在一起。
 */
const OVERVIEW = {total_questions: 7738, total_subjects: 39, total_tags: 953, last_import_time: '2026-11-16T10:00:00'}
const BY_TYPE = [1, 2, 3, 4, 5].map((type, index) => ({
  type, type_name: ['单选题', '多选题', '判断题', '填空题', '简答题'][index],
  count: [1500, 800, 400, 3000, 2038][index], percentage: [19.4, 10.3, 5.2, 38.8, 26.3][index],
}))
const BY_DIFFICULTY = [1, 2, 3, 4, 5].map((difficulty, index) => ({
  difficulty, label: ['容易', '较易', '中等', '较难', '困难'][index], count: [100, 828, 3236, 3211, 463][index],
}))
const BY_SUBJECT = [{subject_id: 1, subject_name: '数学', count: 7738}]
const BY_TAG = [
  {tag_id: 11, tag_name: '知识点:全等三角形的性质', count: 165},
  {tag_id: 12, tag_name: '知识点:角平分线的性质', count: 133},
]
const BY_CHAPTER = [
  {subject_id: 21, subject_name: '全等三角形', parent_name: '八年级', count: 420},
  {subject_id: 22, subject_name: '一元一次方程', parent_name: '七年级', count: 310},
]

test('stats page shows tag and chapter rankings next to the existing charts', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  const context = await browser.newContext({viewport: {width: 1400, height: 1000}})
  const page = await context.newPage()
  page.setDefaultTimeout(8000)
  await page.addInitScript(() => {
    localStorage.setItem('auth_token', 'stats-test')
    localStorage.setItem('auth_user', JSON.stringify({id: 1, username: 'tester', role: 'admin'}))
  })
  const requests = []
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  const reply = (route, data) => route.fulfill({status: 200, contentType: 'application/json',
    body: JSON.stringify({code: 0, msg: 'ok', data})})
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    if (!url.pathname.startsWith('/api/')) return route.continue()
    requests.push(url.pathname + url.search)
    if (url.pathname === '/api/stats/overview') return reply(route, OVERVIEW)
    if (url.pathname === '/api/stats/by-type') return reply(route, BY_TYPE)
    if (url.pathname === '/api/stats/by-difficulty') return reply(route, BY_DIFFICULTY)
    if (url.pathname === '/api/stats/by-subject') return reply(route, BY_SUBJECT)
    if (url.pathname === '/api/stats/by-tag') return reply(route,
      url.searchParams.get('prefix') === '知识点' ? BY_TAG : [...BY_TAG, {tag_id: 90, tag_name: '章:综合与复习', count: 588}])
    if (url.pathname === '/api/stats/by-chapter') return reply(route, BY_CHAPTER)
    return reply(route, [])
  })

  try {
    await page.goto('http://127.0.0.1:' + vite.httpServer.address().port + '/stats')
    await page.locator('[data-testid="tag-rank"] .el-table__row').first().waitFor()

    const cards = await page.locator('.stat-card .number').allInnerTexts()
    assert.deepEqual(cards.slice(0, 3), ['7738', '39', '953'])

    const typeText = await page.locator('.type-dist-table').innerText()
    for (const label of ['单选题', '多选题', '判断题', '填空题', '简答题']) assert.match(typeText, new RegExp(label))

    const tagText = await page.locator('[data-testid="tag-rank"]').innerText()
    assert.match(tagText, /知识点:全等三角形的性质/)
    assert.match(tagText, /165/)
    assert.equal(await page.locator('[data-testid="tag-rank"] .el-table__row').count(), 2)

    const chapterText = await page.locator('[data-testid="chapter-rank"]').innerText()
    assert.match(chapterText, /八年级 \/ 全等三角形/, '章节要带上级学科，避免同名混淆')
    assert.match(chapterText, /七年级 \/ 一元一次方程/)
    assert.match(chapterText, /420/)

    assert.ok(requests.some(url => url === '/api/stats/by-tag?limit=10&prefix=%E7%9F%A5%E8%AF%86%E7%82%B9'),
      '默认只统计「知识点:…」标签，请求要带 prefix（实际：' + requests.filter(u => u.includes('by-tag')).join(' / ') + '）')
    assert.doesNotMatch(tagText, /章:综合与复习/, '章节标签不能混进知识点榜')
    assert.ok(requests.some(url => url === '/api/stats/by-chapter?limit=10'), '章节 Top 要带 limit=10')
    // 切到「全部标签」：重新请求且不再带 prefix，章节标签随之出现
    await page.locator('[data-testid="tag-prefix"]').getByText('全部标签', {exact: true}).click()
    await page.waitForFunction(() => document.querySelector('[data-testid="tag-rank"]')?.innerText.includes('章:综合与复习'))
    assert.ok(requests.some(url => url === '/api/stats/by-tag?limit=10'), '切到全部标签后不再带 prefix')
    assert.deepEqual(errors, [])
  } finally {
    await context.close()
    await browser.close()
    await vite.close()
  }
})