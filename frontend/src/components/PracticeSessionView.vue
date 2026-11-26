<template>
  <div class="session-view">
    <!-- 顶部进度条 -->
    <div class="session-header">
      <el-button class="quit-button" @click="$emit('quit')">← 退出练习</el-button>
      <div v-if="progressReady" class="progress-info">
        <el-progress
          :percentage="progress.total > 0 ? Math.round(progress.answered / progress.total * 100) : 0"
          :stroke-width="8"
          :color="progressColor"
          style="flex:1; max-width: 360px"
        />
        <span class="progress-text">
          {{ progress.answered }} / {{ progress.total }}
          <span v-if="progress.answered > 0"> · {{ progress.accuracy }}% 正确</span>
        </span>
      </div>
      <span v-else class="progress-info">进度待同步</span>
      <span class="mode-badge">{{ modeLabel }}</span>
    </div>

    <el-alert v-if="skippedCount > 0" :title="`已跳过 ${skippedCount} 道答案未知或已不可用的题目，不计入判分。`"
      type="warning" :closable="false" style="margin-bottom: 16px" />
    <!-- 完成界面 -->
    <div v-if="completed" class="completed-card">
      <div class="completed-icon">🎉</div>
      <h2>练习完成！</h2>
      <div class="result-grid">
        <div class="result-item">
          <span class="result-value">{{ progress.total }}</span>
          <span class="result-label">总题数</span>
        </div>
        <div class="result-item">
          <span class="result-value">{{ progress.answered }}</span>
          <span class="result-label">已答</span>
        </div>
        <div class="result-item">
          <span class="result-value green">{{ progress.correct }}</span>
          <span class="result-label">正确</span>
        </div>
        <div class="result-item">
          <span class="result-value red">{{ progress.answered - progress.correct }}</span>
          <span class="result-label">错误</span>
        </div>
        <div class="result-item">
          <span class="result-value accent">{{ progress.accuracy }}%</span>
          <span class="result-label">正确率</span>
        </div>
      </div>
      <p v-if="unanswered > 0" class="settle-note">
        已答 {{ progress.answered }} 题，未答 {{ unanswered }} 题；本次按已答题结算，未答不计分。
      </p>
      <el-button type="primary" size="large" @click="$emit('quit')">返回</el-button>
    </div>

    <div v-else-if="loadError" class="loading-state" role="alert">
      <p>{{ loadError }}</p>
      <el-button type="primary" @click="loadQuestion">重新加载题目</el-button>
    </div>

    <!-- 答题界面 -->
    <div v-else-if="currentQuestion" class="question-area">
      <el-alert v-if="pendingSubmission && !submitting" title="上次提交结果尚未确认，请重试提交。"
        type="warning" :closable="false" style="margin-bottom: 16px" />
      <!-- 题目卡片 -->
      <div class="question-card">
        <div class="q-header">
          <el-tag size="small" type="info">{{ typeName(currentQuestion.type) }}</el-tag>
          <el-tag size="small" :type="diffType(currentQuestion.difficulty)">{{ diffName(currentQuestion.difficulty) }}</el-tag>
          <span v-if="currentQuestion.subject_name" class="q-subject">{{ currentQuestion.subject_name }}</span>
          <span class="q-number">第 {{ questionNumber }} 题</span>
        </div>

        <!-- 题目内容：图片按 {{img:N}} 占位符位置内联渲染，公式走 KaTeX -->
        <div class="q-content">
          <InlineQuestionText :text="currentQuestion.content" :images="currentQuestion.images || []" />
        </div>

        <!-- 题干无占位符引用时，平铺展示题目图片 -->
        <div v-if="!hasInlineImages && currentQuestion.images?.length" class="q-images">
          <img
            v-for="(img, i) in currentQuestion.images"
            :key="i"
            :src="fixImagePath(img)"
            class="q-img"
            @error="(e) => (e.target as HTMLImageElement).style.display = 'none'"
          />
        </div>

        <!-- 选项 -->
        <div v-if="currentQuestion.options?.length" class="q-options">
          <div
            v-for="(opt, i) in currentQuestion.options"
            :key="i"
            :class="['option-item', {
              selected: isOptionSelected(i),
              correct: showFeedback && isCorrectOption(i),
              wrong: showFeedback && isOptionSelected(i) && !isCorrectOption(i),
            }]"
            @click="!showFeedback && selectOption(i)"
          >
            <span class="option-label">{{ optionLabel(i) }}.</span>
            <span class="option-text"><InlineQuestionText :text="stripOptionLabel(opt)" :images="currentQuestion.images || []" /></span>
            <span v-if="showFeedback && isCorrectOption(i)" class="option-icon">✓</span>
            <span v-else-if="showFeedback && isOptionSelected(i) && !isCorrectOption(i)" class="option-icon wrong">✗</span>
          </div>
        </div>

        <!-- 判断题 -->
        <div v-else-if="currentQuestion.type === 3" class="tf-options">
          <el-button
            :type="tfSelected === true ? 'primary' : 'default'"
            :class="{ correct: showFeedback && feedbackAnswer === true, wrong: showFeedback && tfSelected === true && feedbackAnswer !== true }"
            size="large"
            @click="!showFeedback && selectTF(true)"
            :disabled="showFeedback || loading || submitting || !!pendingSubmission"
          >✓ 正确</el-button>
          <el-button
            :type="tfSelected === false ? 'primary' : 'default'"
            :class="{ correct: showFeedback && feedbackAnswer === false, wrong: showFeedback && tfSelected === false && feedbackAnswer !== false }"
            size="large"
            @click="!showFeedback && selectTF(false)"
            :disabled="showFeedback || loading || submitting || !!pendingSubmission"
          >✗ 错误</el-button>
        </div>

        <!-- 填空/简答 -->
        <div v-else class="text-answer">
          <el-input
            v-model="textAnswer"
            type="textarea"
            :rows="currentQuestion.type === 4 ? 2 : 4"
            :placeholder="currentQuestion.type === 4 ? '请输入答案...' : '请输入你的答案...'"
            :disabled="showFeedback || loading || submitting || !!pendingSubmission"
          />
        </div>
      </div>

      <!-- 反馈卡片 -->
      <div v-if="showFeedback" class="feedback-card" :class="{ correct: lastResult?.is_correct, wrong: !lastResult?.is_correct }">
        <div class="feedback-header">
          <span class="feedback-icon">{{ lastResult?.is_correct ? '✅' : '❌' }}</span>
          <span class="feedback-text">{{ lastResult?.is_correct ? '回答正确！' : '回答错误' }}</span>
        </div>
        <div class="feedback-answer" v-if="!lastResult?.is_correct">
          <strong>正确答案：</strong><AnswerText :answer="feedbackAnswer" :images="feedbackImages" />
        </div>
        <div class="feedback-explanation" v-if="lastResult?.explanation">
          <strong>解析：</strong><InlineQuestionText :text="lastResult.explanation" :images="feedbackImages" />
        </div>
        <div class="feedback-actions">
          <el-button v-if="lastResult && !lastResult.is_correct"
            type="danger" plain :loading="addingWrongBook" :disabled="wrongBookAdded"
            class="wrong-book-add" @click="addToWrongBook">
            {{ wrongBookAdded ? '已在错题本' : '加入错题本' }}
          </el-button>
          <el-button type="primary" @click="nextQuestion" :loading="loading" class="next-btn">
            {{ progress.answered >= progress.total ? '查看结果' : '下一题 →' }}
          </el-button>
        </div>
      </div>

      <!-- 提交按钮（未显示反馈时） -->
      <div v-if="!showFeedback && hasAnswer" class="submit-area">
        <el-button type="primary" size="large" @click="doSubmit" :loading="submitting" :disabled="loading">
          {{ pendingSubmission ? '重试提交' : '提交答案' }}
        </el-button>
      </div>
      <el-button v-if="!showFeedback && unavailableAnswer" @click="nextQuestion" :loading="loading" :disabled="submitting || !!pendingSubmission">重新加载下一题</el-button>

      <div class="session-actions">
        <span class="session-actions-hint">结束后按已答题结算，未答题目不计分</span>
        <el-button type="danger" class="end-practice" :loading="ending"
          :disabled="submitting || loading || !!pendingSubmission" @click="endPractice">
          结束练习
        </el-button>
      </div>
    </div>

    <!-- 加载中 -->
    <div v-else class="loading-state">
      <el-icon class="is-loading"><svg>...</svg></el-icon>
      <p>加载题目中...</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  getNextQuestion, submitAnswer, finishPracticeSession,
  type QuestionData, type AnswerResult, type PracticeProgress,
} from '@/api/practice'
import { addWrongBookItem } from '@/api/wrongBook'
import InlineQuestionText from '@/components/InlineQuestionText.vue'
import AnswerText from '@/components/AnswerText.vue'
import { stripOptionLabel } from '@/utils/optionText'

