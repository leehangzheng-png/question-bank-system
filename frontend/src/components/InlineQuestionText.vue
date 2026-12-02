<!--
  题干/选项/解析里混排文本与 {{img:N}} 图片。
  列表页会给 lazy（一页十几张 200–700KB 的图，不滚到就下载等于白花流量）；
  纸张预览、题目详情、练习等默认 eager，打印和首屏都不受影响。
-->
<template>
  <span ref="rootRef" :class="['inline-question-text', { compact }]">
    <template v-for="(part, index) in parts" :key="index">
      <MathText v-if="part.type === 'text'" :text="part.text" />
      <template v-else-if="!isLazy || revealed">
        <el-image :src="displaySrc(part.src)" fit="contain" :preview-src-list="[part.src]"
          class="inline-field-image" @click.stop>
          <template #error><span class="image-error">图片加载失败，请核对原图</span></template>
        </el-image>
      </template>
      <span v-else class="inline-field-image inline-image-pending" data-testid="inline-image-pending"
        aria-hidden="true" />
    </template>
  </span>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import MathText from '@/components/MathText.vue'
const props = withDefaults(defineProps<{
  text: string
  images: (string | undefined)[]
  compact?: boolean
  /** 列表页开启：图片滚到附近才挂载；打印（beforeprint）时会立刻补齐。 */
  lazy?: boolean
  /** 列表页开启：行内只取该边长的 WebP 缩略图，点开预览仍是原图。 */
  thumb?: number
}>(), { compact: false, lazy: false, thumb: 0 })
type Part = { type: 'text'; text: string } | { type: 'image'; src: string }
const parts = computed<Part[]>(() => {
  const result: Part[] = []
  const re = /\{\{img:(\d+)\}\}/g
  let last = 0
  for (const match of props.text.matchAll(re)) {
    if (match.index! > last) result.push({ type: 'text', text: props.text.slice(last, match.index) })
    const index = Number(match[1])
    const src = props.images[index]
    if (src) result.push({ type: 'image', src: /^(?:https?:|blob:|data:|\/)/.test(src) ? src : '/uploads/' + src })
    else result.push({ type: 'text', text: `[图片${index}未上传]` })
    last = match.index! + match[0].length
  }
  if (last < props.text.length) result.push({ type: 'text', text: props.text.slice(last) })
  return result
})

const isLazy = computed(() => props.lazy && parts.value.some(part => part.type === 'image'))

// 行内显示走缩略图，预览列表保持原图：点开看大图不能糊。
function displaySrc(src: string): string {
  if (!props.thumb || !src.startsWith('/')) return src
  return src + (src.includes('?') ? '&' : '?') + 'thumb=' + props.thumb
}
const rootRef = ref<HTMLElement | null>(null)
const revealed = ref(false)
let observer: IntersectionObserver | null = null

function reveal() {
  revealed.value = true
  observer?.disconnect()
  observer = null
}

function sync() {
  if (!isLazy.value || revealed.value) { reveal(); return }
  if (typeof IntersectionObserver === 'undefined' || !rootRef.value) { reveal(); return }
  observer?.disconnect()
  observer = new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) reveal()
  }, { rootMargin: '400px 0px' })
  observer.observe(rootRef.value)
}

onMounted(() => {
  window.addEventListener('beforeprint', reveal)
  sync()
})
onBeforeUnmount(() => {
  window.removeEventListener('beforeprint', reveal)
  observer?.disconnect()
  observer = null
})
watch(isLazy, sync)
</script>

<style scoped>
.inline-question-text { white-space: pre-wrap; overflow-wrap: anywhere; }
.inline-field-image { display: inline-block; max-width: var(--inline-image-max-width, 100%); max-height: var(--inline-image-max-height, 240px); vertical-align: middle; margin: 6px; }
.inline-field-image :deep(img) { max-width: var(--inline-image-max-width, 100%); max-height: var(--inline-image-max-height, 240px); width: auto; height: auto; }
/* 列表卡片里图片只是「看得见是什么图」，点开预览才是大图 */
.inline-question-text.compact .inline-field-image,
.inline-question-text.compact .inline-field-image :deep(img) { max-height: 180px; }
/* 懒加载占位：先占住位置，滚到附近再换成真图 */
.inline-image-pending { width: 160px; height: 110px; max-height: 110px; border-radius: var(--radius-sm);
  background: var(--color-bg-base); border: 1px dashed var(--color-border); }
.image-error { color: var(--el-color-danger); font-size: var(--text-base); }
</style>