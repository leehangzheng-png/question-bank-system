<!--
  试卷预览的一个排版块。测量与出页共用同一组件，保证「量到多高」和「画到多高」一致。
  所有垂直间距用 padding-bottom 而不是 margin：偏移量可直接相加，分页计算不用再读样式。
-->
<template>
  <div :class="['pb', 'pb-' + block.kind]">
    <template v-if="block.kind === 'title'">{{ block.text }}</template>
    <template v-else-if="block.kind === 'meta' || block.kind === 'info'">{{ block.text }}</template>
    <template v-else-if="block.kind === 'section'">{{ block.text }}</template>
    <template v-else>
      <span class="pb-no">{{ block.no }}．</span><InlineQuestionText :text="block.content || ''" :images="block.images || []" />
      <div v-if="block.options && block.options.length" class="pb-opts">
        <span v-for="(opt, i) in block.options" :key="i" class="pb-opt">
          {{ optionLabel(i) }} <MathText :text="stripOptionLabel(opt)" />
        </span>
      </div>
      <div v-else-if="block.type === 3" class="pb-opts pb-judge">（　　）</div>
      <!-- 答题空间与 PDF 导出同口径：选择题/判断题 8mm，填空/解答题 15mm，末尾统一一条 60% 分隔线 -->
      <div :class="['pb-answer', block.type === 4 || block.type === 5 ? 'pb-answer-tall' : 'pb-answer-short']">
        <span v-if="block.type === 4" class="pb-line pb-line-short"></span>
        <span v-else-if="block.type === 5" class="pb-line"></span>
        <span class="pb-rule"></span>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import InlineQuestionText from '@/components/InlineQuestionText.vue'
import MathText from '@/components/MathText.vue'
import { stripOptionLabel } from '@/utils/optionText'

export interface PaperBlock {
  kind: 'title' | 'meta' | 'info' | 'section' | 'question'
  key: string
  text?: string
  no?: number
  content?: string
  images?: (string | undefined)[]
  options?: string[]
  type?: number
}

defineProps<{ block: PaperBlock }>()

function optionLabel(index: number) {
  return String.fromCharCode(65 + index) + '.'
}
</script>

<style scoped>
.pb { font-family: SimSun, "Songti SC", serif; color: #111; }
.pb-title { text-align: center; font-size: 20px; font-weight: 700; letter-spacing: .04em; padding-bottom: 6px; }
.pb-meta { text-align: center; font-size: 12px; color: #444; padding-bottom: 10px; }
.pb-info {
  font-size: 12.5px; border-top: 1px solid #333; border-bottom: 1px solid #333;
  padding: 6px 0; margin-bottom: 0; padding-bottom: 8px;
}
.pb-section { font-size: 14px; font-weight: 700; padding: 8px 0 6px; }
.pb-question { font-size: 13.5px; line-height: 1.9; padding-bottom: 8px; }
.pb-no { font-weight: 600; }
.pb-opts { margin-left: 20px; font-size: 13px; }
.pb-opt { margin-right: 22px; white-space: nowrap; }
.pb-judge { color: #333; }
.pb-answer { padding-top: 4px; display: flex; flex-direction: column; gap: 4px; }
/* 8mm / 15mm 与 paper_pdf_exporter 的 answer_gap 对齐（1mm≈3.78px） */
.pb-answer-short { padding-bottom: 26px; }
.pb-answer-tall { padding-bottom: 53px; }
.pb-line { display: inline-block; border-bottom: 1px solid #999; min-width: 420px; height: 22px; }
.pb-line-short { min-width: 120px; }
.pb-rule { display: block; width: 60%; border-bottom: 1px solid #ddd; }
</style>