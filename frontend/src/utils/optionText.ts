/**
 * 选项标号统一处理。
 *
 * 导入/历史数据里选项常常自带 "A. " 前缀（后端解析器按 "A. xxx" 产出），
 * 视图又会再加一次标号，于是显示成 "A. A. xxx"。导出器的 labelled_option
 * 已经按同一规则剥掉前缀，这里保持前端与导出、与后端判分口径一致。
 */
const OPTION_LABEL = /^\s*[A-H]\s*[.．、:：)）]\s*/

/** 去掉选项文本自带的 "A." / "A、" / "A)" 前缀（只剥一个）。 */
export function stripOptionLabel(text: string): string {
  return (text || '').replace(OPTION_LABEL, '')
}

/** 视图自己加标号时用：A. B. C. … */
export function optionLabel(index: number): string {
  return String.fromCharCode(65 + index) + '.'
}
