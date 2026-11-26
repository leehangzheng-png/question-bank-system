import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdirSync, mkdtempSync, realpathSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const screenshots = process.env.MATH_TEXT_SCREENSHOTS
const image = '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="60"><path d="M10 50L60 10L110 50Z" stroke="blue" fill="none"/></svg>'
const reply = (route, data) => route.fulfill({ contentType: 'application/json', body: JSON.stringify({ code: 0, msg: 'ok', data }) })

// Expectations are raw source literals. HTML escaping before KaTeX or reparsing
// KaTeX output must fail these assertions; counting .katex nodes alone cannot.
const examples = [
  { name: 'word-native-scripts', text: String.raw`y=a\({x}^{2}\)，点\({P}_{1}\)`, formulas: ['{x}^{2}', '{P}_{1}'] },
  { name: 'paren-adjacent-dollar', text: String.raw`\({x}^{12}\)$y$`, formulas: ['{x}^{12}', 'y'] },
  { name: 'bracket-display', text: String.raw`\[\begin{aligned}x&=1\\y&=2\end{aligned}\]`, formulas: [String.raw`\begin{aligned}x&=1\\y&=2\end{aligned}`] },
  { name: 'escaped-parenthesis', text: String.raw`前 \\(x^2\\) 后`, formulas: [], literal: true },
  { name: 'even-backslashes-parenthesis', text: String.raw`前 \\\({x}^{2}\) 后`, formulas: ['{x}^{2}'] },
  { name: 'unclosed-parenthesis', text: String.raw`前 \(x^2 后`, formulas: [], literal: true },
  { name: 'resume-after-unclosed-parenthesis', text: '\\(unclosed\n下一行 \\(x^2\\)', formulas: ['x^2'] },
  { name: 'invalid-parenthesized-formula', text: String.raw`\(\unknowncommand{<img src=x onerror="window.__xss=1">}\)`, formulas: [], literal: true },
  { name: 'unclosed-bracket', text: String.raw`\[x^2`, formulas: [], literal: true },
  ...['overleftarrow', 'underleftarrow', 'overrightarrow', 'underrightarrow', 'overleftrightarrow', 'underleftrightarrow'].map(command => ({
    name: `group-${command}`, text: `$\\${command}{AB}$`, formulas: [`\\${command}{AB}`],
  })),
  { name: 'inequality', text: '前 $x<y$ 后', formulas: ['x<y'] },
  { name: 'aligned', text: String.raw`$$\begin{aligned}x&=1\\y&=2\end{aligned}$$`, formulas: [String.raw`\begin{aligned}x&=1\\y&=2\end{aligned}`] },
  { name: 'quotes-and-html', text: String.raw`$\text{"<tag> \& value"}$`, formulas: [String.raw`\text{"<tag> \& value"}`] },
  { name: 'display-dollar', text: String.raw`$$\text{\$5}$$`, formulas: [String.raw`\text{\$5}`] },
  { name: 'inline-dollar', text: String.raw`$\text{\$5}$`, formulas: [String.raw`\text{\$5}`] },
  { name: 'entities', text: String.raw`$\text{\&lt;}$`, formulas: [String.raw`\text{\&lt;}`] },
  { name: 'multiline-display', text: '$$\nx<y\n$$', formulas: ['x<y'] },
  { name: 'escaped-delimiter', text: String.raw`价格 \$5，公式 $x<y$`, formulas: ['x<y'] },
  { name: 'even-backslashes', text: String.raw`前 \\$x<y$ 后`, formulas: ['x<y'] },
  { name: 'odd-backslashes', text: String.raw`前 \\\$5，公式 $x<y$`, formulas: ['x<y'] },
  { name: 'resume-after-unclosed-line', text: '$unclosed\n下一行 $x<y$', formulas: ['x<y'] },
  { name: 'backslash-newline', text: '$x\\\ny$', formulas: [], literal: true },
  { name: 'plain-html', text: '<img src=x onerror="window.__xss=1"> & "文本"', formulas: [], literal: true },
  { name: 'unclosed-display', text: '$$x<y', formulas: [], literal: true },
  // 4351 的真实现场：中间多打一个 $ 变成 $$，后面的 (…) 不能再被整段吞成原文
  { name: 'recovers-after-unpaired-display', text: String.raw`前 $$手误 后 \(\frac{a}{b}\)`, formulas: [String.raw`\frac{a}{b}`] },
  { name: 'adjacent-inline-formulas', text: String.raw`$\frac{1}{2}$$\angle$AOD`, formulas: [String.raw`\frac{1}{2}`, String.raw`\angle`] },
  { name: 'mixed-delimiters-after-repair', text: String.raw`②$\angle$ECF＝($\angle$ABD﹣$\angle$ACE)；④\({S}_{\triangle ABD}\)`,
    formulas: [String.raw`\angle`, String.raw`\angle`, String.raw`\angle`, String.raw`{S}_{\triangle ABD}`] },
  { name: 'unclosed-inline', text: '$x<y\n第二行', formulas: [], literal: true },
  { name: 'invalid-formula', text: String.raw`$\unknowncommand{<img src=x onerror="window.__xss=1">}$`, formulas: [], literal: true },
  { name: 'display-invalid', text: String.raw`$$\unknowncommand{<script>window.__xss=1</script>}$$`, formulas: [], literal: true },
  { name: 'unsafe-link', text: String.raw`$\href{javascript:window.__xss=1}{点击}$`, safeOnly: true },
  { name: 'unsafe-image', text: String.raw`$\includegraphics{https://invalid.example/secret.png}$`, safeOnly: true },
  { name: 'no-output-reparse', text: String.raw`$$\text{\$a\$}$$ 再 $x<y$`, formulas: [String.raw`\text{\$a\$}`, 'x<y'] },
]

