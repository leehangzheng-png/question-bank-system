import { defineStore } from 'pinia'
import { ref } from 'vue'

export const useAppStore = defineStore('app', () => {
  // Current selected subject in the sidebar tree
  const currentSubjectId = ref<number | null>(null)
  const currentSubjectName = ref<string>('全部')

  // Search and filter state
  const searchKeyword = ref('')
  const filterType = ref<number | null>(null)
  const filterDifficulty = ref<number[]>([])
  const filterTagIds = ref<number[]>([])
  const filterFavoriteIds = ref<number[]>([])
  const filterAnswerStatus = ref<'unknown' | 'confirmed' | null>(null)
  const searchMode = ref<'keyword' | 'semantic'>('keyword')
  // null means pending/failed/unavailable; [] is a completed empty snapshot.
  const semanticResultIds = ref<number[] | null>(null)
  const queryOwner = ref(0)

  // 当前勾选的题目 ID（题目列表勾选，供导出「手动勾选」范围使用）
  const selectedQuestionIds = ref<number[]>([])

  function setSubject(id: number | null, name: string) {
    currentSubjectId.value = id
    currentSubjectName.value = name
  }

  function resetFilters() {
    searchKeyword.value = ''
    filterType.value = null
    filterDifficulty.value = []
    filterTagIds.value = []
    filterFavoriteIds.value = []
    filterAnswerStatus.value = null
    selectedQuestionIds.value = []
    searchMode.value = 'keyword'
    semanticResultIds.value = null
  }

  return {
    currentSubjectId,
    currentSubjectName,
    searchKeyword,
    filterType,
    filterDifficulty,
    filterTagIds,
    filterFavoriteIds,
    filterAnswerStatus,
    searchMode,
    semanticResultIds,
    queryOwner,
    selectedQuestionIds,
    setSubject,
    resetFilters,
  }
})
