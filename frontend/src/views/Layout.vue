<template>
  <div class="app-layout">
    <!-- 分类面板：只在题库页出现（非题库页自动收起，内容区变宽），也可手动收起 -->
    <el-aside v-if="categoryVisible && categoryOpen" class="app-sidebar">
      <div class="sidebar-logo">
        <span class="logo-icon">📚</span>
        <span class="sidebar-title">分类筛选</span>
        <button class="panel-toggle" title="收起分类面板" aria-label="收起分类面板"
          data-testid="collapse-category" @click="setCategoryOpen(false)">«</button>
      </div>
      <div class="sidebar-content">
        <SubjectTree :refresh-key="refreshKey" />
      </div>
    </el-aside>

    <!-- 主区域 -->
    <div class="app-main">
      <el-header class="app-header">
        <button v-if="categoryVisible && !categoryOpen" class="panel-toggle open"
          title="展开分类面板" aria-label="展开分类面板" data-testid="expand-category"
          @click="setCategoryOpen(true)">☰</button>
        <div class="header-brand">📚 题库管理系统</div>

        <!-- 主导航：页面跳转与动作彻底分开 -->
        <nav class="main-nav" data-testid="main-nav">
          <router-link to="/questions" class="nav-link">
            <el-icon aria-hidden="true"><Collection /></el-icon><span>题库</span>
          </router-link>
          <router-link to="/favorites" class="nav-link">
            <el-icon aria-hidden="true"><Star /></el-icon><span>收藏</span>
          </router-link>
          <router-link to="/papers" class="nav-link">
            <el-icon aria-hidden="true"><Document /></el-icon><span>试卷</span>
          </router-link>
          <router-link to="/practice" class="nav-link">
            <el-icon aria-hidden="true"><EditPen /></el-icon><span>练习</span>
          </router-link>
          <router-link to="/wrong-book" class="nav-link">
            <el-icon aria-hidden="true"><Notebook /></el-icon><span>错题本</span>
          </router-link>
          <router-link to="/stats" class="nav-link">
            <el-icon aria-hidden="true"><DataAnalysis /></el-icon><span>统计</span>
          </router-link>
          <router-link v-if="isBankAdmin()" to="/batch-import" class="nav-link">
            <el-icon aria-hidden="true"><Upload /></el-icon><span>批量导入</span>
          </router-link>
        </nav>

        <div class="header-spacer"></div>

        <!-- 高频动作留在顶栏 -->
        <el-button v-if="isBankAdmin()" size="small" type="primary" class="header-btn"
          @click="openAdminDialog('importDialog')">
          <el-icon><Upload /></el-icon> 导入
        </el-button>
        <el-button size="small" type="success" :disabled="userId === 0" class="header-btn"
          @click="visible.exportDialog = true">
          <el-icon><Download /></el-icon> 导出
        </el-button>
        <el-button v-if="isBankAdmin()" size="small" type="primary" plain class="header-btn"
          @click="openCreateForm">
          <el-icon><Plus /></el-icon> 新建题目
        </el-button>

        <!-- 低频动作收进「更多」，不再与导航抢位置 -->
        <el-dropdown trigger="click" @command="onMoreCommand">
          <el-button size="small" class="header-btn" data-testid="more-actions">更多 ▾</el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item v-if="isBankAdmin()" command="exchangeDialog">题库包</el-dropdown-item>
              <el-dropdown-item command="tagManager">标签</el-dropdown-item>
              <el-dropdown-item v-if="isBankAdmin()" command="formulaAudit">公式体检</el-dropdown-item>
              <el-dropdown-item v-if="isBankAdmin()" command="backupManager">备份</el-dropdown-item>
              <el-dropdown-item v-if="isBankAdmin()" command="importHistory">记录</el-dropdown-item>
              <el-dropdown-item command="settings">设置</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>

        <el-divider direction="vertical" />
        <span class="user-name" v-if="userName">{{ userName }}</span>
        <el-button text size="small" type="danger" @click="doLogout">退出</el-button>
      </el-header>

      <!-- Page Content with transition -->
      <div class="app-content">
        <router-view v-slot="{ Component }">
          <transition name="fade-slide" mode="out-in">
            <component :is="Component" />
          </transition>
        </router-view>
      </div>
    </div>

    <!-- Global Dialogs -->
    <TagManager v-model:visible="visible.tagManager" />
    <BackupPanel v-if="isBankAdmin()" v-model:visible="visible.backupManager" />
    <ImportHistoryDialog v-if="isBankAdmin()" v-model:visible="visible.importHistory" />
    <ImportDialog v-if="isBankAdmin()" v-model:visible="visible.importDialog" @imported="onImported" />
    <ExchangeImportDialog v-if="isBankAdmin()" v-model:visible="visible.exchangeDialog" @imported="onImported" />
    <ExportDialog
      v-if="userId > 0"
      :key="userId"
      :user-id="userId"
      v-model:visible="visible.exportDialog"
      :filters="exportFilters"
      :selected-ids="appStore.selectedQuestionIds"
      :semantic-ids="appStore.searchMode === 'semantic' ? appStore.semanticResultIds : undefined"
    />
    <QuestionForm v-if="isBankAdmin()" v-model:visible="visible.questionForm" :question-id="editingQuestionId" @saved="onQuestionSaved" />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, provide, onMounted, onBeforeUnmount } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Collection, Star, Document, EditPen, Notebook, DataAnalysis,
  Upload, Download, Plus,
} from '@element-plus/icons-vue'
import SubjectTree from '@/components/SubjectTree.vue'
import TagManager from '@/components/TagManager.vue'
import BackupPanel from '@/components/BackupPanel.vue'
import ImportHistoryDialog from '@/components/ImportHistoryDialog.vue'
import ImportDialog from '@/components/ImportDialog.vue'
import ExchangeImportDialog from '@/components/ExchangeImportDialog.vue'
import ExportDialog from '@/components/ExportDialog.vue'
import QuestionForm from '@/components/QuestionForm.vue'
import { useAppStore } from '@/stores/app'
import { usePreferencesStore } from '@/stores/preferences'
import { isBankAdmin } from '@/utils/bankPermissions'
import type { ExportFilters } from '@/api/exports'
import { normalizeQuestionFilter } from '@/api/questionFilters'
import { clearAuthSession } from '@/utils/authSession'
import { getAuthUserId } from '@/utils/exportTaskStorage'
import { onMetadataChange } from '@/utils/metadataChanges'
import { readQuestionQuery, saveQuestionQuery } from '@/utils/questionQueryStorage'

