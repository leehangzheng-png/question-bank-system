import assert from 'node:assert/strict'
import {test} from 'node:test'
import path from 'node:path'
import {realpathSync,mkdirSync,readFileSync} from 'node:fs'
import {fileURLToPath} from 'node:url'
import {chromium} from 'playwright'
import {createServer} from 'vite'
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..')
const ok=(r,d)=>r.fulfill({contentType:'application/json',body:JSON.stringify({code:0,msg:'ok',data:d})})
const waitUntil=async(check,ms=15000)=>{const end=Date.now()+ms;while(!check()){if(Date.now()>end)throw new Error('condition not met before deadline');await new Promise(r=>setTimeout(r,25))}}

for(const loseResponse of [false,true])test(`human document review persists edits and imports reviewed subset${loseResponse?' with lost confirmation response':''}`,async()=>{
 const plugins=process.env.REVIEW_BASELINE ? [{name:'review-baseline',enforce:'pre',load(id){if(id.replaceAll('\\','/').endsWith('/src/components/ImportDialog.vue'))return readFileSync(process.env.REVIEW_BASELINE,'utf8')}}] : []
 const vite=await createServer({root,plugins,server:{host:'127.0.0.1',port:0,fs:{allow:[root,realpathSync(path.join(root,'node_modules'))]}}})
 await vite.listen();const browser=await chromium.launch({headless:true});const context=await browser.newContext({viewport:{width:1500,height:1100}})
 const page=await context.newPage();page.setDefaultTimeout(9000)
 const sid='9'.repeat(32),url=`/uploads/smart_doc/${sid}/img_0.png`
 let state={session_id:sid,version:1,status:'ready',expires_at:'2026-10-20T12:00:00Z',image_urls:[url],image_count:1,remaining:2,reviewed:0,batches:{},questions:[1,2].map(index=>({
  index,type:1,type_name:'单选题',difficulty:3,content:`第${index}题`,content_full:`第${index}题 {{img:0}}`,options:['A. 甲','B. 乙','C. 丙'],
  answer:'',explanation:'',uncertain:true,image_urls:[url],answer_status:'missing',imported:false}))}
 let aiCalls=0,deletes=0,confirms=[]
 await page.addInitScript(()=>{localStorage.setItem('auth_token','fixture');localStorage.setItem('auth_user',JSON.stringify({id:1,role:'admin',username:'review'}))})
 await page.route('**/uploads/**',r=>r.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"><rect width="160" height="90" fill="#4f46e5"/></svg>'}))
 await page.route('**/api/**',async r=>{
  const name=new URL(r.request().url()).pathname,method=r.request().method();let data=[]
  if(!name.startsWith('/api/'))return r.continue()
  if(name==='/api/questions/')data={items:[],total:0,page:1,page_size:20}
  if(name==='/api/imports/smart-doc'){aiCalls++;data={...state,total_count:2,review_available:true,questions:state.questions}}
  if(name===`/api/imports/smart-doc/${sid}/draft`){
   if(method==='PUT'){
    const body=r.request().postDataJSON();assert.equal(body.version,state.version)
    Object.assign(state.questions[body.index-1],body,{content:body.content_full,answer_status:'pending',uncertain:true});state.version++
   }
   data=structuredClone(state)
  }
  if(name===`/api/imports/smart-doc/${sid}/draft/review`){
   const body=r.request().postDataJSON();assert.equal(body.version,state.version)
   Object.assign(state.questions[body.index-1],{answer_status:'reviewed',uncertain:false});state.version++;state.reviewed=1;data=structuredClone(state)
  }
  if(name==='/api/imports/smart-doc/confirm'){
   const body=r.request().postDataJSON();confirms.push(body)
   assert.match(body.request_id,/^[0-9a-f]{32}$/)
   assert.deepEqual(body.selected_indices,[1]);assert.equal(state.questions[0].answer,'C')
   if(!state.batches[body.request_id]){
    assert.equal(body.review_version,state.version)
    state.questions[0].imported=true;state.remaining=1;state.reviewed=0;state.version++
    state.batches[body.request_id]={status:'completed'}
    if(loseResponse)return r.abort('failed')
   }else assert.deepEqual(body,confirms[0])
   data={import_id:1,filename:'fixture.docx',format:'docx',total:1,success:1,fail:0}
  }
  if(method==='DELETE' && name===`/api/imports/smart-doc/${sid}`)deletes++
  await ok(r,data)
 })
 try{
  await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`)
  await page.getByRole('button',{name:'导入',exact:true}).click()
  let dialog=page.getByRole('dialog',{name:'导入题目',exact:true})
  await dialog.getByRole('tab',{name:'文档导入',exact:true}).click()
  await dialog.getByRole('tabpanel',{name:'文档导入',exact:true}).locator('input[type=file]').setInputFiles({name:'fixture.docx',mimeType:'application/octet-stream',buffer:Buffer.from('fixture')})
  await dialog.getByRole('button',{name:'查看完整题目',exact:true}).first().click()
  let detail=page.getByRole('dialog',{name:'完整题目与原图',exact:true})
  await detail.getByRole('button',{name:'编辑并审核',exact:true}).click()
  let editor=detail.locator('.document-review-editor')
  await editor.locator('.el-radio').filter({hasText:'C. 丙'}).click()
  await editor.getByRole('button',{name:'保存修改',exact:true}).click()
  await editor.getByRole('button',{name:'确认已人工核验',exact:true}).click()
  await detail.getByText('已人工确认',{exact:true}).waitFor()
  await detail.getByRole('button',{name:'关闭',exact:true}).click()
  await dialog.getByRole('button',{name:'保留草稿并关闭',exact:true}).click()
  await page.getByRole('button',{name:'导入',exact:true}).click()
  dialog=page.getByRole('dialog',{name:'导入题目',exact:true})
  await dialog.getByText('已人工确认',{exact:true}).waitFor()
  assert.equal(deletes,0)
  await dialog.getByRole('button',{name:'选择已审核题目',exact:true}).click()
  await dialog.getByRole('button',{name:'确认导入（1 条）',exact:true}).click()
  // 响应丢失时应用会用同一 request_id 重放一次；但"已导入"是审核列表里的既有标签，
  // 恢复草稿后就会先渲染出来，不能拿它当"重放已经完成"的信号。先等确认请求到齐。
  await waitUntil(()=>confirms.length===(loseResponse?2:1))
  await dialog.getByText('已导入',{exact:true}).waitFor()
  assert.equal(aiCalls,1);assert.equal(confirms.length,loseResponse?2:1);assert.equal(state.remaining,1)
  assert.equal(state.questions[1].answer,'')
  if(process.env.REVIEW_SCREENSHOTS&&!loseResponse){mkdirSync(process.env.REVIEW_SCREENSHOTS,{recursive:true});await dialog.screenshot({path:path.join(process.env.REVIEW_SCREENSHOTS,'partial-review.png')})}
 }finally{await context.close();await browser.close();await vite.close()}
})

test('pending review confirmation recovers images and expires without trapping the user',async t=>{
 const vite=await createServer({root,server:{host:'127.0.0.1',port:0,fs:{allow:[root,realpathSync(path.join(root,'node_modules'))]}}})
 await vite.listen();const browser=await chromium.launch({headless:true})
 try{for(const status of ['ready','expired','expired-lease'])await t.test(status,async()=>{
  const context=await browser.newContext(),page=await context.newPage();page.setDefaultTimeout(5000)
  const sid='e'.repeat(32),requestId='f'.repeat(32),url=`/uploads/smart_doc/${sid}/img_0.png`
  const state={session_id:sid,version:3,status:status==='expired-lease'?'confirming':status,retry_allowed:status==='expired-lease',expires_at:'2026-10-20T12:00:00Z',image_urls:[url],image_count:1,remaining:1,reviewed:1,batches:{},questions:[{
   index:1,type:1,type_name:'单选题',difficulty:3,content:'恢复原图',content_full:'恢复原图 {{img:0}}',options:['A. 甲','B. 乙'],answer:'A',explanation:'',uncertain:false,image_urls:[url],answer_status:'reviewed',imported:false}]}
  await page.addInitScript(({sid,requestId})=>{
   localStorage.setItem('auth_token','fixture');localStorage.setItem('auth_user',JSON.stringify({id:1,role:'admin'}))
   localStorage.setItem('question-bank:document-review:1',sid)
   sessionStorage.setItem('question-bank:pending-smart-doc-confirm',JSON.stringify({sessionId:sid,indices:[1],version:3,requestId}))
  },{sid,requestId})
  let imageReads=0,confirms=0
  await page.route('**/uploads/**',r=>{imageReads++;return r.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"><rect width="160" height="90" fill="#4f46e5"/></svg>'})})
  await page.route('**/api/**',r=>{
   const name=new URL(r.request().url()).pathname
   if(!name.startsWith('/api/'))return r.continue()
   if(name==='/api/imports/smart-doc/confirm'){
    const body=r.request().postDataJSON();assert.equal(body.request_id,requestId);assert.equal(body.review_version,3)
    confirms++;state.status='completed';state.remaining=0;state.questions[0].imported=true
    return ok(r,{import_id:1,filename:'fixture.docx',format:'docx',total:1,success:1,fail:0})
   }
   return ok(r,name.endsWith('/draft')?state:name==='/api/questions/'?{items:[],total:0,page:1,page_size:20}:[])
  })
  try{
   await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`)
   await page.getByRole('button',{name:'导入',exact:true}).click()
   const dialog=page.getByRole('dialog',{name:'导入题目',exact:true})
   if(status==='ready'){
    await dialog.getByRole('button',{name:'重试上次确认',exact:true}).waitFor()
    await dialog.getByRole('button',{name:'查看完整题目',exact:true}).click()
    const detail=page.getByRole('dialog',{name:'完整题目与原图',exact:true})
    await detail.locator('img[src^="blob:"]').first().waitFor();assert.ok(imageReads>0)
   }else if(status==='expired-lease'){
    await dialog.getByRole('button',{name:'重试上次确认',exact:true}).click()
    await dialog.getByText('导入完成',{exact:true}).waitFor();assert.equal(confirms,1)
   }else{
    await dialog.getByRole('tabpanel',{name:'文档导入',exact:true}).getByText('点击上传',{exact:true}).waitFor()
    assert.equal(await dialog.getByRole('tabpanel',{name:'文档导入',exact:true}).locator('input[type=file]').count(),1)
    assert.equal(await page.evaluate(()=>sessionStorage.getItem('question-bank:pending-smart-doc-confirm')),null)
    assert.equal(await page.evaluate(()=>localStorage.getItem('question-bank:document-review:1')),null)
   }
  }finally{await context.close()}
 })}finally{await browser.close();await vite.close()}
})

