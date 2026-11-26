<template>
  <el-dialog v-model="visible" title="题目详情" width="760px" @close="emit('close')">
    <div v-if="question" class="paper">
      <!-- 题干 -->
      <InlineQuestionText :text="question.content" :images="question.images || []" class="paper-text" />

      <!-- 选项 — 两列网格（含图片） -->
      <div v-if="question.options && question.options.length >= 2" class="paper-options">
        <div
          v-for="(opt, idx) in question.options"
          :key="idx"
          class="paper-opt"
        >
          <span class="opt-label">{{ labels[idx] }}.</span>
          <span class="opt-text">
            <InlineQuestionText :text="stripOptionLabel(opt)" :images="question.images || []" />
          </span>
        </div>
      </div>

      <!-- 答案 -->
      <div class="paper-answer">
        <span class="paper-label">答案：</span>
        <span v-if="question.answer_status === 'unknown' || question.answer == null" role="status">未知（待补全，不参与练习判分）</span>
        <template v-else-if="question.type === 3">
          <span :style="{ color: answerBool ? 'var(--color-success)' : 'var(--color-danger)' }">{{ answerBool ? '正确' : '错误' }}</span>
        </template>
        <AnswerText v-else :answer="question.answer" :images="question.images || []" />
      </div>

      <!-- 解析 -->
      <div v-if="question.explanation" class="paper-explanation">
        <span class="paper-label">解析：</span>
        <InlineQuestionText :text="question.explanation" :images="question.images || []" />
      </div>

      <!-- AI 解答 -->
      <div v-if="solution" class="paper-solution">
        <div class="solution-header">
          <span class="paper-label">🧠 AI 解答：</span>
          <el-button text size="small" @click="solution = ''">清除</el-button>
        </div>
        <MathText :text="solution" />
      </div>
      <div v-if="solveError" class="paper-solution" style="color: var(--color-danger)">
        {{ solveError }}
      </div>

      <!-- AI 分析结果 -->
      <div v-if="analysis" class="paper-analysis">
        <div class="solution-header">
          <span class="paper-label">🔍 知识点分析：</span>
          <el-button text size="small" @click="analysis = null">清除</el-button>
        </div>
        <div class="analysis-tags">
          <el-tag v-for="kp in analysis.knowledge_points" :key="kp" size="small" type="success" style="margin: 2px">
            📚 {{ kp }}
          </el-tag>
          <el-tag v-for="t in analysis.suggested_tags" :key="t" size="small" type="warning" style="margin: 2px">
            🏷️ {{ t }}
          </el-tag>
        </div>
        <div v-if="analysis.suggested_subject" style="margin-top: 6px; font-size: var(--text-base); color: var(--color-text-secondary)">
          📂 建议科目：{{ analysis.suggested_subject }}
        </div>
      </div>

      <!-- 元信息 -->
      <div class="paper-meta">
        <span>{{ typeName(question.type) }}</span>
        <el-divider direction="vertical" />
        <span>难度：</span>
        <el-rate :model-value="question.difficulty" :max="5" disabled size="small" style="display:inline-flex;vertical-align:middle" />
        <el-divider direction="vertical" />
        <span v-if="question.subject_name">{{ question.subject_name }}</span>
        <template v-if="question.tags?.length">
          <el-divider direction="vertical" />
          <el-tag v-for="t in question.tags" :key="t.id" size="small" type="info" style="margin-right:4px">{{ t.name }}</el-tag>
        </template>
      </div>
    </div>

    <template #footer>
      <el-button @click="visible = false">关 闭</el-button>
      <FavoriteButton v-if="question" :question-id="question.id" with-text />
      <el-button size="small" @click="shareVisible = true" plain>🔗 分享</el-button>
      <el-button size="small" @click="doAnalyze" :loading="analyzing2" plain>🔍 AI 分析</el-button>
      <el-button type="success" @click="doSolve" :loading="solving" plain>🧠 AI 解答</el-button>
      <el-button v-if="isBankAdmin()" type="primary" @click="openEdit">编 辑</el-button>
    </template>
  </el-dialog>
  <ShareDialog v-model="shareVisible" :question-id="questionId" />
