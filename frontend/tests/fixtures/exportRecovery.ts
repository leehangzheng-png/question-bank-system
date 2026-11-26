import { effectScope } from 'vue'
import { useExportTask } from '../../src/composables/useExportTask'

export function startRecovery(userId: number) {
  const scope = effectScope()
  const state = scope.run(() => useExportTask(userId))!
  return { finished: state.restore(), stop: () => scope.stop() }
}
