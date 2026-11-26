import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { readFileSync, realpathSync, mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const sample = readFileSync(path.join(root, '../backend/tests/fixtures/solution-answer.txt'), 'utf8')
const answer = String.raw`(1)$\frac{12}{5}$，$10$，$3.1415$，$0.6$，$7\frac{1}{2}$
(2)$-2\frac{1}{3}$，$-5$，$-\frac{11}{3}$
(3)$10$，$0$，$-5$`
const explanation = sample.slice(sample.indexOf('【分析】'))
const response = (route, data) => route.fulfill({contentType:'application/json',body:JSON.stringify({code:0,msg:'ok',data})})

test('solution answer displays, previews and explicit split preserve the saved draft', async t => {
  const server = await createServer({root,server:{host:'127.0.0.1',port:0,fs:{allow:[root,realpathSync(path.join(root,'node_modules'))]}}})
  await server.listen()
  const browser = await chromium.launch({headless:true})
  async function scenario(name, run) {
    await t.test(name, async () => {
      const context = await browser.newContext({viewport:{width:1280,height:1100}})
      const page = await context.newPage()
      page.setDefaultTimeout(5500)
      const sid = 'b'.repeat(32)
      const question = {id:1,index:1,type:5,type_name:'简答题',difficulty:3,subject_id:1,content:'把各数填入相应集合',content_full:'把各数填入相应集合',options:null,answer:sample,explanation:'已有解析 $x^2$',images:[],tags:[],answer_status:'pending',uncertain:true,imported:false}
      let state = {session_id:sid,version:2,status:'ready',expires_at:'2099-01-01T00:00:00Z',image_urls:[],image_count:0,remaining:2,reviewed:0,batches:{},questions:[question,{...question,id:2,index:2,content:'第二道题',content_full:'第二道题',answer:'乙'}]}
      const writes = []
      let deferSplit = false, releaseSplit, splitGate
      await page.addInitScript(() => {
        localStorage.setItem('auth_token','answer-format-fixture')
        localStorage.setItem('auth_user',JSON.stringify({id:1,role:'admin',username:'答案验收'}))
      })
      await page.route('**/api/**',async route => {
        const url = new URL(route.request().url()), method = route.request().method()
        if (!url.pathname.startsWith('/api/')) return route.continue()
        let data = []
        if(url.pathname==='/api/images/drafts') data={id:'answer-fixture-draft',images:[]}
        if(url.pathname==='/api/questions/') data={items:[question],total:1,page:1,page_size:10}
        if(url.pathname==='/api/questions/1') data=question
        if(url.pathname==='/api/subjects/') data=[{id:1,name:'数学',parent_id:null,sort:0}]
        if(url.pathname==='/api/imports/smart-doc') data={...state,total_count:2,review_available:true,extraction:{method:'native_word'},mode:'heuristic'}
        if(url.pathname===`/api/imports/smart-doc/${sid}/draft`) {
          if(method==='PUT') {
            const body=route.request().postDataJSON();writes.push(body)
            Object.assign(state.questions[body.index-1],body,{answer_status:'pending',uncertain:true});state.version++
          }
          data=structuredClone(state)
        }
        if(url.pathname===`/api/imports/smart-doc/${sid}/draft/split`) {
          const body=route.request().postDataJSON()
          assert.equal(body.version,2);assert.equal(body.index,1);assert.equal(body.answer,sample)
          if(deferSplit) await splitGate
          data={answer,explanation:'已有解析 $x^2$\n\n'+explanation}
        }
        await response(route,data)
      })
      async function openEditor(index=0) {
        if(!await page.getByRole('dialog',{name:'导入题目',exact:true}).isVisible()) {
          await page.getByRole('button',{name:'导入',exact:true}).click()
          const imports=page.getByRole('dialog',{name:'导入题目',exact:true})
          await imports.getByRole('tab',{name:'文档导入',exact:true}).click()
          await imports.getByRole('tabpanel',{name:'文档导入',exact:true}).locator('input[type=file]').setInputFiles({name:'解析版.docx',mimeType:'application/octet-stream',buffer:Buffer.from('fixture')})
        }
        const imports=page.getByRole('dialog',{name:'导入题目',exact:true})
        await imports.getByRole('button',{name:'查看完整题目',exact:true}).nth(index).click()
        const detail=page.getByRole('dialog',{name:'完整题目与原图',exact:true})
        await detail.getByRole('button',{name:'编辑并审核',exact:true}).click()
        return {imports,detail,editor:detail.locator('.document-review-editor')}
      }
      try {
        await page.goto(`http://127.0.0.1:${server.httpServer.address().port}/questions`)
        await page.getByText('把各数填入相应集合',{exact:true}).waitFor()
        await run({page,openEditor,writes,defer:()=>{deferSplit=true;splitGate=new Promise(resolve=>{releaseSplit=resolve})},release:()=>releaseSplit?.()})
      } finally { releaseSplit?.();await context.close() }
    })
  }
  try {
    await scenario('saved answer renders fractions and keeps line breaks in full preview',async({openEditor})=>{
      const {detail}=await openEditor()
      const preview=detail.getByTestId('document-answer')
      assert.ok(await preview.locator('.katex').count()>0,'答案展示区应渲染公式')
      assert.equal(await preview.locator('.katex-error').count(),0)
      assert.ok((await preview.innerText()).includes('(3)'))
      assert.equal(await preview.evaluate(el=>getComputedStyle(el).whiteSpace),'pre-wrap')
    })
    await scenario('typing renders a live preview without saving the answer',async({openEditor,writes})=>{
      const {editor}=await openEditor()
      await editor.getByPlaceholder('填写答案，可使用数学公式').fill('新答案 $\\frac{3}{4}$\n第二行')
      const preview=editor.getByRole('region',{name:'答案实时预览',exact:true})
      assert.equal(await preview.locator('.katex').count(),1)
      assert.ok((await preview.innerText()).includes('第二行'))
      assert.equal(writes.length,0)
    })
    await scenario('split is previewed, applied, undone and only persisted through save',async({openEditor,writes,page})=>{
      const {editor,detail}=await openEditor()
      await editor.getByRole('button',{name:'拆分答案与解析',exact:true}).click()
      await editor.getByRole('region',{name:'拆分预览',exact:true}).waitFor()
      assert.equal(await editor.getByPlaceholder('填写答案，可使用数学公式').inputValue(),sample)
      assert.equal(writes.length,0)
      await editor.getByRole('button',{name:'应用拆分',exact:true}).click()
      assert.equal(await editor.getByPlaceholder('填写答案，可使用数学公式').inputValue(),answer)
      await editor.getByRole('button',{name:'撤销拆分',exact:true}).click()
      assert.equal(await editor.getByPlaceholder('填写答案，可使用数学公式').inputValue(),sample)
      await editor.getByRole('button',{name:'拆分答案与解析',exact:true}).click()
      await editor.getByRole('button',{name:'应用拆分',exact:true}).click()
      await editor.getByRole('button',{name:'保存修改',exact:true}).click()
      await editor.getByRole('button',{name:'保存修改',exact:true}).waitFor()
      await page.getByText('修改已保存，请核验答案',{exact:true}).waitFor()
      assert.equal(writes.length,1)
      assert.equal(writes[0].answer,answer)
      assert.equal(writes[0].explanation,'已有解析 $x^2$\n\n'+explanation)
      assert.ok((await detail.getByTestId('document-answer').innerText()).includes('(3)'))
      assert.equal(await detail.getByTestId('document-answer').getByText('【分析】',{exact:false}).count(),0)
    })
    await scenario('a late split response cannot alter another question editor',async({openEditor,defer,release})=>{
      const {editor,detail}=await openEditor()
      defer();await editor.getByRole('button',{name:'拆分答案与解析',exact:true}).click()
      await detail.getByRole('button',{name:'关闭',exact:true}).click()
      const other=await openEditor(1)
      release()
      assert.equal(await other.editor.getByPlaceholder('填写答案，可使用数学公式').inputValue(),'乙')
      assert.equal(await other.editor.getByRole('region',{name:'拆分预览',exact:true}).count(),0)
    })
    await scenario('answer preview escapes text containing HTML',async({openEditor})=>{
      const {editor}=await openEditor()
      await editor.getByPlaceholder('填写答案，可使用数学公式').fill('<img src=x onerror=alert(1)> $\\frac{1}{2}$')
      const preview=editor.getByRole('region',{name:'答案实时预览',exact:true})
      assert.equal(await preview.locator('img').count(),0)
      assert.ok((await preview.innerText()).includes('<img'))
    })
    await scenario('normal question editing uses multiline source with formula preview',async({page})=>{
      await page.locator('.el-table__row').getByRole('button',{name:'编辑',exact:true}).click()
      const form=page.getByRole('dialog',{name:'编辑题目',exact:true})
      const input=form.getByPlaceholder('输入答案',{exact:true})
      await input.fill('第一行 $\\frac{1}{2}$\n第二行')
      assert.equal(await input.evaluate(el=>el.tagName),'TEXTAREA')
      const preview=form.getByRole('region',{name:'答案实时预览',exact:true})
      assert.equal(await preview.locator('.katex').count(),1)
      assert.ok((await preview.innerText()).includes('第二行'))
      if(process.env.ANSWER_SCREENSHOTS){mkdirSync(process.env.ANSWER_SCREENSHOTS,{recursive:true});await form.screenshot({path:path.join(process.env.ANSWER_SCREENSHOTS,'normal-answer-preview.png')})}
    })
  } finally {await browser.close();await server.close()}
})
