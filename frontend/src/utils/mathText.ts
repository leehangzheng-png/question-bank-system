/**
 * 公式定界符扫描：$…$、$$…$$、\(…\)、\[…\] 四种写法。
 *
 * MathText 用它渲染；编辑表单用 unclosed 给出"定界符没配对"的提示——
 * 一个多打的 $ 会让整段显示成原文（历史问题 4351 就是这么来的）。
 */
export type MathPart =
  | { kind: 'text'; text: string }
  | { kind: 'formula'; formula: string; original: string; display: boolean }

export interface MathScanResult {
  parts: MathPart[]
  /** 没有找到结束符的开界符（按出现顺序，可能重复） */
  unclosed: string[]
}

export function scanMath(text: string): MathScanResult {
  const parts: MathPart[] = []
  const unclosed: string[] = []
  let last = 0
  let cursor = 0

  while (cursor < text.length) {
    const start = cursor
    let opening = ''
    let closing = ''
    let display = false

    if (text[cursor] === '$' && !isEscaped(text, cursor)) {
      if (text.startsWith('$$', cursor)) {
        opening = '$$'; closing = '$$'; display = true
      } else {
        opening = '$'; closing = '$'
      }
    } else if (text.startsWith('\\(', cursor) && !isEscaped(text, cursor)) {
      opening = '\\('; closing = '\\)'
    } else if (text.startsWith('\\[', cursor) && !isEscaped(text, cursor)) {
      opening = '\\['; closing = '\\]'; display = true
    }
    if (!opening) { cursor += 1; continue }

    const contentStart = start + opening.length
    const closeAt = findClosing(text, contentStart, closing)
    if (closeAt < 0) {
      // 没有配对结束符：按普通文本处理，从下一个字符继续扫描，
      // 不能让一个手误吞掉后面的正文。
      unclosed.push(opening)
      cursor = start + 1
      continue
    }

    parts.push({ kind: 'text', text: text.slice(last, start) })
    parts.push({
      kind: 'formula',
      formula: text.slice(contentStart, closeAt),
      original: text.slice(start, closeAt + closing.length),
      display,
    })
    cursor = closeAt + closing.length
    last = cursor
  }

  parts.push({ kind: 'text', text: text.slice(last) })
  return { parts, unclosed }
}

/** 找到与 opening 配对的结束符下标；返回 -1 表示没有配对（当作普通文本）。 */
function findClosing(text: string, from: number, closing: string): number {
  for (let i = from; i < text.length; i += 1) {
    if (closing === '$$') {
      if (text.startsWith('$$', i)) return i
      continue
    }
    // 行内公式不跨行；显示公式（$$ / \[…\]）允许跨行。
    if (closing !== '\\]' && (text[i] === '\n' || text[i] === '\r')) return -1
    if (closing === '$') {
      if (text[i] === '$' && !isEscaped(text, i)) return i
      continue
    }
    if (text.startsWith(closing, i)) return i
  }
  return -1
}

/** 该位置的字符是否被反斜杠转义（前面有奇数个连续反斜杠）。 */
export function isEscaped(text: string, index: number): boolean {
  let slashes = 0
  for (let i = index - 1; i >= 0 && text[i] === '\\'; i -= 1) slashes += 1
  return slashes % 2 === 1
}
