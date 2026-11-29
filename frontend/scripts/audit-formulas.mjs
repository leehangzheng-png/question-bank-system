/** Offline deep audit; reads field records from stdin and never changes questions. */
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import ts from 'typescript'
import katex from 'katex'

const source = fs.readFileSync(new URL('../src/utils/mathText.ts', import.meta.url), 'utf8')
const js = ts.transpileModule(source, {compilerOptions:{module:ts.ModuleKind.ESNext}}).outputText
const { scanMath } = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'))

export function auditFields(fields) {
  if (!Array.isArray(fields)) throw new Error('字段输入必须是数组')
  let formulas = 0
  const details = [], unclosed = [], cache = new Map()
  for (const field of fields) {
    if (!Number.isSafeInteger(field.id) || typeof field.field !== 'string' || typeof field.text !== 'string')
      throw new Error('字段记录必须包含整数 id、field 和 text 字符串')
    const scan = scanMath(field.text)
    if (scan.unclosed.length) unclosed.push({id:field.id,field:field.field,count:scan.unclosed.length})
    for (const part of scan.parts) {
      if (part.kind !== 'formula') continue
      formulas++
      const key = JSON.stringify([part.formula.trim(),part.display])
      if (!cache.has(key)) {
        try {
          katex.renderToString(part.formula.trim(),{displayMode:part.display,throwOnError:true,strict:false,trust:false})
          cache.set(key,null)
        } catch(e) { cache.set(key,e.message) }
      }
      if (cache.get(key)) details.push({id:field.id,field:field.field,formula:part.formula,error:cache.get(key)})
    }
  }
  return {katex_version:katex.version,fields:fields.length,formulas,unique_formulas:cache.size,
    errors:details.length,affected_questions:new Set([...details,...unclosed].map(x=>x.id)).size,details,unclosed}
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const result = auditFields(JSON.parse(fs.readFileSync(0,'utf8')))
    process.stdout.write(JSON.stringify(result,null,2)+'\n')
    process.exitCode = result.errors || result.unclosed.length ? 2 : 0
  } catch (e) { process.stderr.write(e.message+'\n'); process.exitCode=1 }
}
