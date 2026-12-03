/** 试卷图片尺寸档位：与后端 paper_geometry 的三档比例一一对应。
 *
 *  纸面 794×1123px、内边距 56/62px -> 版心 670×1011px；
 *  width/height 是版心的百分比（与 PDF/Word 导出同口径），
 *  previewWidth/previewHeight 是把比例换算成屏幕像素后的结果。
 */
export type PaperImageScale = 'small' | 'medium' | 'large'

export const IMAGE_SCALES: { value: PaperImageScale; label: string }[] = [
  { value: 'small', label: '小' },
  { value: 'medium', label: '中' },
  { value: 'large', label: '大' },
]

export const DEFAULT_IMAGE_SCALE: PaperImageScale = 'medium'

export const SCALE_PREVIEW: Record<PaperImageScale, { maxWidth: number; maxHeight: number }> = {
  small: { maxWidth: 402, maxHeight: 121 },
  medium: { maxWidth: 536, maxHeight: 202 },
  large: { maxWidth: 603, maxHeight: 283 },
}

const KEY = 'qbank:paper-image-scale'

export function readImageScale(): PaperImageScale {
  try {
    const raw = localStorage.getItem(KEY)
    if (raw === 'small' || raw === 'medium' || raw === 'large') return raw
  } catch {
    // 隐私模式或存储被禁用时退回默认值
  }
  return DEFAULT_IMAGE_SCALE
}

export function writeImageScale(scale: PaperImageScale) {
  try {
    localStorage.setItem(KEY, scale)
  } catch {
    // 存不进去不影响本次导出的效果
  }
}
