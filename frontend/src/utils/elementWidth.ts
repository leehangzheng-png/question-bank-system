import { onBeforeUnmount, onMounted, ref, type Ref } from 'vue'

/**
 * 跟踪某个元素的当前像素宽度（ResizeObserver）。
 *
 * 用于「按容器宽度切换列布局」这种响应式取舍：窗口宽度不等于表格可用宽度
 * （左侧分类栏是否展开、内容区内边距都会改变它），所以量元素本身而不是 window.innerWidth。
 * 首帧在 onMounted 里同步量一次，避免先渲染一版再跳变。
 */
export function useElementWidth(target: Ref<HTMLElement | null | undefined>, fallback = 0) {
  const width = ref(fallback)
  let observer: ResizeObserver | null = null

  const measure = () => {
    const element = target.value
    if (element) width.value = Math.round(element.getBoundingClientRect().width)
  }

  onMounted(() => {
    measure()
    if (typeof ResizeObserver === 'undefined') return
    observer = new ResizeObserver(measure)
    if (target.value) observer.observe(target.value)
  })
  onBeforeUnmount(() => {
    observer?.disconnect()
    observer = null
  })

  return width
}
