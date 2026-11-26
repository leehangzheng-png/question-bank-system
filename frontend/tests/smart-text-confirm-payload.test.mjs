import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import ts from 'typescript'

const sourcePath = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../src/api/smartTextConfirmPayload.ts')

async function loadBuilder() {
  if (!existsSync(sourcePath)) return {}
  const source = readFileSync(sourcePath, 'utf8')
  const output = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2020 },
  }).outputText
  return import(`data:text/javascript;base64,${Buffer.from(output).toString('base64')}`)
}

test('confirmation submits the selected stable token and edited full content from its draft', async () => {
  const { buildSmartTextConfirmRequest } = await loadBuilder()
  assert.equal(typeof buildSmartTextConfirmRequest, 'function')
  const preview = { draft_id: 'd'.repeat(32), version: 1, total_count: 2, questions: [] }
  const edited = [{
    index: 2, type: 1, difficulty: 3, content: 'stale summary',
    content_full: '用户改过的完整题干', options: ['A', 'B'], answer: 'B',
    explanation: '人工解析', token: 'stable-identifier', type_name: '单选题', uncertain: false,
  }]

  const request = buildSmartTextConfirmRequest(preview, edited, 7, [3])

  assert.deepEqual(request, {
    draft_id: 'd'.repeat(32), version: 1,
    questions: [{
      index: 2, type: 1, difficulty: 3, content: '用户改过的完整题干',
      content_full: '用户改过的完整题干', options: ['A', 'B'], answer: 'B',
      explanation: '人工解析', token: 'stable-identifier', answer_reviewed: false,
    }],
    subject_id: 7, tag_ids: [3],
  })
})

test('manual review attestation is carried with an uncertain draft answer', async () => {
  const { buildSmartTextConfirmRequest } = await loadBuilder()
  const preview = { draft_id: 'd'.repeat(32), version: 1, questions: [] }
  const reviewed = [{ index: 1, type: 1, difficulty: 3, content: '题干',
    content_full: '题干', options: ['A', 'B'], answer: 'A', explanation: null,
    token: 'stable-a', uncertain: true, answer_reviewed: true }]

  const request = buildSmartTextConfirmRequest(preview, reviewed, null, [])

  assert.equal(request.questions[0].answer_reviewed, true)
})

test('confirmation cannot be built from a response lacking a persisted draft', async () => {
  const { buildSmartTextConfirmRequest } = await loadBuilder()
  assert.equal(typeof buildSmartTextConfirmRequest, 'function')
  assert.throws(() => buildSmartTextConfirmRequest(
    { total_count: 1, questions: [] }, [{ token: 'x', content_full: '题目' }], null, [],
  ), /草稿/)
})

test('unchanged source answers keep their original array boundaries and false boolean', async () => {
  const { answerForImport, displayImportAnswer } = await loadBuilder()
  for (const original of [['甲,乙', '丙'], ['1/2', '3/4'], false]) {
    assert.deepEqual(answerForImport({ answer: displayImportAnswer(original), sourceFields: { answer: original } }), original)
  }
  assert.equal(answerForImport({ answer: 'A,D', sourceFields: { answer: ['甲,乙', '丙'] } }), 'A,D')
})

test('clearing edited full content does not silently restore the old preview text', async () => {
  const { buildSmartTextConfirmRequest } = await loadBuilder()
  const preview = { draft_id: 'd'.repeat(32), version: 1, total_count: 1, questions: [] }
  const cleared = [{
    index: 1, type: 5, difficulty: 3, content: '旧题干', content_full: '  ',
    options: null, answer: '旧答案', explanation: null, token: 'stable-a',
    type_name: '简答', uncertain: false,
  }]
  assert.throws(() => buildSmartTextConfirmRequest(preview, cleared, 1, []), /题干/)
})