const props = defineProps<{ sessionId: number; mode: string }>()
const emit = defineEmits<{ quit: [] }>()

// State
const currentQuestion = ref<QuestionData | null>(null)
const showFeedback = ref(false)
const lastResult = ref<AnswerResult | null>(null)
const loading = ref(false)
const submitting = ref(false)
const completed = ref(false)
const ending = ref(false)
const addingWrongBook = ref(false)
const wrongBookAdded = ref(false)
const loadError = ref('')
const progressReady = ref(false)
const questionNumber = ref(1)

// Answer state
const selectedOptions = ref<Set<number>>(new Set())
const tfSelected = ref<boolean | null>(null)
const textAnswer = ref('')

const progress = reactive({
  total: 0,
  answered: 0,
  correct: 0,
  accuracy: 0,
})
const unanswered = computed(() => Math.max(0, progress.total - progress.answered))

// 判分后由后端返回的正确答案（答题过程中不下发答案，防作弊）
const feedbackAnswer = computed(() => lastResult.value?.correct_answer)
const feedbackImages = computed(() => lastResult.value?.images ?? currentQuestion.value?.images ?? [])

// 当前题开始作答的时间（用于统计答题耗时）
let questionStartedAt = 0
const skippedCount = ref(0)
const unavailableAnswer = ref(false)
const pendingSubmission = ref<{ questionId: number; answer: any; timeSpentMs: number; id: string } | null>(null)

