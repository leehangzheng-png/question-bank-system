<template>
  <InlineQuestionText class="answer-text" :text="text" :images="images || []" />
</template>

<script setup lang="ts">
import { computed } from 'vue'
import InlineQuestionText from './InlineQuestionText.vue'

const props = defineProps<{ answer: unknown; images?: (string | undefined)[]; placeholder?: string }>()
const text = computed(() => {
  const value = props.answer
  if (value == null || value === '' || (Array.isArray(value) && !value.length)) return props.placeholder || '待人工核验'
  if (typeof value === 'boolean') return value ? '正确' : '错误'
  return Array.isArray(value) ? value.join('、') : String(value)
})
</script>

<style scoped>
.answer-text { white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
