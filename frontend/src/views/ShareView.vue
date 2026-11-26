<template>
  <div class="share-view">
    <div class="share-card" v-if="question && !error && (!needPassword || verified)">
      <div class="share-header">
        <span class="type-badge">{{ question?.type_name }}</span>
        <span style="color: var(--color-text-tertiary); font-size: var(--text-base)">📚 题库管理系统</span>
      </div>

      <div class="share-content">
        <InlineQuestionText :text="question.content" :images="images" />
      </div>

      <div v-if="question?.options?.length" class="share-options">
        <div v-for="(opt, i) in question.options" :key="i" class="share-opt">
          <span>{{ String.fromCharCode(65 + i) }}. </span>
          <InlineQuestionText :text="stripOptionLabel(opt)" :images="images" />
        </div>
      </div>

      <el-divider />

      <div class="share-answer" v-if="showAnswer">
        <div class="answer-label">答案</div>
        <div class="answer-value"><AnswerText :answer="question.answer" :images="images" /></div>
        <div v-if="question?.explanation" class="answer-explanation">
          <b>解析：</b><InlineQuestionText :text="question.explanation" :images="images" />
        </div>
      </div>
      <el-button v-else type="primary" :loading="revealing" @click="revealAnswer" style="margin-top: 12px">
        查看答案
      </el-button>
      <p v-if="answerError" role="alert">{{ answerError }}</p>
    </div>

    <div class="share-card" v-else-if="needPassword && !error">
      <h3>🔒 需要密码</h3>
      <div style="margin: 16px 0">
        <el-input v-model="inputPassword" placeholder="请输入访问密码" show-password @keyup.enter="doVerify" />
      </div>
      <el-button type="primary" :loading="verifying" @click="doVerify" style="width: 100%">
        验证
      </el-button>
      <div v-if="verifyError" style="color: var(--color-danger); font-size: var(--text-base); margin-top: 8px; text-align: center">
        {{ verifyError }}
      </div>
    </div>

    <div class="share-card" v-if="error">
      <h3>😕 {{ error }}</h3>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { getSharedQuestion, verifySharePassword, type SharedQuestionResponse } from '@/api/share'
import InlineQuestionText from '@/components/InlineQuestionText.vue'
import AnswerText from '@/components/AnswerText.vue'
import { stripOptionLabel } from '@/utils/optionText'

const route = useRoute()
const token = route.params.token as string

const question = ref<SharedQuestionResponse | null>(null)
const images = computed(() => (question.value?.images || []).map(image => image || undefined))
const needPassword = ref(false)
const showAnswer = ref(false)
const revealing = ref(false)
const answerError = ref('')
const verified = ref(false)
const inputPassword = ref('')
const verifying = ref(false)
const verifyError = ref('')
const error = ref('')



function errorMessage(cause: unknown, fallback: string): string {
  return cause instanceof Error ? cause.message : fallback
}

onMounted(async () => {
  try {
    const res = await getSharedQuestion(token)
    const data = res.data.data
    if (data.need_password) {
      needPassword.value = true
      question.value = data
    } else {
      question.value = data
      verified.value = true
    }
  } catch (e: unknown) {
    error.value = errorMessage(e, '加载失败')
  }
})

async function doVerify() {
  if (!inputPassword.value) return
  verifying.value = true
  verifyError.value = ''
  try {
    const res = await verifySharePassword(token, inputPassword.value)
    question.value = res.data.data
    verified.value = true
  } catch (e: unknown) {
    verifyError.value = errorMessage(e, '密码错误')
  } finally {
    verifying.value = false
  }
}
async function revealAnswer() {
  if (revealing.value) return
  revealing.value = true
  answerError.value = ''
  try {
    // Answers may first load long after the initial image capabilities expire.
    // Revalidate the live link and obtain fresh URLs before showing those images.
    const res = needPassword.value
      ? await verifySharePassword(token, inputPassword.value)
      : await getSharedQuestion(token)
    const data = res.data.data
    question.value = data
    if (data.need_password) {
      needPassword.value = true
      verified.value = false
      inputPassword.value = ''
      return
    }
    verified.value = true
    showAnswer.value = true
  } catch (cause: unknown) {
    answerError.value = errorMessage(cause, '重新验证失败，请重试')
  } finally {
    revealing.value = false
  }
}
</script>

<style scoped>
.share-view {
  display: flex; justify-content: center; align-items: center;
  min-height: 100vh; background: var(--color-bg-base); padding: 20px;
}
.share-card {
  background: var(--color-bg-surface); border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg); padding: 24px 32px; max-width: 640px; width: 100%;
}
.share-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; }
.type-badge { font-size: var(--text-sm); padding: 2px 8px; border-radius: var(--radius-sm); background: var(--color-primary-light); color: var(--color-primary); }
.share-content { font-size: 16px; line-height: 2; color: var(--color-text-primary); margin-bottom: 12px; }
.share-options { margin: 8px 0; }
.share-opt { padding: 6px 12px; line-height: 1.8; color: var(--color-text-secondary); }
.answer-label { font-weight: 700; font-size: var(--text-md); margin-bottom: 4px; color: var(--color-text-primary); }
.answer-value { font-size: var(--text-md); color: var(--color-success); font-weight: 600; }
.answer-explanation { margin-top: 12px; padding: 12px; background: var(--color-bg-hover); border-radius: var(--radius-sm); font-size: var(--text-md); line-height: 1.8; color: var(--color-text-secondary); }
</style>