function submissionId() {
  // getRandomValues is also available on local-network HTTP pages.
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
}

function fixImagePath(src: string): string {
  return src && !/^(?:https?:|blob:|data:|\/)/.test(src) ? '/uploads/' + src : src
}
// Check all fields, so option/source-review pictures cannot appear in the pre-answer gallery.
const hasInlineImages = computed(() => {
  const q = currentQuestion.value
  return q?.has_image_references || [q?.content || '', ...(q?.options || []), q?.explanation || ''].some(text => /\{\{img:\d+\}\}/.test(text))
})

const modeLabel = computed(() => {
  return { random: '随机抽题', sequential: '顺序刷题', wrong_book: '错题重做' }[props.mode] ?? props.mode
})

const progressColor = computed(() => {
  if (progress.accuracy >= 80) return 'var(--color-success)'
  if (progress.accuracy >= 60) return 'var(--color-warning)'
  return 'var(--color-danger)'
})

const hasAnswer = computed(() => {
  if (!currentQuestion.value) return false
  const t = currentQuestion.value.type
  if (t === 3) return tfSelected.value !== null
  if (t === 1) return selectedOptions.value.size === 1
  if (t === 2) return selectedOptions.value.size > 0
  if (t === 4 || t === 5) return textAnswer.value.trim() !== ''
  return false
})

// Load first question
onMounted(() => loadQuestion())

function syncProgress(session: PracticeProgress) {
  progress.total = session.total_questions
  progress.answered = session.answered_count
  progress.correct = session.correct_count
  progress.accuracy = session.accuracy
  skippedCount.value = session.skipped_count ?? 0
  progressReady.value = true
}

