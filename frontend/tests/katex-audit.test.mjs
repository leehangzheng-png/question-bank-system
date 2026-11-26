import assert from 'node:assert/strict'
import { test } from 'node:test'
import { auditFields } from '../scripts/audit-formulas.mjs'

test('deep formula audit uses the actual KaTeX parser, including errors outside simple rules', () => {
  const result = auditFields([
    {id:487,field:'explanation',text:String.raw`$3\left（x\right）$`},
    {id:2,field:'content',text:String.raw`$\frac$`},
    {id:3,field:'content',text:String.raw`$\left(x\right)$`},
  ])
  assert.equal(result.formulas,3)
  assert.deepEqual(result.details.map(x=>x.id),[487,2])
  assert.equal(result.unclosed.length,0)
})

test('deep audit separately reports unmatched delimiters and refuses malformed fields', () => {
  assert.equal(auditFields([{id:1,field:'content',text:'$x'}]).unclosed.length,1)
  assert.throws(()=>auditFields([{id:1,text:null}]), /字段/)
})
