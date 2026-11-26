/** One owner for replaceable reads; cancellation alone is not a response guard. */
export function createLatestRequest() {
  let generation = 0
  let controller: AbortController | undefined
  function invalidate() {
    generation++
    controller?.abort()
    controller = undefined
  }
  return {
    invalidate,
    begin() {
      invalidate()
      const current = generation
      const active = new AbortController()
      controller = active
      return { signal: active.signal, isCurrent: () => current === generation && !active.signal.aborted }
    },
  }
}
