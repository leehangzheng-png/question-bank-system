<template>
  <div class="document-review-editor">
    <p>请先对照上方题目和原图保存修改，再确认答案已人工核验。修改后需重新审核。</p>
    <el-form label-position="top" :disabled="busy || disabled">
      <section v-if="unassignedImageIndices?.length" aria-label="分配未归属源图片" class="image-assignment">
        <p>选择图片加入位置，再点击“加入此题”。保存后需重新审核；手动加入的占位符可删除后重新分配。</p>
        <el-form-item label="图片加入位置">
          <el-select v-model="imageTarget" aria-label="图片加入位置">
            <el-option label="题干" value="content_full" />
            <el-option v-for="(_option, index) in fields.options || []" :key="index" :label="`选项 ${String.fromCharCode(65 + Number(index))}`" :value="`option:${index}`" />
            <el-option label="解析 / 来源核对" value="explanation" />
            <el-option v-if="fields.type === 4 || fields.type === 5" label="答案" value="answer" />
          </el-select>
        </el-form-item>
        <div class="image-assignment-list">
          <div v-for="index in availableImageIndices" :key="index" class="image-assignment-card">
            <el-image :src="images?.[index] || ''" fit="contain" :preview-src-list="images?.[index] ? [images[index]!] : []" />
            <span>源图片 {{ index + 1 }}</span>
            <el-button :disabled="!images?.[index]" @click="assignImage(index)">加入此题</el-button>
          </div>
        </div>
        <p v-if="!availableImageIndices.length">已加入当前编辑内容，请保存修改。</p>
      </section>
      <el-form-item label="题型">
        <el-select v-model="fields.type" @change="changeType">
          <el-option v-for="(name, value) in types" :key="value" :label="name" :value="Number(value)" />
        </el-select>
      </el-form-item>
      <el-form-item label="题干"><el-input v-model="fields.content_full" type="textarea" :rows="4" /></el-form-item>
      <el-form-item v-if="fields.type === 1 || fields.type === 2" label="选项">
        <div class="review-options">
          <div v-for="(_option, index) in fields.options || []" :key="index" class="review-option-edit">
            <el-input v-model="fields.options![index]" :aria-label="`选项${String.fromCharCode(65 + Number(index))}`" />
            <el-button @click="removeOption(Number(index))" :disabled="(fields.options?.length || 0) <= 2">删除选项</el-button>
          </div>
          <el-button @click="fields.options?.push('')" :disabled="(fields.options?.length || 0) >= 8">添加选项</el-button>
        </div>
      </el-form-item>
      <el-form-item label="答案">
        <el-radio-group v-if="fields.type === 1" v-model="fields.answer">
          <el-radio v-for="(option, index) in fields.options || []" :key="index" :value="String.fromCharCode(65 + Number(index))">
            {{ String.fromCharCode(65 + Number(index)) }}. {{ stripLabel(option) }}
          </el-radio>
        </el-radio-group>
        <el-checkbox-group v-else-if="fields.type === 2" v-model="fields.answer">
          <el-checkbox v-for="(option, index) in fields.options || []" :key="index" :value="String.fromCharCode(65 + Number(index))">
            {{ String.fromCharCode(65 + Number(index)) }}. {{ stripLabel(option) }}
          </el-checkbox>
        </el-checkbox-group>
        <el-radio-group v-else-if="fields.type === 3" v-model="fields.answer">
          <el-radio :value="true">正确</el-radio><el-radio :value="false">错误</el-radio>
        </el-radio-group>
        <el-input v-else v-model="fields.answer" type="textarea" :rows="3" placeholder="填写答案，可使用数学公式" />
      </el-form-item>
      <section v-if="fields.type === 4 || fields.type === 5" aria-label="答案实时预览" class="answer-preview">
        <p>答案实时预览（输入框保留公式源码）</p>
        <AnswerText :answer="fields.answer" :images="images" placeholder="输入答案后在此预览" />
      </section>
      <el-form-item label="解析 / 来源核对"><el-input v-model="fields.explanation" type="textarea" :rows="4" /></el-form-item>
      <div v-if="fields.type === 4 || fields.type === 5" class="split-actions">
        <el-button :loading="busy" @click="previewSplit">拆分答案与解析</el-button>
        <el-button v-if="undoState" :disabled="!canUndo" @click="undoSplit">撤销拆分</el-button>
      </div>
      <section v-if="proposal" aria-label="拆分预览" class="answer-preview">
        <p>拆分预览：核对后应用，再保存修改。</p>
        <p>答案</p><AnswerText :answer="proposal.answer" :images="images" />
        <p>解析 / 来源核对</p><InlineQuestionText :text="proposal.explanation" :images="images || []" />
        <div class="split-actions">
          <el-button type="primary" @click="applySplit">应用拆分</el-button>
          <el-button @click="proposal = null">取消拆分</el-button>
        </div>
      </section>
    </el-form>
    <el-alert v-if="dirty" title="有未保存修改，保存后才能确认审核。原题自带图片的占位符必须保留。" type="warning" :closable="false" />
    <div class="review-actions">
      <el-button :loading="busy" :disabled="disabled || busy || !dirty" @click="save">保存修改</el-button>
      <el-button type="primary" :loading="busy" :disabled="disabled || busy || dirty || question.answer_status === 'reviewed'" @click="review">确认已人工核验</el-button>
    </div>
  </div>