const scanExamples = [
  { name: 'unbalanced-double-dollar', text: String.raw`②$\angleECF$=($$ABD` },
  { name: 'balanced-delimiters', text: String.raw`$x<y$ 与 \(a+b\)` },
]

test('UI07 raw formula fidelity and three consumer views', async t => {
  const temp = mkdtempSync(path.join(os.tmpdir(), 'ui07-math-'))
  const fixtures = new Map()
  const plugin = { name: 'math-text-fixtures', resolveId(id) { if (id.startsWith('/math-fixture-')) return '\0' + id },
    load(id) { return fixtures.get(id) } }
  const vite = await createServer({ root, configFile: false, plugins: [vue(), plugin], cacheDir: path.join(temp, 'vite-cache'),
    resolve: { alias: { '@': path.join(root, 'src') } }, server: { host: '127.0.0.1', port: 0,
      fs: { allow: [root, realpathSync(path.join(root, 'node_modules'))] } } })
  let browser
  try {
    await vite.listen()
    const origin = `http://127.0.0.1:${vite.httpServer.address().port}`
    browser = await chromium.launch({ headless: true })
    const capture = async (page, name) => {
      if (screenshots) {
        mkdirSync(screenshots, { recursive: true })
        await page.evaluate(async () => {
          await document.fonts.ready
          await Promise.all(document.getAnimations().filter(animation => animation.effect?.getTiming().iterations !== Infinity).map(animation => animation.finished.catch(() => {})))
        })
        await page.screenshot({ path: path.join(screenshots, `${name}.png`), fullPage: true })
      }
    }
    const prelude = `import {createApp,ref,h} from 'vue'; import ElementPlus from 'element-plus';
      import 'element-plus/dist/index.css'; import 'katex/dist/katex.min.css'; import '/src/styles/global.css';`
    fixtures.set('\0/math-fixture-gallery.js', `${prelude} import MathText from '/src/components/MathText.vue';
      import {scanMath} from '/src/utils/mathText';
      createApp({setup(){const text=ref('$x<y$');return()=>h('main',[
        ...${JSON.stringify(examples)}.map(item=>h('section',{'data-example':item.name},[h('h3',item.name),h(MathText,{text:item.text})])),
        ...${JSON.stringify(scanExamples)}.map(item=>h('section',{'data-scan':item.name},[h('code',JSON.stringify(scanMath(item.text).unclosed))])),
        h('section',{'data-example':'reactive'},[h('input',{'aria-label':'动态公式原文',value:text.value,onInput:event=>text.value=event.target.value}),h(MathText,{text:text.value})])
      ])}}).use(ElementPlus).mount('#app');`)
    await t.test('original formulas and literal fallbacks survive without executable markup', async gallery => {
      const page = await browser.newPage({ viewport: { width: 1200, height: 1100 } })
      const errors = [], unexpected = []
      page.on('pageerror', error => errors.push(error.message))
      await page.route('**/*', route => {
        const url = new URL(route.request().url())
        if (url.origin !== origin) { unexpected.push(url.href); return route.abort() }
        if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: '<div id="app"></div><script type="module" src="/math-fixture-gallery.js"></script>' })
        return route.continue()
      })
      try {
        await page.goto(origin)
        await page.locator('[data-example="no-output-reparse"]').waitFor()
        await capture(page, 'formula-gallery')
        for (const example of examples) await gallery.test(example.name, async () => {
          const field = page.locator(`[data-example="${example.name}"] > span`)
          if (example.formulas) assert.deepEqual(await field.locator('annotation[encoding="application/x-tex"]').allTextContents(), example.formulas, example.name)
          if (example.literal) assert.equal(await field.textContent(), example.text, example.name)
          assert.equal(await field.locator('script,img,iframe,object,a[href],*[onerror],*[onclick]').count(), 0, example.name)
        })
        await gallery.test('unpaired delimiters are reported for the editor warning', async () => {
          const unclosed = JSON.parse(await page.locator('[data-scan="unbalanced-double-dollar"] code').textContent())
          assert.deepEqual(unclosed, ['$$', '$'], '未配对的开界符要按出现顺序报告')
          const balanced = JSON.parse(await page.locator('[data-scan="balanced-delimiters"] code').textContent())
          assert.deepEqual(balanced, [])
        })
        await gallery.test('reactive text updates replace formulas and safely clear old HTML', async () => {
          await page.getByLabel('动态公式原文').fill('$a>b$')
          await page.waitForFunction(() => document.querySelector('[data-example="reactive"] annotation')?.textContent === 'a>b')
          const field = page.locator('[data-example="reactive"] > span')
          assert.deepEqual(await field.locator('annotation').allTextContents(), ['a>b'])
          await page.getByLabel('动态公式原文').fill('<img src=x onerror="window.__xss=1">')
          await page.waitForFunction(() => !document.querySelector('[data-example="reactive"] .katex'))
          assert.equal(await field.locator('img').count(), 0)
          assert.equal(await field.textContent(), '<img src=x onerror="window.__xss=1">')
          await page.getByLabel('动态公式原文').fill('')
          await page.waitForFunction(() => document.querySelector('[data-example="reactive"] > span')?.textContent === '')
        })
        assert.equal(await page.evaluate(() => window.__xss), undefined)
        assert.deepEqual(errors, [])
        assert.deepEqual(unexpected, [])
      } catch (error) { throw new Error(`${error.message}\nBrowser errors: ${JSON.stringify(errors)}`, { cause: error }) }
      finally { await page.close() }
    })
    const content = String.raw`题干 {{img:0}} $x<y$ \({x}^{2}\) <img src=x onerror="window.__xss=1">`
    const answer = String.raw`答案 {{img:2}} $$\begin{aligned}x&=1\\y&=2\end{aligned}$$`
    const explanation = String.raw`解析 {{img:3}} $\text{"<tag> \& value"}$ <script>window.__xss=1</script>`
    const options = ['A. 选项 {{img:1}} $a<b$', 'B. 另一个选项']
    for (const mode of ['detail', 'practice', 'share']) await t.test(`${mode} renders original math and all four image fields`, async () => {
      const context = await browser.newContext({ viewport: { width: 1200, height: 1100 } })
      const page = await context.newPage()
      page.setDefaultTimeout(6000)
      const errors = []
      page.on('pageerror', error => errors.push(error.message))
      const question = { id: 1, type: 1, type_name: '单选题', difficulty: 3, content, options, answer, explanation,
        answer_status: 'confirmed', subject_name: '', tags: [], has_image_references: true,
        images: [0, 1, 2, 3].map(index => `/api/share/fidelity-token/images/${index}?expires=999&signature=test`), need_password: false }
      const subject = mode === 'share' ? 'views/ShareView' : `components/${mode === 'detail' ? 'QuestionDetail' : 'PracticeSessionView'}`
      const render = mode === 'detail'
        ? `h('div',[h('button',{onClick:()=>open.value=true},'打开详情'),h(Subject,{modelValue:open.value,questionId:1})])`
        : mode === 'practice' ? `h(Subject,{sessionId:1,mode:'sequential'})` : `h(Subject)`
      fixtures.set(`\0/math-fixture-${mode}.js`, `${prelude} import Subject from '/src/${subject}.vue';
        import {createRouter,createMemoryHistory} from 'vue-router';
        const router=createRouter({history:createMemoryHistory(),routes:[{path:'/share/:token',component:Subject}]});
        await router.push('/share/fidelity-token');
        createApp({setup(){const open=ref(false);return ()=>${render}}}).use(router).use(ElementPlus).mount('#app');`)
      await page.route('**/*', route => {
        const url = new URL(route.request().url())
        assert.equal(url.origin, origin)
        if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: `<div id="app"></div><script type="module" src="/math-fixture-${mode}.js"></script>` })
        if (/\/images\/\d+$/.test(url.pathname)) return route.fulfill({ contentType: 'image/svg+xml', body: image })
        if (!url.pathname.startsWith('/api/')) return route.continue()
        if (url.pathname.endsWith('/next')) return reply(route, { completed: false, session: { total_questions: 1, answered_count: 0, correct_count: 0, accuracy: 0 },
          current_question: { ...question, answer: undefined, explanation: undefined, images: [question.images[0], question.images[1], '', ''] } })
        if (url.pathname.endsWith('/answer')) return reply(route, { is_correct: false, correct_answer: answer, explanation, images: question.images,
          session: { total_questions: 1, answered_count: 1, correct_count: 0, accuracy: 0, is_completed: true } })
        return reply(route, question)
      })
      try {
        await page.goto(origin)
        if (mode === 'detail') await page.getByRole('button', { name: '打开详情', exact: true }).click()
        if (mode === 'practice') {
          await page.locator('.option-item').first().click()
          await page.getByRole('button', { name: '提交答案', exact: true }).click()
        }
        if (mode === 'share') await page.getByRole('button', { name: '查看答案', exact: true }).click()
        const selectors = mode === 'detail' ? ['.paper-text', '.paper-opt', '.paper-answer', '.paper-explanation']
          : mode === 'practice' ? ['.q-content', '.option-item', '.feedback-answer', '.feedback-explanation']
            : ['.share-content', '.share-opt', '.answer-value', '.answer-explanation']
        await page.locator(selectors[3]).locator('img').waitFor()
        const expected = [['x<y', '{x}^{2}'], ['a<b'], [String.raw`\begin{aligned}x&=1\\y&=2\end{aligned}`], [String.raw`\text{"<tag> \& value"}`]]
        for (let index = 0; index < selectors.length; index++) {
          const field = page.locator(selectors[index]).first()
          assert.deepEqual(await field.locator('annotation[encoding="application/x-tex"]').allTextContents(), expected[index], `${mode} field ${index}`)
          assert.equal(await field.locator('img').count(), 1)
          assert.equal(await field.locator('img').getAttribute('src'), question.images[index])
          assert.equal(await field.locator('script,*[onerror],*[onclick]').count(), 0)
        }
        await page.waitForFunction(() => [...document.querySelectorAll('img')].every(img => img.complete && img.naturalWidth > 0))
        assert.equal(await page.evaluate(() => window.__xss), undefined)
        assert.deepEqual(errors, [])
        await capture(page, mode)
      } catch (error) { throw new Error(`${error.message}\nBrowser errors: ${JSON.stringify(errors)}`, { cause: error }) }
      finally { await context.close() }
    })
  } finally { await browser?.close(); await vite.close(); rmSync(temp, { recursive: true, force: true }) }
})