const route = useRoute()
const router = useRouter()
const appStore = useAppStore()
const prefsStore = usePreferencesStore()
const userId = getAuthUserId()
const stopMetadata = onMetadataChange(change => {
  // This layout remains mounted on papers/stats/practice: deleted filter IDs
  // must leave both export context and the query restored on a future visit.
  if (change.deletedTagId === undefined && change.deletedSubjectId === undefined) return
  if (change.deletedTagId !== undefined) {
    appStore.filterTagIds = appStore.filterTagIds.filter(id => id !== change.deletedTagId)
  }
  if (change.deletedSubjectId === appStore.currentSubjectId) appStore.setSubject(null, '全部')
  const query = readQuestionQuery(userId)
  if (query) {
    if (change.deletedTagId !== undefined) {
      query.filters.tag_ids = query.filters.tag_ids?.filter(id => id !== change.deletedTagId)
    }
    if (query.filters.subject_id === change.deletedSubjectId) delete query.filters.subject_id
    saveQuestionQuery(userId, query)
  }
})
onBeforeUnmount(stopMetadata)

// 导出对话框的筛选上下文：与题目列表当前筛选保持一致
const exportFilters = computed<ExportFilters>(() => normalizeQuestionFilter({
  keyword: appStore.searchKeyword,
  type: appStore.filterType,
  subject_id: appStore.currentSubjectId,
  difficulty: appStore.filterDifficulty,
  tag_ids: appStore.filterTagIds,
  favorite_folder_ids: appStore.filterFavoriteIds,
  answer_status: appStore.filterAnswerStatus,
}))