</template>
<script setup lang="ts">
import { ref, computed, watch, onBeforeUnmount } from 'vue'
import { ElMessage } from 'element-plus'
import { saveDocumentDraft, reviewDocumentQuestion, previewDocumentSolutionSplit, type DocumentReviewDraft, type DocumentReviewQuestion, type DocumentSolutionSplit } from '@/api/imports'
import AnswerText from './AnswerText.vue'
import InlineQuestionText from './InlineQuestionText.vue'
const props = defineProps<{ sessionId: string; version: number; question: DocumentReviewQuestion; disabled: boolean; images?: (string | undefined)[]; unassignedImageIndices?: number[] }>()
const emit = defineEmits<{ saved: [draft: DocumentReviewDraft] }>()
const types: Record<number, string> = { 1: '单选题', 2: '多选题', 3: '判断题', 4: '填空题', 5: '简答题' }
const busy = ref(false)
let disposed = false
onBeforeUnmount(() => { disposed = true })
const fields = ref<any>({})
const imageTarget = ref('content_full')
const availableImageIndices = computed(() => {
  const text = [fields.value.content_full || '', ...(fields.value.options || []), fields.value.explanation || '',
    ...(Array.isArray(fields.value.answer) ? fields.value.answer : [fields.value.answer || ''])].join('\n')
  const used = new Set(Array.from(text.matchAll(/\{\{img:(\d+)\}\}/g), match => Number(match[1])))
  return (props.unassignedImageIndices || []).filter(index => !used.has(index))
})
watch(() => fields.value.options?.length, () => {
  if (imageTarget.value.startsWith('option:') && !fields.value.options?.[Number(imageTarget.value.slice(7))]) imageTarget.value = 'content_full'
})
function assignImage(index: number) {
  if (busy.value || props.disabled || !availableImageIndices.value.includes(index) || !props.images?.[index]) return
  const marker = `{{img:${index}}}`
  if (imageTarget.value.startsWith('option:')) {
    const option = Number(imageTarget.value.slice(7))
    if (!fields.value.options || option >= fields.value.options.length) return
    fields.value.options[option] += ` ${marker}`
  } else {
    const target = imageTarget.value === 'answer' && [4, 5].includes(fields.value.type) ? 'answer'
      : imageTarget.value === 'explanation' ? 'explanation' : 'content_full'
    fields.value[target] = [fields.value[target], marker].filter(Boolean).join('\n')
  }
}
const baseline = ref('')
const proposal = ref<DocumentSolutionSplit | null>(null)
const proposalSource = ref('')
const undoState = ref<{ answer: string; explanation: string; applied: string } | null>(null)
let splitGeneration = 0
watch(() => [props.sessionId, props.question, props.version], () => {
  splitGeneration++
  proposal.value = null
  undoState.value = null
  busy.value = false
  const q = props.question
  fields.value = { type: q.type, difficulty: q.difficulty, content_full: q.content_full || q.content,
    options: q.options ? [...q.options] : null, answer: Array.isArray(q.answer) ? [...q.answer] : q.answer, explanation: q.explanation || '' }
  if (q.type === 2 && !Array.isArray(fields.value.answer)) fields.value.answer = String(q.answer || '').split(/[,，\s]+/).filter(Boolean)
  baseline.value = JSON.stringify(fields.value)
}, { immediate: true })
const dirty = computed(() => JSON.stringify(fields.value) !== baseline.value)
const answerPair = () => JSON.stringify([fields.value.answer, fields.value.explanation])
const canUndo = computed(() => !!undoState.value && undoState.value.applied === answerPair())
watch(() => JSON.stringify(fields.value), value => {
  if (proposal.value && value !== proposalSource.value) proposal.value = null
})
function stripLabel(option: string) { return option.replace(/^\s*[A-H][.、．]\s*/, '') }
function changeType() {
  splitGeneration++
  proposal.value = null
  undoState.value = null
  fields.value.answer = fields.value.type === 2 ? [] : ''
  fields.value.options = [1, 2].includes(fields.value.type) ? (fields.value.options || ['', '']) : null
  if (imageTarget.value === 'answer' && ![4, 5].includes(fields.value.type)) imageTarget.value = 'content_full'
}
function removeOption(index: number) { fields.value.options.splice(index, 1); fields.value.answer = fields.value.type === 2 ? [] : '' }
async function previewSplit() {
  if (busy.value || props.disabled) return
  busy.value = true
  proposal.value = null
  const generation = ++splitGeneration
  const sid = props.sessionId, index = props.question.index, version = props.version
  const source = JSON.stringify(fields.value)
  const current = () => !disposed && generation === splitGeneration && props.sessionId === sid
    && props.question.index === index && props.version === version && source === JSON.stringify(fields.value)
  try {
    const response = await previewDocumentSolutionSplit(sid, version, index, JSON.parse(source), current)
    if (current()) { proposalSource.value = source; proposal.value = response.data.data }
  } catch (error: any) {
    if (current()) ElMessage.error(error.message || '无法确定分段，请人工核对答案与解析标题')
  } finally { if (!disposed && generation === splitGeneration) busy.value = false }
}
function applySplit() {
  if (busy.value || props.disabled || !proposal.value || JSON.stringify(fields.value) !== proposalSource.value) return
  const previous = { answer: fields.value.answer, explanation: fields.value.explanation }
  fields.value.answer = proposal.value.answer
  fields.value.explanation = proposal.value.explanation
  undoState.value = { ...previous, applied: answerPair() }
  proposal.value = null
}
function undoSplit() {
  if (busy.value || props.disabled || !canUndo.value || !undoState.value) return
  fields.value.answer = undoState.value.answer
  fields.value.explanation = undoState.value.explanation
  undoState.value = null
  proposal.value = null
}
async function run(markReviewed: boolean) {
  if (busy.value || props.disabled || (markReviewed && dirty.value)) return
  busy.value = true
  const sid = props.sessionId, index = props.question.index, version = props.version
  const current = () => !disposed && props.sessionId === sid && props.question.index === index
  try {
    const response = markReviewed ? await reviewDocumentQuestion(sid, version, index, current)
      : await saveDocumentDraft(sid, version, index, JSON.parse(JSON.stringify(fields.value)), current)
    if (current()) { emit('saved', response.data.data); ElMessage.success(markReviewed ? '已人工确认' : '修改已保存，请核验答案') }
  } catch (error: any) {
    if (current()) ElMessage.error(error.message || '保存失败，请重新载入草稿后核对')
  } finally { if (current()) busy.value = false }
}
function save() { return run(false) }
function review() { return run(true) }
</script>
<style scoped>
.document-review-editor { margin-top: 20px; border-top: 1px solid #ddd; padding-top: 12px; }
.review-options { width: 100%; }
.review-option-edit { display: flex; gap: 8px; margin-bottom: 8px; }
.review-actions { display: flex; gap: 8px; margin-top: 12px; }
.answer-preview { margin: 8px 0 18px; padding: 12px; border: 1px solid var(--el-border-color); border-radius: 6px; overflow-wrap: anywhere; }
.answer-preview p { margin: 0 0 8px; }
.split-actions { display: flex; gap: 8px; margin: 12px 0; }
.image-assignment { width: 100%; margin-bottom: 16px; padding: 12px; border: 1px solid var(--el-border-color); border-radius: 6px; box-sizing: border-box; }
.image-assignment-list { display: flex; flex-wrap: wrap; gap: 12px; }
.image-assignment-card { display: flex; flex-direction: column; align-items: center; gap: 6px; }
.image-assignment-card .el-image { width: 120px; height: 85px; }
</style>