test('review controls support five answer types and isolate a late closed-editor save',async t=>{
 const vite=await createServer({root,server:{host:'127.0.0.1',port:0,fs:{allow:[root,realpathSync(path.join(root,'node_modules'))]}}})
 await vite.listen();const browser=await chromium.launch({headless:true})
 try{for(const kind of [1,2,3,4,5,'late'])await t.test(String(kind),async()=>{
  const context=await browser.newContext({viewport:{width:1500,height:1100}}),page=await context.newPage();page.setDefaultTimeout(9000)
  await page.addInitScript(()=>{localStorage.setItem('auth_token','fixture');localStorage.setItem('auth_user',JSON.stringify({id:1,role:'admin',username:'review'}))})
  const sid='c'.repeat(32),type=kind==='late'?1:kind
  let state={session_id:sid,version:1,status:'ready',expires_at:'2026-10-20T12:00:00Z',image_urls:[],image_count:0,remaining:1,reviewed:0,batches:{},questions:[{
   index:1,type,type_name:'测试题',difficulty:3,content:'审核控件测试',content_full:'审核控件测试',options:type<=2?['A. 甲','B. 乙','C. 丙']:null,
   answer:kind==='late'?'A':(type===2?[]:''),explanation:'',uncertain:true,image_urls:[],answer_status:'pending',imported:false}]}
  let putBody,release,entered
  const enteredPromise=new Promise(resolve=>entered=resolve),held=new Promise(resolve=>release=resolve)
  await page.route('**/api/**',async r=>{
   const name=new URL(r.request().url()).pathname,method=r.request().method();let data=[]
   if(!name.startsWith('/api/'))return r.continue()
   if(name==='/api/questions/')data={items:[],total:0,page:1,page_size:20}
   if(name==='/api/imports/smart-doc')data={...state,total_count:1,review_available:true}
   if(name===`/api/imports/smart-doc/${sid}/draft`){
    if(method==='PUT'){
     putBody=r.request().postDataJSON();if(kind==='late'){entered();await held}
     Object.assign(state.questions[0],putBody,{answer_status:'pending',uncertain:true});state.version++
    }
    data=structuredClone(state)
   }
   if(name===`/api/imports/smart-doc/${sid}/draft/review`){
    Object.assign(state.questions[0],{answer_status:'reviewed',uncertain:false});state.version++;state.reviewed=1;data=structuredClone(state)
   }
   await ok(r,data)
  })
  try{
   await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/questions`)
   await page.getByRole('button',{name:'导入',exact:true}).click()
   let dialog=page.getByRole('dialog',{name:'导入题目',exact:true})
   await dialog.getByRole('tab',{name:'文档导入',exact:true}).click()
   await dialog.getByRole('tabpanel',{name:'文档导入',exact:true}).locator('input[type=file]').setInputFiles({name:'fixture.docx',mimeType:'application/octet-stream',buffer:Buffer.from('fixture')})
   await dialog.getByRole('button',{name:'查看完整题目',exact:true}).click()
   const detail=page.getByRole('dialog',{name:'完整题目与原图',exact:true})
   await detail.getByRole('button',{name:'编辑并审核',exact:true}).click()
   const editor=detail.locator('.document-review-editor')
   if(type===1)await editor.locator('.el-radio').filter({hasText:'C. 丙'}).click()
   if(type===2){await editor.locator('.el-checkbox').filter({hasText:'A. 甲'}).click();await editor.locator('.el-checkbox').filter({hasText:'C. 丙'}).click()}
   if(type===3)await editor.locator('.el-radio').filter({hasText:'错误'}).click()
   if(type>=4)await editor.getByPlaceholder('填写答案，可使用数学公式').fill('$x=-2$')
   assert.equal(await editor.getByRole('button',{name:'确认已人工核验',exact:true}).isDisabled(),true)
   await editor.getByRole('button',{name:'保存修改',exact:true}).click()
   if(kind==='late'){
    await enteredPromise
    await detail.getByRole('button',{name:'关闭',exact:true}).click()
    await dialog.getByRole('button',{name:'保留草稿并关闭',exact:true}).click()
    await page.getByRole('button',{name:'导入',exact:true}).click()
    dialog=page.getByRole('dialog',{name:'导入题目',exact:true})
    await dialog.getByText('待人工核验',{exact:true}).waitFor()
    const done=page.waitForResponse(r=>r.url().endsWith('/draft')&&r.request().method()==='PUT')
    release();await done
    assert.equal(await dialog.getByText('A',{exact:true}).count(),1)
    await dialog.getByRole('button',{name:'重新载入草稿',exact:true}).click()
    await dialog.getByText('C',{exact:true}).waitFor()
   }else{
    // The enabled button proves the response was applied, rather than depending on timing.
    await editor.getByRole('button',{name:'确认已人工核验',exact:true}).click()
    await detail.getByText('已人工确认',{exact:true}).waitFor()
    assert.deepEqual(putBody.answer,type===1?'C':type===2?['A','C']:type===3?false:'$x=-2$')
    if(type===3)assert.equal(await detail.getByTestId('document-answer').innerText(),'错误')
    if(type===1&&process.env.REVIEW_SCREENSHOTS){mkdirSync(process.env.REVIEW_SCREENSHOTS,{recursive:true});await detail.screenshot({path:path.join(process.env.REVIEW_SCREENSHOTS,'review-editor.png')})}
   }
  }finally{release();await context.close()}
 })}finally{await browser.close();await vite.close()}
})
