import assert from 'node:assert/strict'
import { openMoreFilters } from './headerActions.mjs'
import { test } from 'node:test'
import { mkdirSync, realpathSync } from 'node:fs'
import path from 'node:path'
import { chromium } from 'playwright'
import { createServer } from 'vite'

test('IMP11 unknown answers and protected practice', async t => {
  const vite = await createServer({ server: { host: '127.0.0.1', port: 0,
    fs: { allow: [process.cwd(), realpathSync('node_modules')] } } })
  await vite.listen()
  const browser = await chromium.launch({ headless: true })
  const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
  const capture = async (page,name) => {
    if (!process.env.ANSWER_STATUS_SCREENSHOTS) return
    mkdirSync(process.env.ANSWER_STATUS_SCREENSHOTS,{recursive:true})
    await page.evaluate(async () => { await Promise.all(document.getAnimations()
      .filter(a => a.effect?.getTiming().iterations !== Infinity).map(a => a.finished.catch(() => {}))) })
    await page.screenshot({path:path.join(process.env.ANSWER_STATUS_SCREENSHOTS,`${name}.png`)})
  }
  const scenario = async (name,run) => t.test(name,async () => {
    const context = await browser.newContext({viewport:{width:1560,height:1040}})
    const page = await context.newPage()
    page.setDefaultTimeout(6000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token','isolated-answer-status')
      localStorage.setItem('auth_user',JSON.stringify({id:1,username:'tester',role:'admin'}))
    })
    const question = {id:11,type:3,subject_id:1,subject_name:'测试科目',difficulty:3,
      content:'历史未知判断题',options:null,answer:null,answer_status:'unknown',answer_review_original:'待定',
      explanation:'',images:[],tags:[],created_at:'2026-01-01',updated_at:'2026-01-02',image_revision:0}
    let intercept = async () => false
    const listing = items => ({items,total:items.length,page:1,page_size:10})
    const reply = (route,data,status=200,msg='ok') => route.fulfill({status,contentType:'application/json',
      body:JSON.stringify({code:status===200?0:status,msg,data})})
    await page.route('**/api/**',async route => {
      const url = new URL(route.request().url())
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (await intercept(route,url)) return
      let data = []
      if (url.pathname === '/api/questions/') data = listing([question])
      else if (url.pathname === '/api/questions/11') data = question
      else if (url.pathname === '/api/subjects/') data = [{id:1,name:'测试科目',sort:0,parent_id:null}]
      else if (url.pathname === '/api/images/drafts') data = {id:'a'.repeat(32),question_id:11,expires_at:'2099-01-01'}
      else if (url.pathname === '/api/practice/sessions') data = listing([])
      else if (url.pathname === '/api/practice/stats') data = {total_sessions:0,total_answers:0,overall_accuracy:0,wrong_count:0}
      await reply(route,data)
    })
    try { await run({page,question,reply,listing,intercept:fn => {intercept=fn}}) }
    finally { await context.close() }
  })
  try {
    await scenario('unknown filter, no false display, explicit manual repair', async ({page,question,reply,listing,intercept}) => {
      let repaired = false, filtered = false, payload
      intercept(async (route,url) => {
        if (url.pathname === '/api/questions/' && url.searchParams.get('answer_status') === 'unknown') {
          filtered = true
          await reply(route,listing(repaired?[]:[question]));return true
        }
        if (url.pathname === '/api/questions/11' && route.request().method() === 'PUT') {
          payload = route.request().postDataJSON();repaired=true
          await reply(route,{...question,answer:false,answer_status:'confirmed'});return true
        }
        return false
      })
      await page.goto(origin+'/questions')
      await openMoreFilters(page)
      await page.getByText('全部状态',{exact:true}).click()
      await page.getByRole('option',{name:'未知（待补全）',exact:true}).click()
      const row = page.locator('.el-table__row').filter({hasText:question.content})
      await row.waitFor()
      assert.ok(filtered)
      await row.click()
      const detail = page.getByRole('dialog',{name:'题目详情',exact:true})
      await detail.getByText('未知（待补全，不参与练习判分）',{exact:true}).waitFor()
      assert.equal(await detail.getByText('错误',{exact:true}).count(),0)
      await capture(page,'unknown-detail')
      await detail.getByRole('button',{name:'编 辑',exact:true}).click()
      const form = page.getByRole('dialog',{name:'编辑题目',exact:true})
      const save = form.getByRole('button',{name:'补全并确认答案',exact:true})
      await save.waitFor()
      await form.getByText('待定',{exact:true}).waitFor()
      assert.equal(await form.locator('.el-radio.is-checked').filter({hasText:/^(对|错)$/}).count(),0)
      await save.click()
      await form.getByText('请选择有效的答案',{exact:true}).waitFor()
      assert.equal(payload,undefined)
      await capture(page,'unknown-repair')
      await form.locator('label.el-radio').filter({hasText:'错'}).click()
      await save.click()
      await form.waitFor({state:'hidden'})
      assert.equal(payload.answer,'错')
      assert.equal(await page.locator('.el-table__row').count(),0)
    })
    await scenario('object historical original remains readable without a fabricated answer',async ({page,question}) => {
      question.type=5
      question.answer_review_original={guess:'保留历史原文'}
      await page.goto(origin+'/questions')
      await page.locator('.el-table__row').getByRole('button',{name:'编辑',exact:true}).click()
      const form=page.getByRole('dialog',{name:'编辑题目',exact:true})
      await form.locator('pre').getByText('"guess": "保留历史原文"',{exact:false}).waitFor()
      assert.equal(await form.getByPlaceholder('输入答案').inputValue(),'')
      assert.ok(!(await form.innerText()).includes('[object Object]'))
      await capture(page,'unknown-object-original')
    })
    for (const allSkipped of [false,true]) await scenario(`practice skips unavailable; empty=${allSkipped}`,async ({page,reply,intercept}) => {
      let nextReads=0
      const progress = {answered_count:0,correct_count:0,total_questions:allSkipped?0:1,accuracy:0,
        is_completed:allSkipped,skipped_count:2}
      intercept(async (route,url) => {
        if (url.pathname === '/api/practice/start') {
          await reply(route,{session:{id:8,mode:'sequential',...progress},current_question:null});return true
        }
        if (url.pathname === '/api/practice/session/8/next') {
          nextReads++
          await reply(route,{completed:allSkipped || nextReads>1,session:{...progress,
            is_completed:allSkipped || nextReads>1,total_questions:nextReads>1?0:progress.total_questions},
            current_question:allSkipped?undefined:{id:12,type:3,content:'后续有效判断题',images:[],options:null}});return true
        }
        if (url.pathname === '/api/practice/session/8/answer') {
          await reply(route,null,400,'该题答案未知或待修复，不能判分；请重新加载下一题');return true
        }
        return false
      })
      await page.goto(origin+'/practice')
      await page.getByRole('button',{name:'开始练习',exact:true}).click()
      await page.getByText('已跳过 2 道答案未知或已不可用的题目，不计入判分。',{exact:true}).waitFor()
      const bar = page.getByRole('progressbar')
      assert.equal(await bar.getAttribute('aria-valuenow'),'0')
      assert.ok(!(await page.locator('body').innerText()).includes('NaN'))
      if (!allSkipped) {
        await page.getByText('0 / 1',{exact:true}).waitFor()
        await page.getByRole('button',{name:'✗ 错误',exact:true}).click()
        await page.getByRole('button',{name:'提交答案',exact:true}).click()
        await page.getByRole('button',{name:'重新加载下一题',exact:true}).click()
      }
      await page.getByRole('heading',{name:'练习完成！',exact:true}).waitFor()
      assert.equal((await page.locator('.result-value').allTextContents()).join(','),'0,0,0,0,0%')
      await capture(page,`practice-empty-${allSkipped}`)
    })
  } finally {await browser.close();await vite.close()}
})