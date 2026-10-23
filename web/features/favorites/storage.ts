export const FAVORITES_KEY = "mebel-mic:favorites:v1";
export function readFavorites(): string[] {
  try {
    const value: unknown = JSON.parse(
      localStorage.getItem(FAVORITES_KEY) ?? "[]",
    );
    return Array.isArray(value)
      ? [
          ...new Set(
            value.filter(
              (id): id is string => typeof id === "string" && !!id.trim(),
            ),
          ),
        ]
      : [];
  } catch {
    return [];
  }
}
export function writeFavorites(ids: string[]): boolean {
  try {
    localStorage.setItem(FAVORITES_KEY, JSON.stringify(ids));
    return true;
  } catch {
    return false;
  }
}
interface Snapshot {
  ids: string[];
  persistent: boolean;
}
const serverSnapshot: Snapshot = { ids: [], persistent: true };
let snapshot = serverSnapshot;
let lastRaw: string | null | undefined;
let memoryOnly = false;
const changed = "mebel-mic:favorites-changed";
export function getServerFavorites() {
  return serverSnapshot;
}
export function getFavoritesSnapshot(): Snapshot {
  if (memoryOnly) return snapshot;
  try {
    const raw = localStorage.getItem(FAVORITES_KEY);
    if (raw !== lastRaw) {
      lastRaw = raw;
      snapshot = { ids: readFavorites(), persistent: true };
    }
  } catch {
    memoryOnly = true;
    snapshot = { ...snapshot, persistent: false };
  }
  return snapshot;
}
export function subscribeFavorites(notify: () => void) {
  const sync = (event: StorageEvent) => {
    if (event.key === FAVORITES_KEY || event.key === null) {
      memoryOnly = false;
      lastRaw = undefined;
      notify();
    }
  };
  window.addEventListener("storage", sync);
  window.addEventListener(changed, notify);
  return () => {
    window.removeEventListener("storage", sync);
    window.removeEventListener(changed, notify);
  };
}
export function updateFavorites(operation: (previous: string[]) => string[]) {
  const ids = operation(getFavoritesSnapshot().ids);
  const persistent = writeFavorites(ids);
  memoryOnly = !persistent;
  lastRaw = persistent ? JSON.stringify(ids) : undefined;
  snapshot = { ids, persistent };
  window.dispatchEvent(new Event(changed));
}
export function favoriteQueries(ids: string[]): string[] {
  const chunks: string[] = [];
  let current = "";
  for (const id of ids) {
    const token = `#${id}`;
    if (current && current.length + token.length + 1 > 950) {
      chunks.push(current);
      current = "";
    }
    if (token.length <= 950) current += `${current ? "," : ""}${token}`;
  }
  if (current) chunks.push(current);
  return chunks;
}
