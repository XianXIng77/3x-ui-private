// Keep the credential separate from task history and scoped to this panel's base path.
const storeName = 'cloudflare';
const scope = () => window.X_UI_BASE_PATH || '/';
type StoredToken = { key: CryptoKey; iv: Uint8Array<ArrayBuffer>; encrypted: ArrayBuffer };

async function access<T>(
  mode: IDBTransactionMode,
  request: (store: IDBObjectStore) => IDBRequest<T>,
): Promise<T> {
  const db = await new Promise<IDBDatabase>((resolve, reject) => {
    const open = indexedDB.open('3x-ui.preflight', 1);
    open.onupgradeneeded = () => open.result.createObjectStore(storeName);
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
  try {
    return await new Promise<T>((resolve, reject) => {
      const tx = db.transaction(storeName, mode);
      const result = request(tx.objectStore(storeName));
      tx.oncomplete = () => resolve(result.result);
      tx.onabort = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

let writes = Promise.resolve();

export async function readToken(): Promise<string | undefined> {
  await writes;
  if (!crypto.subtle) throw new Error('Web Crypto unavailable');
  const saved = await access<StoredToken | undefined>('readonly', (store) => store.get(scope()));
  if (!saved) return;
  const bytes = await crypto.subtle.decrypt(
    { name: 'AES-GCM', iv: saved.iv },
    saved.key,
    saved.encrypted,
  );
  return new TextDecoder().decode(bytes);
}

async function writeToken(token: string) {
  if (!token) {
    await access('readwrite', (store) => store.delete(scope()));
    return;
  }
  const key = await crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, [
    'encrypt',
    'decrypt',
  ]);
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const encrypted = await crypto.subtle.encrypt(
    { name: 'AES-GCM', iv },
    key,
    new TextEncoder().encode(token),
  );
  await access('readwrite', (store) => store.put({ key, iv, encrypted }, scope()));
}

// A later edit or clear must win even if the preceding encryption is still pending.
export function rememberToken(token: string) {
  const next = writes.then(() => writeToken(token));
  writes = next.catch(() => {});
  return next;
}
