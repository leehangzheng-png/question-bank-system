import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'

/**
 * 组卷工作台：左题库（完整题面）/ 中 A4 / 右可拉伸结构栏。
 *
 * 缺陷原样：组卷是一个 900px 弹窗里两张表，题干截断 50 字，没有任何成卷预览，
 * 配分只能逐题点。这里钉住重做后的四条关键行为：
 *   1) 题库卡片完整显示题干（不截断）；
 *   2) 加入题目后结构栏自动收起，A4 得到更多宽度；关掉开关则不再收起；
 *   3) 同一道题不能重复加入（标「已在卷中」，点击定位到已有条目）；
 *   4) 「统一 N 分」一次改齐该大题分值，页脚总分同步；
 *   5) 题多到装不下时，成卷预览会真的分成多页。
 */
const LONG = '如图，在 Rt△ABC 中，∠C=90°，AC=6，BC=8．点 D 从 A 出发沿 AC 向 C 运动，速度为每秒 1 个单位；同时点 E 从 C 出发沿 CB 向 B 运动，速度为每秒 2 个单位．设运动时间为 t 秒，求 △CDE 面积的最大值，并求此时 t 的值．'
// 题干里的 {{img:N}} 要真的换成图，而不是一条「含图」占位条
const FIGURE = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAHgAAAA8CAIAAAAiz+n/AAAB7UlEQVR4nO2czWnDQBBG5Y8chQqI6nATriCwBaSmFGBIBW7CdSTklEPIPTmILJJ2Vz/RajSzMw9j1rKw4DF+9mV1+vj8qYz9AcE1DBNNh000EQ/9F89P71TXVcHL66Nf20QTYaKPSEd05o21RAtsE02EiSbCRBMhT7S73P2zICDXshPlOv6vgyEuprU7eL2dK/bImGg3ObwiRluAaDf0eL2du8fEOQxhLdpd7qHl6Jq/a76iXSAubHHomq1uCMpFFSM8ztM1R9EunYsoIpINQVGehnlGICvK03DOCMRFWWhGIDoXKRi6hvRcSEk2CsiFiGSjmFwwTzZKykUKDq5RWC7YJptUtCPJBc9ko7Aos002iowyw4yg1ChzywiKzwWTjEBJLlKQuYaeXBybbKjKxYHJhsJcHJJs6MwFfUbyiJaYC+KMQGeU6TMCtVGeJa9rKI8yWbL/I7rIXOyd7NWiy87FfsleJ1pDLlJsdL1UtKpc7JHsRaIV5iJ7sudFa85FxmTPiLZc5MpIUrRFOW9GTv1b/fhNzN9fb7MfaqT81k276DYSI8sW5VlGUxiO6XifYXhG3bR2t5Ql1E3bt/e3jk102Bf/FTCWEOrqKx002r9hirfgR7uflIHozrX97m0n1DgWbRS7tUIJJrqi4RfcYWW+dcV0IAAAAABJRU5ErkJggg=='

// 800x400 的占位图：尺寸算错（测量高估/低估）只有大图才会暴露
const FIGURE_BIG = 'data:image/svg+xml;utf8,' + encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="400"><rect width="800" height="400" fill="#eef"/></svg>')

const paper = id => ({
  id, title: '分组测试卷', description: '', version: 4, question_count: 2, total_score: 8,
  time_limit_minutes: 60, created_at: '2026-01-01', updated_at: '2026-01-01',
  questions: [
    { qid: 1, id: 1, score: 3, content: '第一道选择题', type: 1, options: ['$\\pm 1$', 'B. 2'], images: [] },
    { qid: 3, id: 3, score: 5, content: '第一道判断题', type: 3, options: null, images: [] },
  ],
})

