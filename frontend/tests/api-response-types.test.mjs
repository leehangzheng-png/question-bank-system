import assert from 'node:assert/strict'
import test from 'node:test'
import ts from 'typescript'

test('UI05 endpoint types distinguish list, detail, history, answers and images', () => {
  const config = ts.readConfigFile('tsconfig.json', ts.sys.readFile)
  assert.equal(config.error, undefined)
  const parsed = ts.parseJsonConfigFileContent(config.config, ts.sys, process.cwd())
  const program = ts.createProgram(['tests/fixtures/api-response-types.ts'], parsed.options)
  const diagnostics = ts.getPreEmitDiagnostics(program)
  assert.equal(diagnostics.length, 0, ts.formatDiagnosticsWithColorAndContext(diagnostics, {
    getCurrentDirectory: ts.sys.getCurrentDirectory,
    getCanonicalFileName: name => name,
    getNewLine: () => '\n',
  }))
})