// 分类面板：只在题库页存在（其余页面点了没有意义），默认展开、可手动收起
const categoryVisible = computed(() => route.name === 'QuestionManage')
const categoryOpen = ref(!prefsStore.prefs.sidebarCollapsed)

function setCategoryOpen(open: boolean) {
  categoryOpen.value = open
  prefsStore.update({ sidebarCollapsed: !open })
}

const userName = ref('')
onMounted(() => {
  try {
    const user = JSON.parse(localStorage.getItem('auth_user') || '{}')
    userName.value = user.username || ''
  } catch {}
  prefsStore.reload()
  categoryOpen.value = !prefsStore.prefs.sidebarCollapsed
})

function doLogout() {
  appStore.resetFilters()
  appStore.queryOwner = 0
  clearAuthSession()
  void router.replace('/login')
}

const visible = ref({
  exchangeDialog: false,
  importDialog: false,
  exportDialog: false,
  questionForm: false,
  tagManager: false,
  backupManager: false,
  importHistory: false,
})

const editingQuestionId = ref<number | null>(null)
const refreshKey = ref(0)
provide('refreshKey', refreshKey)

function openAdminDialog(dialog: 'importDialog' | 'exchangeDialog' | 'backupManager' | 'importHistory') {
  if (!isBankAdmin()) return
  visible.value[dialog] = true
}

function openCreateForm() {
  if (!isBankAdmin()) return
  editingQuestionId.value = null
  visible.value.questionForm = true
}

function openEditDialog(id: number | null) {
  if (!isBankAdmin()) return
  editingQuestionId.value = id
  visible.value.questionForm = true
}
provide('openEditDialog', openEditDialog)

function onMoreCommand(command: string) {
  if (command === 'settings') { void router.push('/settings'); return }
  if (command === 'tagManager') { visible.value.tagManager = true; return }
  if (command === 'formulaAudit') { void router.push('/formula-audit'); return }
  if (command === 'exchangeDialog' || command === 'backupManager' || command === 'importHistory') {
    openAdminDialog(command)
  }
}
function onQuestionSaved() { refreshKey.value++ }
function onImported() { refreshKey.value++ }
</script>

<style scoped>
.user-name {
  font-size: var(--text-base);
  color: var(--color-text-secondary);
}

.header-btn {
  border-radius: var(--radius-sm) !important;
  font-size: var(--text-sm) !important;
}
.header-brand {
  font-weight: 700;
  font-size: var(--text-md);
  color: var(--color-text-primary);
  white-space: nowrap;
  padding-right: var(--space-sm);
}

.main-nav {
  display: flex;
  align-items: center;
  gap: 4px;
}

.nav-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 6px 10px;
  border: 1px solid color-mix(in srgb, var(--color-border) 35%, var(--color-text-tertiary));
  border-radius: 8px;
  background: var(--color-bg-surface);
  box-shadow: 0 1px 2px rgba(16, 24, 40, .04);
  color: var(--color-text-secondary);
  text-decoration: none;
  font-size: var(--text-sm);
  white-space: nowrap;
}

.nav-link .el-icon { font-size: 15px; }

.nav-link:hover {
  border-color: var(--color-primary);
  background: var(--color-primary-light);
  color: var(--color-text-primary);
}

.nav-link.router-link-active {
  border-color: var(--color-primary);
  background: var(--color-primary-light);
  color: var(--color-primary-hover);
  font-weight: 600;
  box-shadow: 0 0 0 1px rgba(79, 70, 229, .12);
}

.nav-link:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

.header-spacer { flex: 1; }

.sidebar-title {
  flex: 1;
  font-size: var(--text-sm);
  letter-spacing: 0.02em;
}

.panel-toggle {
  border: 1px solid var(--color-border);
  background: var(--color-bg-surface);
  color: var(--color-text-secondary);
  border-radius: var(--radius-sm);
  padding: 1px 7px;
  font-size: var(--text-base);
  cursor: pointer;
  line-height: 1.7;
}

.panel-toggle:hover {
  border-color: var(--color-primary);
  color: var(--color-primary);
}

.panel-toggle.open { margin-right: 2px; }
</style>