// 专门用来量分页的试卷：5 道题，每题一张 800x400 的大图
const bigPaper = () => ({
  id: 13, title: '大图分页测试卷', description: '', version: 1, question_count: 5, total_score: 20,
  time_limit_minutes: 60, created_at: '2026-01-01', updated_at: '2026-01-01',
  questions: Array.from({length: 5}, (_, i) => ({
    qid: 4, id: 4, score: 4, type: 5,
    content: '第 ' + (i + 1) + ' 道解答题（附图 {{img:0}}）：请写出完整解题过程。',
    options: null, images: [FIGURE_BIG],
  })),
})

const listing = [
  { id: 1, type: 1, difficulty: 3, content: '第一道选择题 $\\frac{a}{b}$', options: ['选项甲', '选项乙'], subject_name: '测试科目', answer_status: 'confirmed' },
  { id: 2, type: 4, difficulty: 2, content: LONG, subject_name: '测试科目', answer_status: 'confirmed' },
  { id: 3, type: 3, difficulty: 1, content: '第一道判断题', subject_name: '测试科目', answer_status: 'confirmed' },
  { id: 4, type: 5, difficulty: 5, content: '第二道解答题（附图 {{img:0}}）', images: [FIGURE],
    subject_name: '测试科目', answer_status: 'confirmed' },
  ...Array.from({length: 8}, (_, i) => ({ id: 20 + i, type: 5, difficulty: 4,
    content: '长题 ' + (i + 1) + '：' + LONG, subject_name: '测试科目', answer_status: 'confirmed' })),
]

