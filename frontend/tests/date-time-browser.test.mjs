import assert from 'node:assert/strict'
import { test } from 'node:test'
import { realpathSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'vite'

/**
 * 时间显示：后端给的是「不带时区的 UTC」，页面必须按 UTC 解析再转本地。
 *
 * 缺陷原样：合并记录里 23:56 的合并显示成 15:56（直接 slice 了 ISO 串）；
 * 试卷更新时间、练习开始时间同样早 8 小时。这里钉住四条规则。
 */
test('backend UTC timestamps are converted to local time', async t => {
  const vite = await createServer({server: {host: '127.0.0.1', port: 0,
    fs: {allow: [process.cwd(), realpathSync('node_modules')]}}})
  await vite.listen()
  const browser = await chromium.launch({headless: true})
  // 固定时区：runner 默认是 UTC，而 UTC 下"按本地解析"和"按 UTC 解析"得到同一个
  // 字符串，下面那条 notEqual 必然假红。断言的是换算规则，不该由 runner 时区决定。
  const context = await browser.newContext({timezoneId: 'Asia/Shanghai'})
  const page = await context.newPage()
  try {
    await page.goto('http://127.0.0.1:' + vite.httpServer.address().port + '/login')
    const result = await page.evaluate(async () => {
      const { formatDateTime } = await import('/src/utils/dateTime.ts')
      const naive = '2026-11-16T15:56:00'
      return {
        naive,
        fromNaive: formatDateTime(naive),
        expectedNaive: new Date(naive + 'Z').toLocaleString(),
        wrongLocal: new Date(naive).toLocaleString(),
        withZ: formatDateTime('2026-11-16T15:56:00Z'),
        withOffset: formatDateTime('2026-11-16T23:56:00+08:00'),
        empty: formatDateTime(''),
        missing: formatDateTime(null),
        garbage: formatDateTime('not-a-date'),
      }
    })
    assert.notEqual(result.fromNaive, result.wrongLocal, '不能按本地时间解析（会早 8 小时）')
    assert.equal(result.fromNaive, result.expectedNaive, '不带时区的串要当 UTC 处理')
    assert.equal(result.withZ, result.expectedNaive, '已带 Z 的不要再补')
    assert.equal(result.withOffset, result.expectedNaive, '带 +08:00 的按偏移换算')
    assert.equal(result.empty, '')
    assert.equal(result.missing, '')
    assert.equal(result.garbage, 'not-a-date', '解析不了就原样返回，别显示 Invalid Date')
  } finally {
    await context.close()
    await browser.close()
    await vite.close()
  }
})
