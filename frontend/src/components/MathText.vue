<!--
  题干/选项/解析统一的公式渲染：$…$、$$…$$、\(…\)、\[…\] 四种写法都认。
  扫描规则见 utils/mathText.ts：先确认有配对结束符再进公式，否则按普通文本继续扫描——
  一个手误（比如多打一个 $ 变成 $$）不能把后面的正文全吞成原文。
-->
<template>
  <span v-html="rendered" />
</template>

<script setup lang="ts">
import { computed } from 'vue'
import katex from 'katex'
import { scanMath } from '@/utils/mathText'

const props = defineProps<{ text: string }>()

const rendered = computed(() => scanMath(props.text || '').parts
  .map(part => (part.kind === 'text'
    ? escapeHtml(part.text)
    : renderFormula(part.formula, part.original, part.display)))
  .join(''))

function renderFormula(formula: string, original: string, displayMode: boolean): string {
  try {
    return katex.renderToString(formula.trim(), {
      displayMode,
      throwOnError: true,
      strict: false,
      trust: false,
    })
  } catch {
    // Keep the original delimiters and text visible when parsing fails.
    return '<code>' + escapeHtml(original) + '</code>'
  }
}

function escapeHtml(str: string): string {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}
</script>