async function loadQuestion() {
  if (loading.value || submitting.value || pendingSubmission.value) return
  loading.value = true
  loadError.value = ''
  currentQuestion.value = null
  wrongBookAdded.value = false
  try {
    const res = await getNextQuestion(props.sessionId)
    const data = res.data.data!
    syncProgress(data.session)
    if (data.completed) {
      completed.value = true
    } else {
      currentQuestion.value = data.current_question!
      questionNumber.value = progress.answered + 1
      questionStartedAt = Date.now()
    }
  } catch (e: any) {
    loadError.value = e.message || e.response?.data?.msg || '加载题目失败，请重试'
  } finally {
    loading.value = false
  }
}

// Answer selection
function isOptionSelected(i: number) { return selectedOptions.value.has(i) }
function isCorrectOption(i: number) {
  if (!showFeedback.value) return false
  const labels = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H']
  const correct = feedbackAnswer.value
  if (typeof correct === 'string') {
    if (correct.includes(',')) {
      return correct.split(',').map((s: string) => s.trim().toUpperCase()).includes(labels[i])
    }
    return labels[i] === correct.trim().toUpperCase()
  }
  if (Array.isArray(correct)) {
    return correct.map((s: string) => String(s).trim().toUpperCase()).includes(labels[i])
  }
  return false
}

function selectOption(i: number) {
  if (loading.value || submitting.value || pendingSubmission.value) return
  const t = currentQuestion.value?.type
  if (t === 1) {
    selectedOptions.value = new Set([i]) // Single choice
  } else if (t === 2) {
    const s = new Set(selectedOptions.value)
    s.has(i) ? s.delete(i) : s.add(i) // Multi choice toggle
    selectedOptions.value = s
  }
}

function selectTF(val: boolean) {
  if (loading.value || submitting.value || pendingSubmission.value) return
  tfSelected.value = val
}
function optionLabel(i: number) { return String.fromCharCode(65 + i) }


// Submit
async function doSubmit() {
  if (!currentQuestion.value || loading.value || submitting.value || showFeedback.value || !hasAnswer.value) return
  let answer: any
  const t = currentQuestion.value.type
  if (t === 3) {
    answer = tfSelected.value
  } else if (t === 1) {
    const labels = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H']
    answer = labels[Array.from(selectedOptions.value)[0]]
  } else if (t === 2) {
    const labels = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H']
    answer = Array.from(selectedOptions.value).map(i => labels[i])
  } else {
    answer = textAnswer.value.trim()
  }

  submitting.value = true
  unavailableAnswer.value = false
  try {
    if (!pendingSubmission.value) {
      pendingSubmission.value = { questionId: currentQuestion.value.id, answer,
        timeSpentMs: questionStartedAt ? Date.now() - questionStartedAt : 0, id: submissionId() }
    }
    const pending = pendingSubmission.value
    const res = await submitAnswer(props.sessionId, pending.questionId, pending.answer, pending.timeSpentMs, pending.id)
    lastResult.value = res.data.data!
    syncProgress(lastResult.value!.session)
    pendingSubmission.value = null
    showFeedback.value = true
  } catch (e: any) {
    ElMessage.error(e.message || e.response?.data?.msg || '提交失败')
    const status = e.response?.status
    if (status && status < 500 && status !== 408) pendingSubmission.value = null
    unavailableAnswer.value = status === 400 || status === 409
  } finally {
    submitting.value = false
  }
}

async function nextQuestion() {
  if (loading.value || submitting.value || pendingSubmission.value) return
  unavailableAnswer.value = false
  pendingSubmission.value = null
  wrongBookAdded.value = false
  const wasCompleted = lastResult.value?.session.is_completed

  // Reset
  showFeedback.value = false
  lastResult.value = null
  selectedOptions.value = new Set()
  tfSelected.value = null
  textAnswer.value = ''

  if (wasCompleted) {
    completed.value = true
    return
  }

  await loadQuestion()
}

