import { isCurrentAuthIdentity, readAuthIdentity } from './authSession'

export interface MetadataChange {
  subjects?: boolean
  tags?: boolean
  questions?: boolean
  deletedTagId?: number
  deletedSubjectId?: number
}

const eventName = 'bank-metadata-changed'

/** Publish only confirmed writes belonging to the account that issued them. */
export function withMetadataRefresh<T>(request: Promise<T>, change: MetadataChange): Promise<T> {
  const identity = readAuthIdentity()
  return request.then(response => {
    if (identity.token && isCurrentAuthIdentity(identity)) {
      window.dispatchEvent(new CustomEvent<MetadataChange>(eventName, { detail: change }))
    }
    return response
  })
}

export function onMetadataChange(callback: (change: MetadataChange) => void): () => void {
  const listener = (event: Event) => callback((event as CustomEvent<MetadataChange>).detail)
  window.addEventListener(eventName, listener)
  return () => window.removeEventListener(eventName, listener)
}
