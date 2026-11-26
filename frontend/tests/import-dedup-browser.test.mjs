import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { realpathSync, mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const source = { name: 'dedup.csv', mimeType: 'text/csv', buffer: Buffer.from('content,answer\nquestion,answer') }
const items = [1,2].map(row => ({ token: `row_${row}`, row, type: 5, subject_id: 1, content: `文件题 ${row}`,
  content_full: `文件题 ${row}`, options: null, answer: 'answer', difficulty: 3, explanation: '', image_urls: [],
  uncertain: false, is_duplicate: row === 2, duplicate_of_row: row === 2 ? 1 : null }))
const preview = (scope='global', policy='skip', content) => ({ filename: 'dedup.csv', format: 'csv', source_fingerprint: 'a'.repeat(64),
  total_count: 2, duplicate_count: 1, parse_error_count: 0, parse_errors: [], dedup_scope: scope, duplicate_policy: policy,
  items: content ? items.map(item => ({ ...item, content, content_full: content })) : items })
const reply = (route, data) => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ code: 0, msg: 'ok', data }) })
const until = async fn => { const end=Date.now()+6000; while(!await fn()) { assert.ok(Date.now()<end); await new Promise(r=>setTimeout(r,20)) } }

test('file import dedup settings and reviewed selection stay explicit', async t => {
  const vite = await createServer({ root, server: { host: '127.0.0.1', port: 0,
    fs: { allow: [root, realpathSync(path.join(root,'node_modules'))] } } }); await vite.listen()
  const browser = await chromium.launch({ headless: true })
  const run = (name, action) => t.test(name, async () => {
    const context = await browser.newContext({ viewport: { width: 1500, height: 1000 } })
    const page = await context.newPage(); page.setDefaultTimeout(6000)
    await page.addInitScript(() => {
      localStorage.setItem('auth_token','isolated-imp07')
      localStorage.setItem('auth_user',JSON.stringify({id:1,username:'去重策略验收',role:'admin'}))
    })
    const requests=[], releases=[], errors=[]; let intercept=async()=>false
    page.on('pageerror',error=>errors.push(error.message))
    await page.route('**/api/**',async route=>{
      const url=new URL(route.request().url()); if(!url.pathname.startsWith('/api/')) return route.continue()
      const record={path:url.pathname,params:Object.fromEntries(url.searchParams),body:route.request().postData()}; requests.push(record)
      if(await intercept(route,record))return
      let data=[]
      if(url.pathname==='/api/questions/')data={items:[],total:0,page:1,page_size:10}
      if(url.pathname==='/api/subjects/')data=[{id:1,name:'科目一'},{id:2,name:'科目二'}]
      if(url.pathname==='/api/imports/preview')data=preview(record.params.dedup_scope,record.params.duplicate_policy)
      if(url.pathname==='/api/imports/confirm')data={import_id:1,filename:'dedup.csv',format:'csv',total:2,success:2,fail:0,duplicates_skipped:0}
      await reply(route,data)
    })
    try {
      await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`)
      await page.getByRole('button',{name:'导入',exact:true}).click()
      const dialog=page.getByRole('dialog',{name:'导入题目',exact:true})
      await dialog.getByRole('tab',{name:'文件导入',exact:true}).click()
      const upload=async()=>{await dialog.locator('input[type=file][accept=".xlsx,.csv,.json,.docx"]').setInputFiles(source); await dialog.getByText('文件题 1',{exact:true}).waitFor()}
      const choose=async(label,option)=>{await dialog.locator('label').filter({hasText:label}).locator('.el-select').click(); await page.getByRole('option',{name:option,exact:true}).click()}
      const hold=(route,data)=>{let release;const gate=new Promise(r=>release=r);const done=gate.then(()=>reply(route,data).catch(()=>{}));const fn=async()=>{release();await done};releases.push(fn);return fn}
      await action({page,dialog,upload,choose,requests,hold,intercept:fn=>intercept=fn})
      assert.deepEqual(errors,[])
    } finally {for(const release of releases)await release(); await context.close()}
  })
  try {
    await run('default_skip_leaves_duplicates_unchecked_and_sends_frozen_policy',async({dialog,upload,requests,page})=>{
      await upload()
      assert.equal(await dialog.getByRole('checkbox',{name:'选择第 1 行',exact:true}).isChecked(),true)
      assert.equal(await dialog.getByRole('checkbox',{name:'选择第 2 行',exact:true}).isChecked(),false)
      await dialog.getByText('文件内重复（第1行）',{exact:true}).waitFor()
      if(process.env.IMP07_SCREENSHOTS){mkdirSync(process.env.IMP07_SCREENSHOTS,{recursive:true});await page.screenshot({path:path.join(process.env.IMP07_SCREENSHOTS,'dedup-preview.png')})}
      await dialog.getByRole('button',{name:'确认导入',exact:true}).click()
      await until(()=>requests.some(r=>r.path==='/api/imports/confirm'))
      const body=requests.findLast(r=>r.path==='/api/imports/confirm').body
      assert.match(body,/name="selected_tokens"\r\n\r\n\["row_1"\]/)
      assert.match(body,/name="dedup_scope"\r\n\r\nglobal/)
      assert.match(body,/name="duplicate_policy"\r\n\r\nskip/)
    })
    await run('subject_keep_preview_and_confirmation_use_same_settings',async({dialog,upload,choose,requests})=>{
      await choose('导入科目','科目一');await choose('去重范围','仅同科目');await choose('重复题处理','保留所选重复题')
      await upload()
      assert.equal(await dialog.getByRole('checkbox',{name:'选择第 2 行',exact:true}).isChecked(),true)
      const params=requests.findLast(r=>r.path==='/api/imports/preview').params
      assert.equal(params.subject_id,'1');assert.equal(params.dedup_scope,'subject');assert.equal(params.duplicate_policy,'keep')
      await dialog.getByRole('button',{name:'确认导入',exact:true}).click();await until(()=>requests.some(r=>r.path==='/api/imports/confirm'))
      const body=requests.findLast(r=>r.path==='/api/imports/confirm').body
      assert.match(body,/name="selected_tokens"\r\n\r\n\["row_1","row_2"\]/)
      assert.match(body,/name="duplicate_policy"\r\n\r\nkeep/)
    })
    await run('policy_and_subject_changes_require_fresh_preview',async({dialog,upload,choose,requests})=>{
      await choose('导入科目','科目一');await choose('去重范围','仅同科目');await upload()
      await choose('导入科目','科目二')
      assert.equal(await dialog.getByRole('button',{name:'确认导入',exact:true}).count(),0)
      await dialog.getByRole('button',{name:'重新预览原文件',exact:true}).click();await dialog.getByText('文件题 1',{exact:true}).waitFor()
      assert.equal(requests.findLast(r=>r.path==='/api/imports/preview').params.subject_id,'2')
      await choose('重复题处理','保留所选重复题')
      assert.equal(await dialog.getByRole('button',{name:'确认导入',exact:true}).count(),0)
      assert.equal(requests.filter(r=>r.path==='/api/imports/confirm').length,0)
    })
    await run('old_preview_cannot_replace_changed_policy',async({dialog,choose,requests,intercept,hold})=>{
      let release, first=true
      intercept(async(route,record)=>{if(record.path!=='/api/imports/preview')return false
        if(first){first=false;release=hold(route,preview('global','skip','旧策略结果'))}
        else await reply(route,preview('global','keep','新策略结果'));return true})
      await dialog.locator('input[type=file][accept=".xlsx,.csv,.json,.docx"]').setInputFiles(source);await until(()=>release)
      await choose('重复题处理','保留所选重复题')
      await dialog.getByRole('button',{name:'重新预览原文件',exact:true}).click();await dialog.getByText('新策略结果',{exact:true}).first().waitFor()
      await release();assert.equal(await dialog.getByText('旧策略结果',{exact:true}).count(),0)
      assert.equal(requests.findLast(r=>r.path==='/api/imports/preview').params.duplicate_policy,'keep')
    })
  } finally {await browser.close();await vite.close()}
})
