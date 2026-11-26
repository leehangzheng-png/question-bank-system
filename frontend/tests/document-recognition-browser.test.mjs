import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { realpathSync, mkdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const realCases=process.env.DOCUMENT_REAL_FIXTURES ? JSON.parse(readFileSync(process.env.DOCUMENT_REAL_FIXTURES,'utf8')) : null
const reply = (route,data) => route.fulfill({contentType:'application/json',body:JSON.stringify({code:0,msg:'ok',data})})
test('document preview exposes extraction, source images and full content', async t => {
  const server=await createServer({root,server:{host:'127.0.0.1',port:0,fs:{allow:[root,realpathSync(path.join(root,'node_modules'))]}}})
  await server.listen()
  const browser=await chromium.launch({headless:true})
  try {
    for (const scan of [true,false]) await t.test(scan?'scan-source-review':'word-formula-context-images',async () => {
      const context=await browser.newContext({viewport:{width:1440,height:1100}})
      const page=await context.newPage()
      page.setDefaultTimeout(7000)
      await page.addInitScript(()=>{
        localStorage.setItem('auth_token','source-review-token')
        localStorage.setItem('auth_user',JSON.stringify({id:1,username:'审查',role:'admin'}))
      })
      const image='/uploads/smart_doc/'+'a'.repeat(32)+'/img_0.png'
      const unused=image.replace('img_0','img_1')
      const full='原题内容'+ '文字'.repeat(70)+'末尾完整信息 $\\frac{1}{2}$'
      const question={index:1,type:5,type_name:'简答题',difficulty:3,content:full,content_full:full,
        options:null,answer:'',explanation:'完整解析 $x^2$',token:'ai_1',uncertain:true,image_urls:[image]}
      const real=realCases?.find(item=>item.preview.extraction.method===(scan?'local_ocr':'native_word'))
      const preview=real?.preview || {total_count:1,questions:[question],session_id:'a'.repeat(32),image_count:2,
        mode:'heuristic',extraction:{method:scan?'local_ocr':'native_word',formula_count:scan?0:113,review_required:scan,
          ...(scan?{math_ocr:{engine:'pix2text-1.1.7-mfr-1.5',formula_count:3,formula_fallback_count:1}}:{})},
        warning:'题目答案需要核验',unassigned_image_urls:[unused]}
      const requested=[]
      await page.route('**/uploads/**',async route=>{
        requested.push(route.request().url())
        assert.equal(route.request().headers().authorization,'Bearer source-review-token')
        if (real) {
          const url=new URL(route.request().url()).pathname
          assert.ok(preview.image_urls.includes(url))
          const source=path.resolve(real.upload_root,url.replace(/^\/uploads\//,''))
          assert.ok(source.startsWith(path.resolve(real.upload_root)+path.sep))
          return route.fulfill({contentType:'image/png',body:readFileSync(source)})
        }
        await route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="130"><rect width="300" height="130" fill="#eef2ff"/><text x="20" y="70">Source Image</text></svg>'})
      })
      await page.route('**/api/**',async route=>{
        const name=new URL(route.request().url()).pathname
        if (!name.startsWith('/api/')) return route.continue()
        let data=[]
        if(name==='/api/questions/') data={items:[],total:0,page:1,page_size:20}
        if(name==='/api/imports/smart-doc') data=preview
        if(real && name===`/api/imports/smart-doc/${preview.session_id}/draft`) data=real.draft
        await reply(route,data)
      })
      try {
        await page.goto(`http://127.0.0.1:${server.httpServer.address().port}/questions`)
        await page.getByRole('button',{name:'导入',exact:true}).click()
        const dialog=page.getByRole('dialog',{name:'导入题目',exact:true})
        await dialog.getByRole('tab',{name:'文档导入',exact:true}).click()
        const fileInput=dialog.getByRole('tabpanel',{name:'文档导入',exact:true}).locator('input[type=file]')
        assert.ok((await fileInput.getAttribute('accept')).split(',').includes('.doc'),'legacy Word must be available in the file picker')
        if(process.env.DOCUMENT_RECOGNITION_SCREENSHOTS){
          mkdirSync(process.env.DOCUMENT_RECOGNITION_SCREENSHOTS,{recursive:true})
          await page.screenshot({path:path.join(process.env.DOCUMENT_RECOGNITION_SCREENSHOTS,scan?'scan-upload.png':'word-upload.png')})
        }
        await fileInput.setInputFiles({name:scan?'样本.pdf':'样本.doc',mimeType:'application/octet-stream',buffer:Buffer.from('fixture')})
        await dialog.getByText(scan?'扫描 PDF · 本地 OCR':'Word · 原生公式提取',{exact:true}).waitFor()
        await dialog.getByText('规则识别',{exact:true}).waitFor()
        if(!scan) await dialog.getByText(`保留 ${preview.extraction.formula_count} 个公式`,{exact:true}).waitFor()
        if(scan && preview.extraction.math_ocr) await dialog.getByText(`数学公式 OCR：${preview.extraction.math_ocr.formula_count} 处，${preview.extraction.math_ocr.formula_fallback_count} 处需对照原图`,{exact:true}).waitFor()
        if(preview.unassigned_image_urls.length) await dialog.getByText(`未归属题目的源图片（${preview.unassigned_image_urls.length} 张）`,{exact:true}).waitFor()
        await page.waitForFunction(expected=>[...document.querySelectorAll('img')].filter(i=>i.src.startsWith('blob:')&&i.naturalWidth>0).length>=expected,preview.image_count)
        assert.equal(requested.length,preview.image_count)
        if(real && preview.review_available){
          assert.equal(await dialog.locator('.el-table__body-wrapper .el-checkbox input').first().isDisabled(),true)
          assert.equal(await dialog.getByRole('button',{name:/^确认导入/}).isDisabled(),true)
        }else{
          await dialog.locator('.el-table__body-wrapper .el-checkbox').first().click()
          assert.equal(await dialog.getByRole('button',{name:'确认导入（1 条）',exact:true}).isDisabled(),true)
        }
        await dialog.getByRole('button',{name:'查看完整题目',exact:true}).first().click()
        const detail=page.getByRole('dialog',{name:'完整题目与原图',exact:true})
        if(!real) await detail.getByText(/末尾完整信息/).waitFor()
        assert.equal(await detail.locator('.katex-error').count(),0)
        if(!real) assert.equal(await detail.locator('.katex').count(),2)
        assert.equal(await detail.locator('img').count(),preview.questions[0].image_urls.length)
        if(process.env.DOCUMENT_RECOGNITION_SCREENSHOTS){
          mkdirSync(process.env.DOCUMENT_RECOGNITION_SCREENSHOTS,{recursive:true})
          await page.evaluate(async()=>{await Promise.all(document.getAnimations().filter(a=>a.effect?.getTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{})))})
          await page.screenshot({path:path.join(process.env.DOCUMENT_RECOGNITION_SCREENSHOTS,scan?'scan-full-preview.png':'word-full-preview.png')})
        }
        if(real){
          await detail.getByRole('button',{name:'关闭',exact:true}).click()
          for(let index=1;index<preview.questions.length;index++){
            await dialog.getByRole('button',{name:'查看完整题目',exact:true}).nth(index).click()
            await detail.getByRole('button',{name:'关闭',exact:true}).waitFor()
            assert.equal(await detail.locator('.katex-error').count(),0,`question ${index+1} formula rendering`)
            assert.equal(await detail.locator('img').count(),preview.questions[index].image_urls.length)
            await detail.getByRole('button',{name:'关闭',exact:true}).click()
          }
        }
      } finally {await context.close()}
    })
  } finally {await browser.close();await server.close()}
})
