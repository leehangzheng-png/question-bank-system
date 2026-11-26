import assert from 'node:assert/strict'
import { test } from 'node:test'
import path from 'node:path'
import { mkdirSync, realpathSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const artifacts = process.env.ANSWER_IMAGE_ARTIFACTS || path.join(root, 'node_modules/.cache/answer-images')
const reply = (route, data) => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ code: 0, msg: 'ok', data }) })

test('answer images survive editing and render in details and post-answer feedback', async t => {
  const fixtures = new Map()
  const fixturePlugin = { name: 'answer-image-fixtures', resolveId(id) {
    if (id.startsWith('/answer-fixture-')) return '\0' + id
  }, load(id) { return fixtures.get(id) } }
  const vite = await createServer({ root, configFile: false, plugins: [vue(), fixturePlugin], cacheDir: path.join(artifacts, 'vite-cache'),
    resolve: { alias: { '@': path.join(root, 'src') } },
    server: { host: '127.0.0.1', port: 0, fs: { allow: [root, realpathSync(path.join(root, 'node_modules'))] } } })
  await vite.listen()
  let browser
  try {
    browser = await chromium.launch({ headless: true })
    for (const mode of ['detail', 'practice', 'review', 'review-assign', 'form']) await t.test(mode, async () => {
      const context = await browser.newContext({ viewport: { width: 1200, height: 1000 } })
      const page = await context.newPage()
      page.setDefaultTimeout(6000)
      const errors = [], imageRequests = []
      page.on('pageerror', error => errors.push(String(error)))
      const question = { id: 1, index: 1, type: 5, difficulty: 3, content: '画出所求图形', content_full: '画出所求图形', options: null,
        answer: '参考图 {{img:0}} $x^2$', explanation: '依据 {{img:1}}', images: ['/uploads/q/1/answer.png', '/uploads/q/1/explanation.png'],
        subject_name: '', tags: [], answer_status: 'pending', uncertain: true, imported: false }
      if (mode === 'review-assign') question.answer = '参考图 $x^2$'
      if (mode === 'form') question.answer = '参考图 {{img:0}} $x^2$ 然后 {{img:1}}'
      const components = { detail: 'QuestionDetail', practice: 'PracticeSessionView', review: 'DocumentReviewEditor',
        'review-assign': 'DocumentReviewEditor', form: 'QuestionForm' }
      const renders = { detail: "h('div', [h('button',{onClick:()=>open.value=true},'打开详情'),h(Subject,{modelValue:open.value,questionId:1})])",
        practice: "h(Subject,{sessionId:1,mode:'sequential'})",
        review: "h(Subject,{sessionId:'a'.repeat(32),version:1,question:q,disabled:false,images:q.images,unassignedImageIndices:[0]})" }
      renders['review-assign'] = renders.review
      renders.form = "h(Subject,{visible:true,questionId:1})"
      fixtures.set(`\0/answer-fixture-${mode}.js`, `import {createApp,ref,h} from 'vue';
        import ElementPlus from 'element-plus'; import 'element-plus/dist/index.css'; import 'katex/dist/katex.min.css';
        import Subject from '/src/components/${components[mode]}.vue';
        createApp({setup(){const open=ref(false),q=${JSON.stringify(question)};return ()=>${renders[mode]}}}).use(ElementPlus).mount('#app');`)
      await page.route('**/*', async route => {
        const request = route.request(), url = new URL(request.url())
        assert.equal(url.hostname, '127.0.0.1')
        if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: `<div id="app"></div><script type="module" src="/answer-fixture-${mode}.js"></script>` })
        if (url.pathname.startsWith('/uploads/')) {
          imageRequests.push(url.pathname)
          return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="70"><path d="M10 60L60 10L110 60Z" stroke="blue" fill="none"/></svg>' })
        }
        if (!url.pathname.startsWith('/api/')) return route.continue()
        if (url.pathname === '/api/images/drafts') return reply(route, { id: 'fixture-draft', images: question.images })
        if (url.pathname === '/api/subjects/' || url.pathname === '/api/tags/') return reply(route, [])
        if (url.pathname.endsWith('/next')) return reply(route, { completed: false,
          session: {answered_count: 0, correct_count: 0, total_questions: 1, accuracy: 0}, current_question: {
          ...question, answer: undefined, explanation: undefined, images: ['', ''], has_image_references: true } })
        if (url.pathname.endsWith('/answer')) return reply(route, { is_correct: false, correct_answer: question.answer,
          explanation: question.explanation, images: question.images, session: { answered_count: 1, correct_count: 0,
            total_questions: 1, accuracy: 0, is_completed: true } })
        return reply(route, question)
      })
      try {
        await page.goto(`http://127.0.0.1:${vite.httpServer.address().port}/`)
        let answer
        if (mode === 'detail') {
          await page.getByRole('button', { name: '打开详情' }).click()
          answer = page.locator('.paper-answer')
        } else if (mode === 'practice') {
          await page.locator('textarea').fill('我的作图')
          assert.equal(await page.locator('.question-card img').count(), 0)
          assert.deepEqual(imageRequests, [])
          await page.getByRole('button', { name: '提交答案', exact: true }).click()
          answer = page.locator('.feedback-answer')
          await page.locator('.feedback-explanation img').waitFor()
          assert.equal(await page.locator('.feedback-explanation img').getAttribute('src'), '/uploads/q/1/explanation.png')
        } else if (mode === 'form') {
          await page.getByRole('button', { name: '删除图片', exact: true }).first().click()
          assert.equal(await page.getByPlaceholder('输入答案', { exact: true }).inputValue(), '参考图  $x^2$ 然后 {{img:0}}')
          answer = page.getByRole('region', { name: '答案实时预览' })
        } else {
          // The source answer already owns image 0, so it cannot be offered again.
          await page.getByRole('region', { name: '答案实时预览' }).waitFor()
          if (mode === 'review') await page.getByText('已加入当前编辑内容，请保存修改。', { exact: true }).waitFor()
          await page.getByRole('combobox', { name: '图片加入位置', exact: true }).press('ArrowDown')
          await page.getByRole('option', { name: '答案', exact: true }).waitFor()
          if (mode === 'review-assign') {
            await page.getByRole('option', { name: '答案', exact: true }).click()
            await page.getByRole('button', { name: '加入此题', exact: true }).click()
            assert.equal(await page.getByPlaceholder('填写答案，可使用数学公式').inputValue(), '参考图 $x^2$\n{{img:0}}')
            await page.getByText('已加入当前编辑内容，请保存修改。', { exact: true }).waitFor()
          }
          answer = page.getByRole('region', { name: '答案实时预览' })
        }
        await answer.locator('img').waitFor()
        assert.equal(await answer.locator('img').count(), 1)
        assert.equal(await answer.locator('img').getAttribute('src'), mode === 'form' ? '/uploads/q/1/explanation.png' : '/uploads/q/1/answer.png')
        assert.equal(await answer.locator('.katex').count(), 1)
        assert.ok(!(await answer.textContent()).includes('{{img:'))
        await page.waitForFunction(() => [...document.querySelectorAll('img')].every(img => img.complete && img.naturalWidth))
        assert.deepEqual(errors, [])
        if (process.env.ANSWER_IMAGE_ARTIFACTS) { mkdirSync(artifacts, { recursive: true }); await page.screenshot({ path: path.join(artifacts, `${mode}.png`) }) }
      } catch (error) { throw new Error(error.message + '\nPage errors: ' + JSON.stringify(errors), {cause:error}) }
      finally { await context.close() }
    })
  } finally { await browser?.close(); await vite.close() }
})
