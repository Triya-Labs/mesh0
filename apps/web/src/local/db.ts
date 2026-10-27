/** Minimal IndexedDB persistence for the local (in-browser) backend: JSON documents and binary blobs, keyed by
 * path-like strings ("project/prj_…", "blob/prj_…/geometry/source"), mirroring the service's folder layout. */

const DB_NAME = 'mesh0'
const STORES = ['docs', 'blobs'] as const
type Store = (typeof STORES)[number]

let dbPromise: Promise<IDBDatabase> | null = null

function open(): Promise<IDBDatabase> {
  dbPromise ??= new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1)
    req.onupgradeneeded = () => { for (const s of STORES) if (!req.result.objectStoreNames.contains(s)) req.result.createObjectStore(s) }
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
  return dbPromise
}

async function tx<T>(store: Store, mode: IDBTransactionMode, fn: (s: IDBObjectStore) => IDBRequest<T> | void): Promise<T> {
  const db = await open()
  return new Promise<T>((resolve, reject) => {
    const t = db.transaction(store, mode)
    const req = fn(t.objectStore(store))
    let value: T
    if (req) req.onsuccess = () => { value = req.result }
    t.oncomplete = () => resolve(value)
    t.onerror = () => reject(t.error)
    t.onabort = () => reject(t.error ?? new Error('IndexedDB transaction aborted'))
  })
}

const range = (prefix: string) => IDBKeyRange.bound(prefix, prefix + '￿')

export const db = {
  get: <T>(store: Store, key: string) => tx<T | undefined>(store, 'readonly', (s) => s.get(key) as IDBRequest<T | undefined>),
  put: (store: Store, key: string, value: unknown) => tx<IDBValidKey>(store, 'readwrite', (s) => s.put(value, key)),
  del: (store: Store, key: string) => tx<undefined>(store, 'readwrite', (s) => s.delete(key)),
  /** All values whose key starts with `prefix`. */
  list: <T>(store: Store, prefix: string) => tx<T[]>(store, 'readonly', (s) => s.getAll(range(prefix)) as IDBRequest<T[]>),
  keys: (store: Store, prefix: string) => tx<IDBValidKey[]>(store, 'readonly', (s) => s.getAllKeys(range(prefix))),
  delPrefix: (store: Store, prefix: string) => tx<undefined>(store, 'readwrite', (s) => s.delete(range(prefix))),
}

/** Read-modify-write a document inside one transaction so concurrent writers cannot lose each other's updates.
 * Resolves to the new value, or undefined when the document does not exist (and `init` is not given). */
export async function update<T>(key: string, mutate: (v: T) => T | void, init?: T): Promise<T | undefined> {
  const d = await open()
  return new Promise((resolve, reject) => {
    const t = d.transaction('docs', 'readwrite')
    const s = t.objectStore('docs')
    let out: T | undefined
    let failure: unknown = null
    const req = s.get(key)
    req.onsuccess = () => {
      const cur = (req.result as T | undefined) ?? init
      if (cur === undefined) return
      try {
        out = (mutate(cur) as T | undefined) ?? cur
        s.put(out, key)
      } catch (e) {
        failure = e
        t.abort()
      }
    }
    t.oncomplete = () => resolve(out)
    t.onerror = () => reject(t.error)
    t.onabort = () => reject(failure ?? t.error ?? new Error('IndexedDB transaction aborted'))
  })
}

/** update() that creates the document from `init` when it does not exist yet. */
export function upsert<T>(key: string, init: T, mutate: (v: T) => T | void): Promise<T | undefined> {
  return update(key, mutate, init)
}