async function addToWrongBook() {
  if (!currentQuestion.value || addingWrongBook.value || wrongBookAdded.value) return
  addingWrongBook.value = true
  try {
    const response = await addWrongBookItem(currentQuestion.value.id)
    wrongBookAdded.value = true
    ElMessage.success(response.data.data?.created ? '已加入错题本' : '这道题已在错题本中')
  } catch (e: any) {
    ElMessage.error(e?.message || '加入错题本失败')
  } finally {
    addingWrongBook.value = false
  }
}

async function endPractice() {
  if (ending.value || submitting.value || loading.value || pendingSubmission.value) return
  try {
    await ElMessageBox.confirm(
      '结束后将按已答题结算，未答题目不计分，且不能继续作答。',
      '结束练习',
      {
        type: 'warning',
        confirmButtonText: '结束并结算',
        cancelButtonText: '继续练习',
        distinguishCancelAndClose: true,
      },
    )
  } catch {
    return
  }
  ending.value = true
  try {
    const res = await finishPracticeSession(props.sessionId)
    syncProgress(res.data.data!)
    completed.value = true
    showFeedback.value = false
    lastResult.value = null
    currentQuestion.value = null
    pendingSubmission.value = null
    unavailableAnswer.value = false
  } catch (e: any) {
    ElMessage.error(e.message || e.response?.data?.msg || '结束练习失败')
  } finally {
    ending.value = false
  }
}

// Helpers
function typeName(t: number) {
  return { 1: '单选', 2: '多选', 3: '判断', 4: '填空', 5: '简答' }[t] ?? ''
}
function diffName(d: number) {
  return { 1: '容易', 2: '较易', 3: '中等', 4: '较难', 5: '困难' }[d] ?? ''
}
function diffType(d: number): 'success' | 'warning' | 'danger' | 'info' {
  const map: Record<number, 'success' | 'warning' | 'danger' | 'info'> = { 1: 'success', 2: 'info', 3: 'warning', 4: 'danger', 5: 'danger' }
  return map[d] ?? 'info'
}
</script>

<style scoped>
.session-view {
  max-width: 800px;
  margin: 0 auto;
}

/* Header */
.session-header {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 12px 0;
  margin-bottom: 20px;
}
.progress-info {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: 1;
}
.progress-text { font-size: var(--text-base); color: var(--color-text-secondary); white-space: nowrap; }
.mode-badge {
  padding: 4px 12px;
  background: var(--color-primary-light);
  color: var(--color-primary);
  border-radius: 20px;
  font-size: var(--text-base);
  font-weight: 500;
}
.quit-button {
  height: 34px;
  padding: 0 12px;
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-bg-surface);
  color: var(--color-text-secondary);
  box-shadow: 0 1px 2px rgba(16, 24, 40, .05);
  transition: border-color .15s ease, color .15s ease, background .15s ease, transform .1s ease;
}
.quit-button:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
  background: var(--color-primary-light);
}
.quit-button:active { transform: translateY(1px); }
.quit-button:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 2px; }

/* Question card */
.question-card {
  background: var(--color-bg-surface);
  border-radius: 12px;
  padding: 28px;
  box-shadow: 0 1px 3px rgba(0,0,0,.06);
  margin-bottom: 16px;
}
.q-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 20px;
  flex-wrap: wrap;
}
.q-subject { color: var(--color-text-secondary); font-size: var(--text-base); }
.q-number { margin-left: auto; font-size: var(--text-md); color: var(--color-text-tertiary); }

.q-content {
  font-size: 18px;
  line-height: 1.8;
  color: var(--color-text-primary);
  margin-bottom: 20px;
}
.q-inline-img {
  max-width: 80%;
  max-height: 260px;
  display: block;
  margin: 10px auto;
  border: 1px solid var(--color-border);
  border-radius: 8px;
}

.q-images { margin-bottom: 16px; }
.q-img { max-width: 100%; max-height: 300px; border-radius: 8px; }

