<template>
  <el-dialog
    v-model="dialogVisible"
    title="备份管理"
    width="min(1200px, 94vw)"
    :close-on-click-modal="!isBusy"
    :close-on-press-escape="!isBusy"
  >
    <div class="backup-toolbar">
      <el-input
        v-model="backupNote"
        placeholder="备份备注（可选）"
        size="small"
        class="backup-note"
        :disabled="isBusy"
      />
      <el-button
        type="primary"
        :loading="activeAction === 'create'"
        :disabled="isBusy"
        @click="doCreateBackup"
      >
        创建备份
      </el-button>
    </div>
    <el-table v-loading="loadingBackups" :data="backups" max-height="440">
      <el-table-column prop="id" label="ID" width="60" />
      <el-table-column label="文件名" min-width="210">
        <template #default="{ row }">{{ safeFilename(row.filename) }}</template>
      </el-table-column>
      <el-table-column label="备份范围" min-width="200">
        <template #default="{ row }">
          <el-tag :type="row.backup_format === 'package_v1' ? 'success' : 'warning'">
            {{ formatLabel(row) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="大小" width="100">
        <template #default="{ row }">{{ formatSize(row.size_kb) }}</template>
      </el-table-column>
      <el-table-column label="校验状态" width="115">
        <template #default="{ row }">
          <el-tag :type="verificationTagType(row.verification_state)">
            {{ verificationLabel(row.verification_state) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="note" label="备注" width="120" />
      <el-table-column prop="created_at" label="时间" width="170" />
      <el-table-column label="操作" width="225" fixed="right">
        <template #default="{ row }">
          <el-button
            size="small"
            :loading="activeAction === 'verify' && activeBackupId === row.id"
            :disabled="isBusy"
            @click="doVerify(row.id)"
          >
            校验
          </el-button>
          <el-button
            size="small"
            type="primary"
            :loading="activeAction === 'restore' && activeBackupId === row.id"
            :disabled="isBusy || row.verification_state === 'missing' || row.verification_state === 'corrupt'"
            @click="doRestore(row)"
          >
            恢复
          </el-button>
          <el-button
            size="small"
            type="danger"
            :loading="activeAction === 'delete' && activeBackupId === row.id"
            :disabled="isBusy"
            @click="doDelete(row.id)"
          >
            删除
          </el-button>
        </template>
      </el-table-column>
    </el-table>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { getBackups, createBackup, restoreBackup, verifyBackup, deleteBackup, type BackupItem, type BackupVerificationState } from '@/api/backups'

const props = defineProps<{ visible: boolean }>()
const emit = defineEmits<{ 'update:visible': [value: boolean] }>()

const dialogVisible = ref(props.visible)
watch(() => props.visible, (val) => {
  dialogVisible.value = val
  if (val) loadBackups()
})
watch(dialogVisible, (val) => emit('update:visible', val))

const backups = ref<BackupItem[]>([])
const backupNote = ref('')
const loadingBackups = ref(false)
const activeAction = ref<'create' | 'verify' | 'restore' | 'delete' | null>(null)
const activeBackupId = ref<number | null>(null)
const isBusy = computed(() => activeAction.value !== null)

async function loadBackups() {
  loadingBackups.value = true
  try {
    const res = await getBackups()
    backups.value = res.data.data || []
  } catch { /* handled by the API interceptor */ }
  finally {
    loadingBackups.value = false
  }
}

async function doCreateBackup() {
  if (isBusy.value) return
  activeAction.value = 'create'
  try {
    await createBackup(backupNote.value || undefined)
    backupNote.value = ''
    await loadBackups()
    ElMessage.success('备份创建成功')
  } catch { /* handled by the API interceptor */ }
  finally {
    activeAction.value = null
  }
}

async function doRestore(backup: BackupItem) {
  if (isBusy.value || backup.verification_state === 'missing' || backup.verification_state === 'corrupt') return
  activeAction.value = 'restore'
  activeBackupId.value = backup.id
  const confirmation = backup.backup_format === 'package_v1'
    ? '将恢复数据库和备份包内的图片；若服务器上同路径图片内容不同，系统会拒绝恢复且不会覆盖现有图片。确定继续？'
    : '这是旧版数据库备份，不包含图片。已删除的图片无法恢复，且备份引用的图片必须仍存在于服务器。确定继续？'
  try {
    await ElMessageBox.confirm(
      confirmation,
      '确认恢复',
      { type: 'warning', confirmButtonText: '确定恢复' }
    )
    const response = await restoreBackup(backup.id)
    const result = response.data.data
    if (result.backup_format === 'package_v1') {
      ElMessage.success(
        `完整备份已恢复：补回 ${result.restored_asset_count} 张图片，复用 ${result.reused_asset_count} 张图片`
      )
    } else {
      ElMessage.success('旧版数据库备份已恢复（不包含图片）')
    }
  } catch { /* cancelled or error */ }
  finally {
    activeAction.value = null
    activeBackupId.value = null
  }
}

async function doVerify(id: number) {
  if (isBusy.value) return
  activeAction.value = 'verify'
  activeBackupId.value = id
  try {
    const response = await verifyBackup(id)
    await loadBackups()
    if (response.data.data.verification_state === 'verified') {
      ElMessage.success('备份校验通过')
    } else {
      ElMessage.warning('备份校验未通过，已禁止恢复')
    }
  } catch { /* handled by the API interceptor */ }
  finally {
    activeAction.value = null
    activeBackupId.value = null
  }
}

async function doDelete(id: number) {
  if (isBusy.value) return
  activeAction.value = 'delete'
  activeBackupId.value = id
  try {
    await ElMessageBox.confirm('确定删除此备份？', '提示', { type: 'warning' })
    await deleteBackup(id)
    await loadBackups()
    ElMessage.success('备份已删除')
  } catch { /* cancelled or handled by the API interceptor */ }
  finally {
    activeAction.value = null
    activeBackupId.value = null
  }
}

function formatLabel(backup: BackupItem): string {
  return backup.backup_format === 'package_v1'
    ? '完整备份（数据库 + 图片）'
    : '旧版数据库备份'
}

function verificationLabel(state: BackupVerificationState): string {
  const labels: Record<BackupVerificationState, string> = {
    verified: '已校验',
    checksum_recorded: '待复检',
    unverified: '未校验',
    missing: '文件缺失',
    corrupt: '文件损坏'
  }
  return labels[state]
}

function verificationTagType(state: BackupVerificationState): 'success' | 'warning' | 'danger' | 'info' {
  if (state === 'verified') return 'success'
  if (state === 'missing' || state === 'corrupt') return 'danger'
  return state === 'checksum_recorded' ? 'warning' : 'info'
}

function safeFilename(filename: string): string {
  return filename.replace(/\\/g, '/').split('/').pop() || '—'
}

function formatSize(kb: number): string {
  if (kb >= 1024) return `${(kb / 1024).toFixed(1)} MB`
  return `${kb.toFixed(1)} KB`
}
</script>

<style scoped>
.backup-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}

.backup-note {
  width: 240px;
}
</style>