</template>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { isBankAdmin } from '@/utils/bankPermissions'
import { getQuestion, type QuestionItem } from '@/api/questions'
import { solveQuestion } from '@/api/solve'
import { analyzeQuestion, type AnalyzeResult } from '@/api/analyze'
import ShareDialog from '@/components/ShareDialog.vue'
import MathText from '@/components/MathText.vue'
import AnswerText from '@/components/AnswerText.vue'
import InlineQuestionText from '@/components/InlineQuestionText.vue'
import FavoriteButton from '@/components/FavoriteButton.vue'
import { stripOptionLabel } from '@/utils/optionText'

const props = defineProps<{
  modelValue: boolean
  questionId: number | null
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  'edit': [id: number]
  'close': []
}>()

const visible = ref(props.modelValue)
watch(() => props.modelValue, val => { visible.value = val; if (val && props.questionId) load() })
watch(visible, val => emit('update:modelValue', val))

const question = ref<QuestionItem | null>(null)
const solving = ref(false)
const solution = ref('')
const solveError = ref('')
const shareVisible = ref(false)
const analyzing2 = ref(false)
const analysis = ref<AnalyzeResult | null>(null)
const labels = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H']
const typeNames: Record<number, string> = { 1: '单选题', 2: '多选题', 3: '判断题', 4: '填空题', 5: '简答题' }

function typeName(t: number) { return typeNames[t] || '未知' }

const answerBool = computed(() => {
  const a = question.value?.answer
  return a === true || a === '对' || a === 'true'
})



async function load() {
  if (!props.questionId) return
  try {
    const res = await getQuestion(props.questionId)
    question.value = res.data.data
    solution.value = ''
    solveError.value = ''
  } catch { /* handled */ }
}

async function doSolve() {
  if (!props.questionId) return
  solving.value = true
  solveError.value = ''
  solution.value = ''
  try {
    const res = await solveQuestion(props.questionId)
    solution.value = res.data.data.solution
  } catch (e: any) {
    solveError.value = e?.message || e?.response?.data?.msg || 'AI 解答失败'
  } finally {
    solving.value = false
  }
}

async function doAnalyze() {
  if (!props.questionId) return
  analyzing2.value = true
  try {
    const res = await analyzeQuestion(props.questionId)
    analysis.value = res.data.data
  } catch (e: any) {
    ElMessage.error(e?.message || e?.response?.data?.msg || '分析失败')
  } finally {
    analyzing2.value = false
  }
}

function openEdit() {
  if (!isBankAdmin()) return
  if (!props.questionId) return
  visible.value = false
  emit('edit', props.questionId)
}
</script>

<style scoped>
.paper { font-size: var(--text-md); line-height: 2; color: var(--color-text-primary); }
.paper-text { white-space: pre-wrap; word-break: break-word; }

.paper-img-wrap { margin: var(--space-md) 0; text-align: center; }
.paper-img { max-width: 100%; height: auto; border: 1px solid var(--color-border); border-radius: var(--radius-sm); background: var(--color-bg-base); }

.paper-options {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--space-sm) var(--space-2xl);
  margin: var(--space-md) 0;
  padding: var(--space-sm) 0;
}
.paper-opt { display: flex; align-items: flex-start; gap: 6px; }
.opt-label { font-weight: 700; color: var(--color-text-primary); min-width: 24px; line-height: 2; }
.opt-text { color: var(--color-text-primary); line-height: 2; }
.opt-img { max-width: 100%; height: auto; border: 1px solid var(--color-border); border-radius: 3px; background: var(--color-bg-base); margin: 2px 0; }

.paper-answer { margin-top: var(--space-lg); padding-top: var(--space-md); border-top: 1px dashed var(--color-border); }
.paper-label { font-weight: 700; color: var(--color-text-primary); }

.paper-explanation { margin-top: var(--space-sm); padding: var(--space-md); background: var(--color-bg-hover); border-radius: var(--radius-sm); line-height: 1.8; }

.paper-solution {
  margin-top: var(--space-lg); padding: var(--space-md) var(--space-lg);
  background: var(--color-success-light); border: 1px solid var(--color-success);
  border-radius: var(--radius-md); line-height: 1.9;
}
.solution-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: var(--space-sm); }

.paper-meta {
  margin-top: var(--space-lg); padding-top: var(--space-md);
  border-top: 1px solid var(--color-border-light);
  font-size: var(--text-base); color: var(--color-text-tertiary);
  display: flex; align-items: center; flex-wrap: wrap;
}
</style>
