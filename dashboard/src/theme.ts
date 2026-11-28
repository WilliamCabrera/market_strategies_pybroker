import { useCallback, useEffect, useState } from "react";

export type Theme = "light" | "dark";
const KEY = "dashboard-theme";

function systemTheme(): Theme {
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function stored(): Theme | null {
  try {
    const v = localStorage.getItem(KEY);
    return v === "light" || v === "dark" ? v : null;
  } catch {
    return null;
  }
}

/** Tema activo (sistema, o el elegido con el botón) y su alternador. */
export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() => stored() ?? systemTheme());
  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
  }, [theme]);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const on = () => !stored() && setTheme(systemTheme());
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  const toggle = useCallback(() => {
    setTheme((t) => {
      const next = t === "dark" ? "light" : "dark";
      try {
        localStorage.setItem(KEY, next);
      } catch {
        /* sin storage */
      }
      return next;
    });
  }, []);
  return [theme, toggle];
}

/** Valor actual de un token CSS (los gráficos de canvas no leen variables CSS). */
export function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

export function chartColors() {
  return {
    surface: cssVar("--surface-1"),
    text: cssVar("--text-secondary"),
    muted: cssVar("--text-muted"),
    grid: cssVar("--grid"),
    border: cssVar("--border-strong"),
    s1: cssVar("--series-1"),
    s2: cssVar("--series-2"),
    good: cssVar("--good"),
    critical: cssVar("--critical"),
    font: cssVar("--font"),
  };
}
