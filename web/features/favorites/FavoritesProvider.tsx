"use client";
import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import {
  getFavoritesSnapshot,
  getServerFavorites,
  subscribeFavorites,
  updateFavorites,
} from "./storage";

interface FavoritesState {
  ids: string[];
  ready: boolean;
  persistent: boolean;
  toggle: (id: string) => void;
  remove: (ids: string[]) => void;
}
const Context = createContext<FavoritesState | null>(null);
const subscribeReady = () => () => {};
const clientReady = () => true;
const serverReady = () => false;
export function FavoritesProvider({ children }: { children: ReactNode }) {
  const { ids, persistent } = useSyncExternalStore(
    subscribeFavorites,
    getFavoritesSnapshot,
    getServerFavorites,
  );
  const ready = useSyncExternalStore(subscribeReady, clientReady, serverReady);
  const toggle = useCallback(
    (id: string) =>
      updateFavorites((previous) =>
        previous.includes(id)
          ? previous.filter((value) => value !== id)
          : [...previous, id],
      ),
    [],
  );
  const remove = useCallback((removed: string[]) => {
    const keys = new Set(removed.map((id) => id.toLocaleLowerCase("ru")));
    updateFavorites((previous) =>
      previous.filter((id) => !keys.has(id.toLocaleLowerCase("ru"))),
    );
  }, []);
  const value = useMemo(
    () => ({ ids, ready, persistent, toggle, remove }),
    [ids, ready, persistent, toggle, remove],
  );
  return <Context.Provider value={value}>{children}</Context.Provider>;
}
export function useFavoritesContext() {
  const state = useContext(Context);
  if (!state) throw new Error("FavoritesProvider is missing");
  return state;
}
