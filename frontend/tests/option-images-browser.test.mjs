import assert from 'node:assert/strict'
import {test} from 'node:test'
import path from 'node:path'
import {realpathSync,mkdirSync,readFileSync} from 'node:fs'
import {fileURLToPath} from 'node:url'
import {chromium} from 'playwright'
import {createServer} from 'vite'
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..')
const ok=(route,data)=>route.fulfill({contentType:'application/json',body:JSON.stringify({code:0,msg:'ok',data})})
const real=process.env.OPTION_REAL_FIXTURE?JSON.parse(readFileSync(process.env.OPTION_REAL_FIXTURE,'utf8')):null
test('graphic option preview, detail and practice preserve association',async t=>{
  const vite=await createServer({root,server:{host:'127.0.0.1',port:0,fs:{allow:[root,realpathSync(path.join(root,'node_modules'))]}}})
  await vite.listen();const browser=await chromium.launch({headless:true})
  const sid=real?real.questions[0].session_id:'8'.repeat(32)
  const images=real?real.image_urls:Array.from({length:5},(_,i)=>`/uploads/smart_doc/${sid}/img_${i}.png`)
  const question={id:1,type:1,difficulty:3,subject_id:1,content:'四个图形选项测试',
    content_full:'四个图形选项测试',options:['A. {{img:1}}','B. 文字 $x^2$ {{img:2}}','C. {{img:3}}','D. {{img:4}}'],
    explanation:'来源核对 {{img:0}}',answer:'A',tags:[],images,index:1,type_name:'单选题',uncertain:true,image_urls:images}
  // C is printed in the original answer table; this is browser test data only, never published.
  if(real)Object.assign(question,{...real.questions[0],id:1,content:real.questions[0].content_full,images,image_urls:images,answer:'C'})
  const session={id:1,total_questions:1,answered_count:0,correct_count:0,accuracy:0,is_completed:false}
  try{for(const mode of ['preview','detail','practice'])await t.test(mode,async()=>{
    const context=await browser.newContext({viewport:{width:1440,height:1100}})
    const page=await context.newPage();page.setDefaultTimeout(8000)
    await page.addInitScript(()=>{localStorage.setItem('auth_token','fixture');localStorage.setItem('auth_user',JSON.stringify({id:1,role:'admin',username:'review'}))})
    const errors=[];page.on('pageerror',e=>errors.push(String(e)))
    let selected
    await page.route('**/uploads/**',route=>{
      if(real){
        const sourceRoot=path.resolve(path.dirname(process.env.OPTION_REAL_FIXTURE),'uploads')
        const source=path.resolve(sourceRoot,new URL(route.request().url()).pathname.replace(/^\/uploads\//,''))
        assert.ok(source.startsWith(sourceRoot+path.sep))
        return route.fulfill({contentType:'image/png',body:readFileSync(source)})
      }
      return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="120" height="100"><rect width="120" height="100" fill="#4f46e5"/></svg>'})
    })
    await page.route('**/api/**',async route=>{
      const name=new URL(route.request().url()).pathname;let data=[]
      if(!name.startsWith('/api/'))return route.continue()
      if(name==='/api/questions/')data={items:[question],total:1,page:1,page_size:20}
      if(name==='/api/questions/1')data=question
      if(name==='/api/imports/smart-doc')data={questions:[question],total_count:1,session_id:sid,image_count:5,image_urls:images,
        mode:'vision_ai',extraction:{method:'local_ocr',vision:{attempted:1,succeeded:1,fallback:0,model:'test',review_required:true,
        option_images:4,usage:{requests:1,input_tokens:100,output_tokens:50,responses_with_usage:1,complete:true}}}}
      if(name==='/api/practice/sessions')data={items:[],total:0}
      if(name==='/api/practice/stats')data={total_sessions:0,total_answers:0,total_correct:0,overall_accuracy:0,wrong_count:0}
      if(name==='/api/practice/start')data={session,current_question:question}
      if(name==='/api/practice/session/1/next')data={session,current_question:question,completed:false}
      if(name==='/api/practice/session/1/answer'){
        selected=route.request().postDataJSON().answer
        data={is_correct:true,correct_answer:real?'C':'A',user_answer:real?'C':'A',explanation:question.explanation,
          session:{...session,answered_count:1,correct_count:1,accuracy:100}}
      }
      await ok(route,data)
    })
    try{
      await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/${mode==='practice'?'practice':'questions'}`)
      let area,options
      if(mode==='preview'){
        await page.getByRole('button',{name:'导入',exact:true}).click()
        const dialog=page.getByRole('dialog',{name:'导入题目',exact:true})
        await dialog.getByRole('tab',{name:'文档导入',exact:true}).click()
        await dialog.getByRole('tabpanel',{name:'文档导入',exact:true}).locator('input[type=file]').setInputFiles({name:'fixture.docx',mimeType:'application/octet-stream',buffer:Buffer.from('fixture')})
        await dialog.getByRole('button',{name:'查看完整题目',exact:true}).click()
        area=page.getByRole('dialog',{name:'完整题目与原图',exact:true});options=area.locator('.doc-option')
      }else if(mode==='detail'){
        await page.locator('.question-table-wrap').getByText(question.content,{exact:true}).click()
        area=page.getByRole('dialog',{name:'题目详情',exact:true});options=area.locator('.paper-opt')
      }else{
        await page.getByRole('button',{name:/开始练习/}).click()
        area=page.locator('.question-area');options=area.locator('.option-item')
      }
      await options.first().waitFor();assert.equal(await options.count(),4)
      for(let i=0;i<4;i++){
        const opt=options.nth(i);assert.equal(await opt.locator('img').count(),1)
        const src=await opt.locator('img').getAttribute('src')
        const sourceIndex=Number(question.options[i].match(/\{\{img:(\d+)\}\}/)[1])
        assert.ok(mode==='preview'?src.startsWith('blob:'):src.endsWith(`img_${sourceIndex}.png`))
        assert.equal((await opt.textContent()).match(new RegExp(String.fromCharCode(65+i)+'[.]','g'))?.length,1)
      }
      assert.equal(await options.nth(1).locator('.katex').count(),real?0:1)
      assert.ok(!(await area.textContent()).includes('{{img:'))
      if(mode==='practice'){
        assert.equal(await area.locator('.q-images img').count(),0)
        assert.equal(await area.locator('img').count(),4)
        await options.nth(real?2:0).click();await page.getByRole('button',{name:'提交答案',exact:true}).click()
        await area.locator('.feedback-explanation img').first().waitFor();assert.equal(selected,real?'C':'A')
      }
      await page.waitForFunction(()=>[...document.querySelectorAll('.doc-option img,.paper-opt img,.option-item img')].every(i=>i.complete&&i.naturalWidth>0))
      assert.deepEqual(errors,[])
      if(process.env.OPTION_IMAGE_SCREENSHOTS){
        mkdirSync(process.env.OPTION_IMAGE_SCREENSHOTS,{recursive:true});await area.screenshot({path:path.join(process.env.OPTION_IMAGE_SCREENSHOTS,mode+'.png')})
        if(mode==='detail')await area.locator('.paper-options').screenshot({path:path.join(process.env.OPTION_IMAGE_SCREENSHOTS,'option-figures.png')})
      }
    }finally{await context.close()}
  })}finally{await browser.close();await vite.close()}
})