.q-options { display: flex; flex-direction: column; gap: 8px; }
.option-item {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 16px;
  border: 2px solid var(--color-border);
  border-radius: 10px;
  cursor: pointer;
  transition: all .15s;
}
.option-item:hover { border-color: var(--color-primary); background: var(--color-bg-base); }
.option-item.selected { border-color: var(--color-primary); background: var(--color-primary-light); }
.option-item.correct { border-color: var(--color-success); background: var(--color-success-light); }
.option-item.wrong { border-color: var(--color-danger); background: var(--color-danger-light); }
.option-label {
  width: 32px; height: 32px;
  display: flex; align-items: center; justify-content: center;
  background: var(--color-bg-hover); border-radius: 50%;
  font-weight: 700; font-size: var(--text-md); color: var(--color-text-secondary);
  flex-shrink: 0;
}
.option-item.selected .option-label { background: var(--color-primary); color: #fff; }
.option-item.correct .option-label { background: var(--color-success); color: #fff; }
.option-item.wrong .option-label { background: var(--color-danger); color: #fff; }
.option-text { font-size: 16px; flex: 1; }
.option-icon { font-size: 18px; color: var(--color-success); font-weight: 700; }
.option-icon.wrong { color: var(--color-danger); }

.tf-options { display: flex; gap: 24px; justify-content: center; margin: 20px 0; }
.tf-options .el-button { width: 140px; height: 56px; font-size: 18px; }
.tf-options .correct { border-color: var(--color-success) !important; background: var(--color-success-light) !important; }
.tf-options .wrong { border-color: var(--color-danger) !important; background: var(--color-danger-light) !important; }

.text-answer { margin-top: 12px; }

/* Feedback */
.feedback-card {
  background: var(--color-bg-surface);
  border-radius: 12px;
  padding: 24px;
  box-shadow: 0 1px 3px rgba(0,0,0,.06);
  border-left: 4px solid var(--color-border);
}
.feedback-card.correct { border-left-color: var(--color-success); }
.feedback-card.wrong { border-left-color: var(--color-danger); }
.feedback-header { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; }
.feedback-icon { font-size: 24px; }
.feedback-text { font-size: 18px; font-weight: 600; }
.feedback-card.correct .feedback-text { color: var(--color-success); }
.feedback-card.wrong .feedback-text { color: var(--color-danger); }
.feedback-answer, .feedback-explanation {
  margin-bottom: 10px;
  font-size: 15px;
  line-height: 1.7;
  color: var(--color-text-primary);
}
.feedback-actions { display: flex; align-items: center; gap: 10px; margin-top: 12px; }
.next-btn { margin-top: 12px; }
.feedback-actions .next-btn { margin-top: 0; }

.submit-area { text-align: center; margin-top: 20px; }

/* Early finish: settle only the recorded answers. */
.session-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-top: 18px;
  padding-top: 16px;
  border-top: 1px dashed var(--color-border-light);
}
.session-actions-hint { color: var(--color-text-tertiary); font-size: var(--text-xs); line-height: 1.5; }
.end-practice {
  height: 42px;
  padding: 0 24px;
  border-radius: 8px;
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(16, 24, 40, .08);
}
.end-practice:active { transform: translateY(1px); }

/* Completed */
.completed-card {
  text-align: center;
  background: var(--color-bg-surface);
  border-radius: 12px;
  padding: 48px;
  box-shadow: 0 1px 3px rgba(0,0,0,.06);
}
.completed-icon { font-size: 64px; margin-bottom: 12px; }
.completed-card h2 { margin: 0 0 28px; font-size: 24px; }
.result-grid { display: flex; justify-content: center; flex-wrap: wrap; gap: 20px 40px; margin-bottom: 32px; }
.result-item { text-align: center; }
.result-value { display: block; font-size: 28px; font-weight: 700; color: var(--color-text-primary); }
.result-value.green { color: var(--color-success); }
.result-value.red { color: var(--color-danger); }
.result-value.accent { color: var(--color-primary); }
.result-label { font-size: var(--text-base); color: var(--color-text-tertiary); margin-top: 2px; }
.settle-note { margin: -8px 0 24px; color: var(--color-text-tertiary); font-size: var(--text-sm); }

.loading-state { text-align: center; padding: 80px 0; color: var(--color-text-tertiary); }
</style>