test('paper compose workbench', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  const origin = 'http://127.0.0.1:' + vite.httpServer.address().port

  const scenario = async (name, run) => t.test(name, async () => {
    const context = await browser.newContext({viewport: {width: 1500, height: 1000}})
    const page = await context.newPage()
    page.setDefaultTimeout(6000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token', 'compose-test')
      localStorage.setItem('auth_user', JSON.stringify({id: 1, username: 'tester', role: 'admin'}))
    })
    let subjectFilter = null
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    const reply = (route, data) => route.fulfill({status: 200, contentType: 'application/json',
      body: JSON.stringify({code: 0, msg: 'ok', data})})
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (/^\/api\/papers\/\d+$/.test(url.pathname)) {
        const id = Number(url.pathname.split('/').pop())
        return reply(route, id === 13 ? bigPaper() : paper(id))
      }
      if (url.pathname === '/api/subjects/tree') return reply(route, [{
        id: 5, name: '数学', parent_id: null, sort: 0, question_count: 4, children: [
          {id: 6, name: '七年级', parent_id: 5, sort: 0, question_count: 1, children: [
            {id: 12, name: '1 有理数', parent_id: 6, sort: 1, question_count: 1, children: []}]},
          {id: 8, name: '八年级', parent_id: 5, sort: 1, question_count: 1, children: []}]}])
      if (url.pathname === '/api/questions/') {
        subjectFilter = url.searchParams.get('subject_id')
        const items = subjectFilter === '12' ? listing.filter(q => q.id === 2) : listing
        return reply(route, {items, total: items.length, page: 1, page_size: 50})
      }
      const detail = url.pathname.match(/^\/api\/questions\/(\d+)$/)
      if (detail) {
        const found = listing.find(q => q.id === Number(detail[1]))
        return reply(route, {...found, options: found.id === 1 ? ['A. 1', 'B. 2'] : null, images: found.images || [], answer: 'A'})
      }
      return reply(route, [])
    })
    const enter = async () => {
      await page.goto(origin + '/papers/12/edit')
      await page.locator('.rail').waitFor()
      await page.locator('.qcard').first().waitFor()
    }
    try {
      await run({page, enter, subjectFilter: () => subjectFilter})
      assert.deepEqual(errors, [])
    } finally { await context.close() }
  })

  try {
    await scenario('the pool shows the whole stem instead of a truncated fragment', async ({page, enter}) => {
      await enter()
      const longCard = page.locator('.qcard[data-qid="2"]')
      await longCard.waitFor()
      const text = await longCard.locator('.qstem').innerText()
      assert.equal(text, LONG, '题干必须完整，不能截断成片段')
      // 选项也要看得见（组卷要靠它判断这道题能不能用）
      const optionCard = page.locator('.qcard[data-qid="1"]')
      await optionCard.locator('.qopts').waitFor()
      assert.match(await optionCard.locator('.qopts').innerText(), /A\.\s*选项甲/)
      // 含图题直接把原图显示在题面原位，而不是一条「含图」占位条
      const figure = page.locator('.qcard[data-qid="4"] img')
      await figure.waitFor()
      assert.equal(await figure.getAttribute('src'), FIGURE)
      assert.doesNotMatch(await page.locator('.qcard[data-qid="4"]').innerText(), /含图|\[图0\]/)
      // 点图是看大图，不是把题加进卷子（卡片本身可点）
      await figure.click()
      await page.locator('.el-image-viewer__wrapper').waitFor()
      assert.match(await page.locator('.compose-bar').innerText(), /题数\s*2/, '点图不该误选题目')
      await page.keyboard.press('Escape')
      await page.locator('.el-image-viewer__wrapper').waitFor({ state: 'detached' })
    })

    await scenario('adding a question returns the rail to the preview tab',
      async ({page, enter}) => {
        await enter()
        // 先停在「结构」页签：加入后应自动切回「预览」，让人立刻看到卷面变化
        await page.getByTestId('tab-struct').click()
        await page.locator('.rail .item').first().waitFor()
        await page.locator('.qcard').filter({hasText: '第二道解答题'}).getByTestId('pick').click()
        await page.waitForFunction(() => {
          const preview = document.querySelector('.preview-body')
          return preview && preview.getClientRects().length > 0
        })
        assert.equal(await page.locator('.rail .item').count(), 0, '切回预览后结构列表不该还渲染在页签外')
        assert.match(await page.locator('.compose-bar').innerText(), /题数\s*3/)
      })
    await scenario('the same question cannot be added twice', async ({page, enter}) => {
      await enter()
      const card = page.locator('.qcard').filter({hasText: '第二道解答题'})
      await card.getByTestId('pick').click()
      // 加题后页签会自动回到预览：先等"题数 3"确认这次加入真的生效，
      // 再切结构页签——否则可能点在"正在切页签"的空档上，rail 永远不出现第 3 条。
      await page.waitForFunction(() => /题数\s*3/.test(document.querySelector('.compose-bar')?.innerText || ''))
      await page.getByTestId('tab-struct').click()
      await page.waitForFunction(() => document.querySelectorAll('.rail .item').length === 3)
      assert.match(await card.innerText(), /已在卷中/)
      assert.equal(await card.getByTestId('pick').count(), 0)
      assert.equal(await card.getByTestId('unpick').count(), 1, '已选题必须给出「取消」入口')
      // 已是卷中题：点击应定位到已有条目，而不是再加一份
      await card.click()
      await page.waitForTimeout(100)
      assert.equal(await page.locator('.rail .item').count(), 3)
      assert.equal(await page.locator('.rail .item.sel').count(), 1)
    })
    await scenario('A4 预览的图片大小可选小/中/大，并与导出请求一致', async ({page, enter}) => {
      const scaleRequests = []
      await page.route('**/api/papers/*/export', async route => {
        scaleRequests.push(route.request().postDataJSON())
        return route.fulfill({status: 200, contentType: 'application/pdf', body: 'PDF'})
      })
      await enter()
      await page.locator('.qcard').filter({hasText: '第二道解答题'}).getByTestId('pick').click()
      const image = page.locator('.sheet .inline-field-image img').first()
      await image.waitFor()
      // 纸面 794×1123、内边距 56/62 -> 版心 670×1011；三档与后端纸面比例一一对应
      const limits = () => image.evaluate(el => {
        const style = getComputedStyle(el)
        return style.maxHeight + ' x ' + style.maxWidth
      })
      assert.equal(await limits(), '202px x 536px', '默认中档：高 20% / 宽 80%')

      const pickScale = async label => {
        await page.getByTestId('image-scale').click()
        await page.locator('.el-select-dropdown__item').filter({hasText: label}).first().click()
      }
      await pickScale('小')
      await page.waitForFunction(() => {
        const img = document.querySelector('.sheet .inline-field-image img')
        return img && getComputedStyle(img).maxHeight === '121px'
      })
      assert.equal(await limits(), '121px x 402px', '小档：高 12% / 宽 60%')
      await pickScale('大')
      await page.waitForFunction(() => {
        const img = document.querySelector('.sheet .inline-field-image img')
        return img && getComputedStyle(img).maxHeight === '283px'
      })
      assert.equal(await limits(), '283px x 603px', '大档：高 28% / 宽 90%')

      // 导出请求要带上当前档位，导出的 PDF 才会与预览一致
      await page.locator('.compose-bar').getByRole('button', {name: '导出'}).click()
      await page.locator('[data-testid="export-image-scale"]').waitFor()
      await page.locator('.el-dialog__footer button.el-button--primary').click()
      const deadline = Date.now() + 5000
      while (scaleRequests.length === 0 && Date.now() < deadline) await page.waitForTimeout(50)
      assert.equal(scaleRequests.length, 1, '应发出一次导出请求；当前地址 ' + page.url())
      assert.equal(scaleRequests[0].image_scale, 'large', '导出请求必须带上当前图片大小')
    })

    await scenario('预览里每题都留出与 PDF 同口径的答题空间', async ({page, enter}) => {
      await enter()
      // 试卷 12 自带两道题（选择题 + 判断题），预览里应已经排好
      const questions = page.locator('.sheet .pb-question')
      await questions.first().waitFor()
      const count = await questions.count()
      assert.ok(count >= 2, '预览应至少有 2 道题，实际 ' + count)
      // 选择题/判断题 8mm ≈ 26px；每道题后面都要有一条 60% 分隔线
      for (let i = 0; i < count; i += 1) {
        const box = questions.nth(i)
        const padding = await box.evaluate(el => getComputedStyle(el.querySelector('.pb-answer-short, .pb-answer-tall')).paddingBottom)
        assert.match(padding, /^(26|53)px$/, '答题空间应为 26px（8mm）或 53px（15mm），实际 ' + padding)
        assert.equal(await box.locator('.pb-rule').count(), 1, '每题后面要有分隔线')
      }
    })

    await scenario('预览里的选项公式也交给 KaTeX，不露出原文', async ({page, enter}) => {
      await enter()
      const option = page.locator('.sheet .pb-opt').first()
      await option.waitFor()
      // KaTeX 把可见字形放在 .katex-html（aria-hidden），MathML 与 annotation 里是源码
      const visible = await option.evaluate(el => el.querySelector('.katex-html')?.textContent ?? '')
      assert.match(visible, /±/, '选项应渲染成 ±1，实际 ' + JSON.stringify(visible))
      assert.doesNotMatch(visible, /\$/, '可见文本里不能残留 $ 定界符：' + JSON.stringify(visible))
      assert.doesNotMatch(visible, /pm/, '可见文本里不能残留 \\pm 原文：' + JSON.stringify(visible))
    })

    await scenario('删题再加题后预览不留空页', async ({page, enter}) => {
      await enter()
      await page.waitForFunction(() => document.querySelectorAll('.sheet .pb-question').length === 2)
      await page.locator('.qcard').filter({hasText: '第一道判断题'}).getByTestId('unpick').click()
      await page.waitForFunction(() => document.querySelectorAll('.sheet .pb-question').length === 1)
      await page.locator('.qcard').filter({hasText: '第二道解答题'}).getByTestId('pick').click()
      await page.waitForFunction(() => document.querySelectorAll('.sheet .pb-question').length === 2)
      const sheets = page.locator('.sheet')
      const count = await sheets.count()
      await page.waitForFunction(
        n => new RegExp('共\\s*' + n + '\\s*页').test(document.querySelector('.preview-bar')?.innerText || ''),
        count,
      )
      for (let i = 0; i < count; i += 1) {
        const filled = await sheets.nth(i).locator('.pb-question, .pb-section, .pb-title').count()
        assert.ok(filled > 0, '第 ' + (i + 1) + ' 页是空页')
      }
    })

    await scenario('测量容器的图片上限与纸面一致', async ({page, enter}) => {
      await enter()
      await page.locator('.qcard').filter({hasText: '第二道解答题'}).getByTestId('pick').click()
      await page.waitForFunction(() => document.querySelector('.sheet .inline-field-image img')
        && document.querySelector('.measure-host .inline-field-image img'))
      const limits = await page.evaluate(() => {
        const pick = selector => {
          const el = document.querySelector(selector)
          if (!el) return 'missing'
          const style = getComputedStyle(el)
          return style.maxHeight + ' x ' + style.maxWidth
        }
        return {
          sheet: pick('.sheet .inline-field-image img'),
          measure: pick('.measure-host .inline-field-image img'),
        }
      })
      assert.match(String(limits.sheet), /^202px/, '纸面一侧应取中档上限 202px：' + JSON.stringify(limits))
      assert.equal(limits.measure, limits.sheet, '测量容器必须与纸面同口径：' + JSON.stringify(limits))
    })

    await scenario('大图也不再让预览在页尾留下大片空白', async ({page}) => {
      // 用专门的 5 道大图题试卷：尺寸算错时这里会出现 <60% 的页
      await page.goto(origin + '/papers/13/edit')
      await page.waitForFunction(() => document.querySelectorAll('.sheet .pb-question').length === 5)
      await page.waitForTimeout(300)
      const fills = await page.evaluate(() => Array.from(document.querySelectorAll('.sheet')).map(sheet => {
        const box = sheet.getBoundingClientRect()
        const blocks = Array.from(sheet.querySelectorAll('.pb')).map(el => el.getBoundingClientRect().bottom)
        const bottom = blocks.length ? Math.max(...blocks) : box.top
        return Number(((bottom - box.top) / box.height).toFixed(3))
      }))
      const middle = fills.slice(0, -1)
      for (const fill of middle) assert.ok(fill >= 0.6, '非末页填充率不应低于 60%，实际 ' + JSON.stringify(fills))
    })

    await scenario('预览优先显示后端按导出器排版出的分页图', async ({page, enter}) => {
      // 1x1 透明 PNG：只验证前端把 pages 逐页渲染出来，不关心像素内容
      const tiny = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
      await page.route('**/api/papers/preview-pages', async route => {
        if (route.request().method() !== 'POST') return route.fallback()
        return route.fulfill({status: 200, contentType: 'application/json',
          body: JSON.stringify({code: 0, msg: 'ok', data: {page_count: 2, width: 714, height: 1010, pages: [tiny, tiny]}})})
      })
      await enter()
      await page.locator('.sheet .sheet-page').first().waitFor()
      assert.equal(await page.locator('.sheet .sheet-page').count(), 2, '两页都要渲染出来')
      assert.equal(await page.locator('.sheet .pb-question').count(), 0, '显示服务端分页图时不再叠加 DOM 分页')
      assert.match(await page.locator('.preview-bar').innerText(), /共\s*2\s*页/)
    })

    await scenario('选择/取消按钮贴在题目卡片的右下角', async ({page, enter}) => {
      await enter()
      // 按钮跟着视线走：判断题面内容有多长，动作都在右下角同一处
      const measure = async (qid, testid) => {
        const card = page.locator('.qcard[data-qid="' + qid + '"]')
        const button = card.getByTestId(testid)
        const cardBox = await card.boundingBox()
        const btnBox = await button.boundingBox()
        return {right: Math.round(cardBox.x + cardBox.width - (btnBox.x + btnBox.width)),
          bottom: Math.round(cardBox.y + cardBox.height - (btnBox.y + btnBox.height))}
      }
      const pick = await measure(2, 'pick')
      assert.ok(pick.right <= 24 && pick.bottom <= 24, '「选择」应在右下角，实际留白 ' + JSON.stringify(pick))
      const unpick = await measure(1, 'unpick')
      assert.ok(unpick.right <= 24 && unpick.bottom <= 24, '「取消」应在右下角，实际留白 ' + JSON.stringify(unpick))
    })
    await scenario('统一配分 rewrites the whole section and the footer follows', async ({page, enter}) => {
      await enter()
      await page.getByTestId('tab-struct').click()
      // 判断题初始 5 分；点「统一 2 分」后应为 2 分，总分 8 → 5
      await page.locator('.sec').filter({hasText: '判断题'}).locator('.bulk').click()
      await page.waitForTimeout(150)
      const judgeInput = page.locator('.sec').filter({hasText: '判断题'}).locator('.item input.sc')
      assert.equal(await judgeInput.inputValue(), '2')
      assert.match(await page.locator('.compose-bar').innerText(), /总分\s*5/)
    })

    await scenario('a long paper is split into real pages', async ({page, enter}) => {
      await enter()
      // 一页装不下时预览必须真的翻页，而不是把内容挤出纸外
      for (let i = 0; i < 8; i++) {
        const add = page.locator('.qcard[data-qid="' + (20 + i) + '"]')
          .getByTestId('pick')
        if (await add.count()) await add.click()
        await page.waitForTimeout(60)
      }
      await page.waitForFunction(() => document.querySelectorAll('.sheet').length >= 2)
      const sheets = await page.locator('.sheet').count()
      assert.ok(sheets >= 2, '长卷必须分成多页，实际 ' + sheets)
      assert.match(await page.locator('.pfoot').last().innerText(), new RegExp('第 ' + sheets + ' 页'))
      // 分页不能丢题：每道题都应出现在某一页上
      // 只数可见纸面：隐藏的测量容器里同样渲染了全部块
      const rendered = await page.locator('.paperwrap .pb-question').count()
      assert.equal(rendered, 2 + 8, '分页后题目数应等于加入的题数，实际 ' + rendered + '，页数 ' + sheets)
    })
    await scenario('dragging inside the structure tab reorders the section', async ({page, enter}) => {
      await enter()
      // 两道同属「解答题」的题，才有意义在同一大题内拖动
      for (const id of [20, 21]) {
        await page.locator('.qcard[data-qid="' + id + '"]').getByTestId('pick').click()
        await page.waitForTimeout(150)
      }
      await page.getByTestId('tab-struct').click()
      const section = page.locator('.sec').filter({ hasText: '解答题' })
      await section.locator('.item').first().waitFor()
      const before = await section.locator('.item .tx').allInnerTexts()
      assert.ok(before.length >= 2)
      await section.locator('.item').nth(0).dragTo(section.locator('.item').nth(1))
      await page.waitForFunction(first => {
        const sections = [...document.querySelectorAll('.sec')]
        const target = sections.find(node => node.innerText.includes('解答题'))
        const texts = [...target.querySelectorAll('.item .tx')].map(node => node.innerText.trim())
        return texts[0] !== first
      }, before[0].trim())
      const after = await section.locator('.item .tx').allInnerTexts()
      assert.equal(after[0].trim(), before[1].trim(), '拖拽后顺序应交换')
    })
    await scenario('switching tabs keeps the A4 fitted instead of overflowing', async ({page, enter}) => {
      await enter()
      await page.getByTestId('tab-struct').click()
      await page.getByTestId('tab-preview').click()
      await page.waitForTimeout(350)
      const metrics = await page.evaluate(() => {
        const body = document.querySelector('.preview-body')
        const sheet = document.querySelector('.preview-body .sheet')
        return { body: body.clientWidth, sheet: sheet.getBoundingClientRect().width, zoom: sheet.style.zoom }
      })
      // 预览容器在切页签时会被销毁重建，观察器必须重新绑定；否则宽度读到 0、缩放回落到 100%
      assert.ok(metrics.sheet <= metrics.body + 1, '卷面溢出容器：' + JSON.stringify(metrics))
      assert.ok(Number(metrics.zoom) < 1, '窄栏里不该用 100% 缩放：' + JSON.stringify(metrics))
    })
    await scenario('收起后的「组卷」条是一个看得出的按钮，悬停有反馈、点击能展开',
      async ({page, enter}) => {
        await enter()
        const collapse = page.getByTestId('collapse-rail')
        assert.match(await collapse.innerText(), /收起/, '收起按钮必须有文字，不能只剩一个箭头')
        await collapse.click()
        const strip = page.getByTestId('expand-rail')
        await strip.waitFor()
        // 形态：真正的按钮 + 明确的「展开」字样，而不是一段看起来像标签的竖排文字
        assert.equal(await strip.evaluate(el => el.tagName), 'BUTTON')
        assert.match(await strip.innerText(), /组卷/)
        assert.match(await strip.innerText(), /展开/)
        // 按钮形态：静止时就有可见的边框，不是一个透明 div
        const inner = strip.locator('.rail-strip-inner')
        const border = await inner.evaluate(el => getComputedStyle(el).borderTopWidth + ' ' + getComputedStyle(el).borderTopColor)
        assert.match(border, /^[1-9]/, '静止态应有可见边框，实际 ' + border)
        // 触碰反馈：悬停时边框必须变成主题色
        const before = await inner.evaluate(el => getComputedStyle(el).borderTopColor)
        await strip.hover()
        await page.waitForTimeout(260)
        const after = await inner.evaluate(el => getComputedStyle(el).borderTopColor)
        assert.notEqual(after, before, '悬停应给出可见反馈：' + before + ' → ' + after)
        await strip.click()
        await page.locator('.preview-body').waitFor()
        assert.equal(await page.getByTestId('expand-rail').count(), 0, '点一下就该展开')
      })
    await scenario('the category tree filters this page and leaves the bank filter alone',
      async ({page, enter, subjectFilter}) => {
        await enter()
        await page.locator('.tree-pane').getByText('七年级').first().click()
        await page.locator('.tree-pane').getByText('1 有理数').first().click()
        await page.waitForFunction(() => document.querySelectorAll('.qcard').length === 1)
        assert.equal(subjectFilter(), '12', '点章后请求必须带 subject_id')
        // 回到题库主页：筛选应仍是「全部题目」，说明组卷页用的是页内独立状态
        await page.goto(origin + '/questions')
        await page.locator('.subject-tree').waitFor()
        assert.match(await page.locator('.tree-link.active').innerText(), /全部题目/)
      })
    await scenario('取消按钮把题从卷里撤回，题干按同一套公式渲染', async ({page, enter}) => {
      await enter()
      // 卷里预置了 qid 1、3；公式题就是 qid 1，选题/撤题用未入卷的 qid 2
      const mathCard = page.locator('.qcard[data-qid="1"]')
      const stem = mathCard.locator('.qstem')
      assert.doesNotMatch(await stem.innerText(), /\$/, '题干不能显示 $ 源码')
      assert.ok(await stem.locator('.katex').count() > 0, '题干必须渲染公式')
      assert.equal(await mathCard.getByTestId('unpick').count(), 1, '卷内题应直接给出「取消」')

      const card = page.locator('.qcard[data-qid="2"]')
      await card.getByTestId('pick').click()
      await page.waitForTimeout(300)
      assert.match(await card.innerText(), /已在卷中 · 第 3 题/)
      assert.equal(await card.getByTestId('unpick').count(), 1)

      await card.getByTestId('unpick').click()
      await page.waitForTimeout(300)
      assert.equal(await card.getByTestId('unpick').count(), 0, '取消后不该还留着取消按钮')
      assert.equal(await card.getByTestId('pick').count(), 1, '取消后应回到「选择」')
      assert.match(await page.locator('.compose-bar').innerText(), /题数\s*2/, '取消后题数应回到预置的两道')
      assert.doesNotMatch(await card.innerText(), /已在卷中/)
    })
  } finally {
    await browser.close()
    await vite.close()
  }
})