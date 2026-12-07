import { useCallback, useEffect, useRef, useState } from "react";
import { safeGet, safeRemove, safeSet } from "@/lib/storage";
import { publishThemeChange } from "@/lib/theme-store";

export type ThemeMode = "light" | "dark" | "system";

const STORAGE_KEY = "qa-theme";

function getSystemPreference(): boolean {
  if (typeof window.matchMedia !== "function") return false;
  try {
    return window.matchMedia("(prefers-color-scheme: dark)").matches;
  } catch {
    return false;
  }
}

function getSavedMode(): ThemeMode {
  const saved = safeGet(STORAGE_KEY);
  if (saved === "dark" || saved === "light") return saved;
  return "system";
}

function resolveDark(mode: ThemeMode): boolean {
  if (mode === "dark") return true;
  if (mode === "light") return false;
  return getSystemPreference();
}

export function useDarkMode() {
  const [mode, setModeState] = useState<ThemeMode>(getSavedMode);
  const [dark, setDark] = useState<boolean>(() => resolveDark(getSavedMode()));
  const darkRef = useRef(dark);
  const modeRef = useRef(mode);

  useEffect(() => {
    darkRef.current = dark;
    modeRef.current = mode;
    document.documentElement.classList.toggle("dark", dark);
    document.documentElement.style.colorScheme = dark ? "dark" : "light";
    publishThemeChange();
  }, [dark, mode]);

  useEffect(() => {
    const syncFromStorage = () => {
      const nextMode = getSavedMode();
      const nextDark = resolveDark(nextMode);
      const changed = darkRef.current !== nextDark;
      modeRef.current = nextMode;
      darkRef.current = nextDark;
      setModeState(nextMode);
      setDark(nextDark);
      if (!changed) publishThemeChange();
    };

    const onStorage = (event: StorageEvent) => {
      if (event.key !== STORAGE_KEY && event.key !== null) return;
      syncFromStorage();
    };
    window.addEventListener("storage", onStorage);

    if (typeof window.matchMedia !== "function") {
      return () => window.removeEventListener("storage", onStorage);
    }

    let mediaQuery: MediaQueryList;
    try {
      mediaQuery = window.matchMedia("(prefers-color-scheme: dark)");
    } catch {
      return () => window.removeEventListener("storage", onStorage);
    }

    const onSystemChange = (event: MediaQueryListEvent) => {
      if (safeGet(STORAGE_KEY) !== null) return;
      const nextDark = event.matches;
      const changed = darkRef.current !== nextDark;
      darkRef.current = nextDark;
      setDark(nextDark);
      if (!changed) publishThemeChange();
    };
    mediaQuery.addEventListener("change", onSystemChange);

    return () => {
      window.removeEventListener("storage", onStorage);
      mediaQuery.removeEventListener("change", onSystemChange);
    };
  }, []);

  const setMode = useCallback((nextMode: ThemeMode) => {
    modeRef.current = nextMode;
    if (nextMode === "system") {
      safeRemove(STORAGE_KEY);
    } else {
      safeSet(STORAGE_KEY, nextMode);
    }
    const nextDark = resolveDark(nextMode);
    darkRef.current = nextDark;
    setModeState(nextMode);
    setDark(nextDark);
  }, []);

  const toggle = useCallback(() => {
    const nextMode: ThemeMode = darkRef.current ? "light" : "dark";
    setMode(nextMode);
  }, [setMode]);

  return { dark, mode, toggle, setMode };
}
