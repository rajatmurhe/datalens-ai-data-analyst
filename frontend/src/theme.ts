import { createContext, useEffect, useState } from "react";

export type Theme = "light" | "dark";

/** Categorical palette (validated reference order), stepped per mode. */
const SERIES = {
  light: ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"],
  dark: ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"],
};

export interface ChartTheme {
  series: string[];
  surface: string;
  grid: string;
  axis: string;
  text: string;
  critical: string;
}

export function chartTheme(theme: Theme): ChartTheme {
  return theme === "dark"
    ? { series: SERIES.dark, surface: "#191919", grid: "#2c2c2c", axis: "#9c9c9c", text: "#efefef", critical: "#dc3c3d" }
    : { series: SERIES.light, surface: "#ffffff", grid: "#ececec", axis: "#666666", text: "#191919", critical: "#dc3c3d" };
}

function initialTheme(): Theme {
  const saved = localStorage.getItem("datalens-theme");
  if (saved === "light" || saved === "dark") return saved;
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(initialTheme);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("datalens-theme", theme);
  }, [theme]);
  return [theme, () => setTheme((t) => (t === "dark" ? "light" : "dark"))];
}

export const ThemeContext = createContext<Theme>("light");
