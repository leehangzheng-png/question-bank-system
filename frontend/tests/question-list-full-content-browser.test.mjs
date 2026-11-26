import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'

/**
 * 题库主页要"完整展示题目"：题干不截断、{{img:N}} 原位换成真图、选项标号不重复。
 *
 * 缺陷原样（用户截图）：列表只给前 100 字，页面再截到 60 字 + "..."，
 * 图片占位符 {{img:0}} 被当普通文本摆在题面里，看起来像乱码。
 *
 * 这里钉住四件事：
 *   1) 列表请求必须带 with_detail=true（否则后端只给前 100 字、且不带 images/options）；
 *   2) 题面显示完整题干，没有省略号截断；
 *   3) {{img:N}} 渲染成真图，正文里不再出现 {{img: 原始占位符；
 *   4) 选项自带 "A. " 前缀时只显示一个标号（与导出器同一规则）。
 */
const FIGURE = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAHgAAAA8CAIAAAAiz+n/AAAB7UlEQVR4nO2czWnDQBBG5Y8chQqI6nATriCwBaSmFGBIBW7CdSTklEPIPTmILJJ2Vz/RajSzMw9j1rKw4DF+9mV1+vj8qYz9AcE1DBNNh000EQ/9F89P71TXVcHL66Nf20QTYaKPSEd05o21RAtsE02EiSbCRBMhT7S73P2zICDXshPlOv6vgyEuprU7eL2dK/bImGg3ObwiRluAaDf0eL2du8fEOQxhLdpd7qHl6Jq/a76iXSAubHHomq1uCMpFFSM8ztM1R9EunYsoIpINQVGehnlGICvK03DOCMRFWWhGIDoXKRi6hvRcSEk2CsiFiGSjmFwwTzZKykUKDq5RWC7YJptUtCPJBc9ko7Aos002iowyw4yg1ChzywiKzwWTjEBJLlKQuYaeXBybbKjKxYHJhsJcHJJs6MwFfUbyiJaYC+KMQGeU6TMCtVGeJa9rKI8yWbL/I7rIXOyd7NWiy87FfsleJ1pDLlJsdL1UtKpc7JHsRaIV5iJ7sudFa85FxmTPiLZc5MpIUrRFOW9GTv1b/fhNzN9fb7MfaqT81k276DYSI8sW5VlGUxiO6XifYXhG3bR2t5Ql1E3bt/e3jk102Bf/FTCWEOrqKx002r9hirfgR7uflIHozrX97m0n1DgWbRS7tUIJJrqi4RfcYWW+dcV0IAAAAABJRU5ErkJggg=='
const LONG = '（2023春·长题干）如图，在 Rt△ABC 中，∠C=90°，点 D 从 A 出发沿 AC 运动，速度为每秒 1 个单位；' +
  '同时点 E 从 C 出发沿 CB 运动，速度为每秒 2 个单位．设运动时间为 t 秒，求 △CDE 面积的最大值，并求此时 t 的值．' +
  '【长题干结尾标记】'

const brief = text => text.slice(0, 100)

test('question bank home shows the whole stem and its images', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port
  const lists = []

  const scenario = async (name, run) => t.test(name, async () => {
    const context = await browser.newContext({viewport: {width: 1500, height: 950}})
    const page = await context.newPage()
    page.setDefaultTimeout(8000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'list-test')
      localStorage.setItem('auth_user', JSON.stringify({id: 1, username: 'tester', role: 'admin'}))
    })
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    const reply = (route, data) => route.fulfill({status: 200, contentType: 'application/json',
      body: JSON.stringify({code: 0, msg: 'ok', data})})
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname === '/api/subjects/tree') return reply(route, [])
      if (url.pathname === '/api/tags') return reply(route, [])
      if (url.pathname === '/api/questions/') {
        // 与真实后端同一条规则：只有 with_detail=true 才给完整题干 + 选项 + 图片
        const detail = url.searchParams.get('with_detail') === 'true'
        lists.push(url.search)
        return reply(route, {items: [
          {id: 9001, type: 4, difficulty: 3, answer_status: 'confirmed', tag_names: [],
            content: detail ? LONG + ' {{img:0}}' : brief(LONG + ' {{img:0}}'),
            images: detail ? [FIGURE] : null, options: null},
          {id: 9002, type: 1, difficulty: 3, answer_status: 'confirmed', tag_names: [],
            content: detail ? '若 m、n 是有理数，方程解的情况是（ ）' : '若 m、n 是有理数，方程解的情',
            images: detail ? [] : null,
            options: detail ? ['A. 有至少两个不同的解', 'B. 有无限多个解'] : null},
        ], total: 2, page: 1, page_size: 10})
      }
      return reply(route, [])
    })
    try {
      await run({page, origin})
      assert.deepEqual(errors, [])
    } finally { await context.close() }
  })

  try {
    await scenario('complete stem, real image and single option label', async ({page, origin}) => {
      await page.goto(origin + '/questions')
      const row = page.locator('.el-table__row').filter({hasText: '9001'})
      await row.waitFor()
      const cell = row.locator('.question-content-cell')

      // 1) 请求必须显式索取完整题目
      assert.equal(new URLSearchParams(lists[0]).get('with_detail'), 'true',
        '列表请求必须带 with_detail=true，否则后端只给前 100 字')

      // 2) 题干完整：结尾标记必须出现，且没有被 "..." 截断
      const text = await cell.innerText()
      assert.match(text, /【长题干结尾标记】/, '题干必须完整显示')
      assert.doesNotMatch(text, /\.\.\.$/, '不能截断成省略号')

      // 3) 图片原位显示，正文不再出现原始占位符
      const image = cell.locator('img')
      await image.waitFor()
      assert.equal(await image.getAttribute('src'), FIGURE)
      assert.ok(await image.evaluate(el => el.naturalWidth > 0), '图片必须真的解码出来')
      assert.doesNotMatch(await cell.innerText(), /\{\{img:/, '占位符不能当文本摆出来')

      // 4) 选项标号只出现一次（数据自带 "A. " 前缀时不能再套一层）
      const optionRow = page.locator('.el-table__row').filter({hasText: '9002'}).locator('.question-options-cell')
      await optionRow.waitFor()
      const options = await optionRow.innerText()
      assert.match(options, /A\.\s*有至少两个不同的解/)
      assert.doesNotMatch(options, /A\.\s*A\./, '选项标号重复了：' + options)
    })
  } finally {
    await browser.close()
    await vite.close()
  }
})
