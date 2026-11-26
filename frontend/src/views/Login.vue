<template>
  <div class="login-container">
    <el-card class="login-card" shadow="always">
      <template #header>
        <div class="login-header">📚 题库管理系统</div>
      </template>
      <p v-if="route.query.reason === 'expired'" role="status">登录状态已失效，请重新登录。</p>
      <el-form ref="formRef" :model="form" :rules="rules" label-width="0" @submit.prevent="doLogin">
        <el-form-item prop="username">
          <el-input v-model="form.username" placeholder="用户名" size="large" />
        </el-form-item>
        <el-form-item prop="password">
          <el-input v-model="form.password" type="password" placeholder="密码" size="large" show-password @keyup.enter="doLogin" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" size="large" :loading="loading" @click="doLogin" style="width: 100%">
            登录
          </el-button>
        </el-form-item>
      </el-form>
      <div class="login-hint">管理员账号由部署者在首次启动时安全初始化</div>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onBeforeUnmount } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { loginAccount } from '@/api/auth'
import { establishAuthSession, isCurrentAuthIdentity, readAuthIdentity } from '@/utils/authSession'
import { loginReturnPath } from '@/utils/loginReturnPath'
import type { FormInstance, FormRules } from 'element-plus'

const router = useRouter()
const route = useRoute()
const formRef = ref<FormInstance>()
const loading = ref(false)
const request = new AbortController()
onBeforeUnmount(() => request.abort())

const form = reactive({
  username: '',
  password: '',
})

const rules: FormRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

async function doLogin() {
  if (loading.value) return
  loading.value = true
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid || request.signal.aborted) { loading.value = false; return }

  const identity = readAuthIdentity()
  const current = () => !request.signal.aborted && isCurrentAuthIdentity(identity)
  const destination = loginReturnPath(route.query.redirect)
  try {
    const res = await loginAccount(form.username, form.password, request.signal, current)
    if (!current()) return
    const data = res.data.data
    establishAuthSession(data.token.access_token, data.user)
    ElMessage.success(`欢迎回来, ${data.user.username}`)
    await router.replace(destination)
  } catch {
    // error message handled by interceptor
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}
</script>

<style scoped>
.login-container {
  display: flex;
  justify-content: center;
  align-items: center;
  min-height: 100vh;
  background: linear-gradient(135deg, var(--color-bg-base) 0%, var(--color-primary-light) 100%);
}
.login-card {
  width: 400px;
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
}
.login-header {
  text-align: center;
  font-size: var(--text-2xl);
  font-weight: 700;
  color: var(--color-text-primary);
}
.login-hint {
  text-align: center;
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  margin-top: var(--space-sm);
}
</style>
