<template>
  <el-dialog :model-value="!!question" title="完整复核题目" width="760px" top="5vh" append-to-body
    class="import-question-editor"
    @update:model-value="emit('close')">
    <template v-if="draft">
      <el-alert :title="`来源：${source}；图片编号与源文件一致`" type="info" :closable="false" />
      <el-alert v-if="imageError" :title="imageError" type="error" :closable="false" />
      <details v-if="draft.sourceFields" style="margin-top: 12px">
        <summary>展开源题完整内容</summary>
        <InlineQuestionText :text="draft.sourceFields.content_full" :images="draft.image_urls || []" />
        <p v-for="(option, i) in draft.sourceFields.options || []" :key="i">
          {{ String.fromCharCode(65 + i) }}. <InlineQuestionText :text="option" :images="draft.image_urls || []" />
        </p>
        <p>源答案：<AnswerText :answer="draft.sourceFields.answer" :type="draft.type" :images="draft.image_urls || []" /></p>
        <InlineQuestionText :text="draft.sourceFields.explanation || ''" :images="draft.image_urls || []" />
      </details>
      <el-form label-position="top" style="margin-top: 12px">
        <el-form-item label="题型"><el-select v-model="draft.type" aria-label="题型">
          <el-option v-for="(name, i) in types" :key="i" :label="name" :value="i + 1" />
        </el-select></el-form-item>
        <el-form-item label="难度"><el-input-number v-model="draft.difficulty" :min="1" :max="5" aria-label="难度" /></el-form-item>
        <el-form-item label="题干">
          <el-input v-model="draft.content_full" type="textarea" :rows="5" aria-label="题干" />
          <InlineQuestionText :text="draft.content_full" :images="draft.image_urls || []" />
        </el-form-item>
        <el-form-item v-for="(_, i) in draft.options || []" :key="i" :label="`选项 ${i + 1}`">
          <el-input v-model="draft.options![i]" type="textarea" :rows="2" :aria-label="`选项 ${i + 1}`" />
          <InlineQuestionText :text="draft.options![i]" :images="draft.image_urls || []" />
          <el-button @click="draft.options!.splice(i, 1)">删除选项 {{ i + 1 }}</el-button>
        </el-form-item>
        <el-button @click="(draft.options ||= []).push('')">添加选项</el-button>
        <el-form-item label="答案">
          <el-input v-model="draft.answer" type="textarea" :rows="3" aria-label="答案" />
          <p v-if="draft.type === 1 || draft.type === 2">修改选择题答案时填写选项字母；多选以逗号分隔，如 A,C。</p>
          <InlineQuestionText :text="draft.answer" :images="draft.image_urls || []" />
        </el-form-item>
        <el-form-item label="解析">
          <el-input v-model="draft.explanation" type="textarea" :rows="4" aria-label="解析" />
          <InlineQuestionText :text="draft.explanation || ''" :images="draft.image_urls || []" />
        </el-form-item>
        <el-checkbox v-if="draft.uncertain" v-model="draft.answer_reviewed">已人工核验答案</el-checkbox>
      </el-form>
      <div v-for="(url, i) in draft.image_urls || []" :key="i" style="margin-top: 12px">
        <p>{{ imageLabel(i) }}（{{ referenced(i) ? '已在题目字段中引用' : '未引用，请核对归属' }}）</p>
        <el-image v-if="url" :src="url" :preview-src-list="[url]" fit="contain" style="max-width: 100%; max-height: 240px" />
        <el-alert v-else title="源图片无效，请修正源文件后重新上传" type="error" :closable="false" />
      </div>
      <p v-if="draft.image_urls?.length">将图片编号占位符填入题干、选项、答案或解析，可调整同一道题内的图片归属；完整原图可点击放大。</p>
    </template>
    <template #footer>
      <el-button @click="emit('close')">取消修改</el-button>
      <el-button type="primary" :disabled="!draft?.content_full.trim() || !draft?.answer.trim()" @click="save">完成复核</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import InlineQuestionText from './InlineQuestionText.vue'
import AnswerText from './AnswerText.vue'
export interface ReviewQuestion {
  type: number; difficulty: number; content_full: string; options: string[] | null;
  answer: string; explanation: string | null; uncertain: boolean; answer_reviewed?: boolean; image_urls?: string[]
  sourceFields?: { content_full: string; options: string[] | null; answer: string | string[] | boolean; explanation: string | null }
}
const props = defineProps<{ question: ReviewQuestion | null; source: string; imageError?: string | null }>()
const emit = defineEmits<{ close: []; save: [question: ReviewQuestion] }>()
const draft = ref<ReviewQuestion | null>(null)
const types = ['单选题', '多选题', '判断题', '填空题', '简答题']
watch(() => props.question, q => { draft.value = q ? JSON.parse(JSON.stringify(q)) : null }, { immediate: true })
function imageLabel(index: number) { return `图片 ${index}：{{img:${index}}}` }
function referenced(index: number) {
  const q = draft.value!
  return [q.content_full, ...(q.options || []), q.answer, q.explanation || ''].some(s => s.includes(`{{img:${index}}}`))
}
function save() { if (draft.value) emit('save', draft.value) }
</script>

<style>
.import-question-editor .el-dialog__body { max-height: 70vh; overflow-y: auto; }
</style>
