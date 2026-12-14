import { create } from "zustand";
import type { Mode } from "../theme";

const KEY = "tp.theme";

function initial(): Mode {
  try {
    const v = localStorage.getItem(KEY);
    if (v === "light" || v === "dark") return v;
  } catch {
    /* storage blocked: the default */
  }
  return "light";
}

interface ThemeModeState {
  mode: Mode;
  toggle: () => void;
}

/** Light or dark, remembered in this browser (light by default). */
export const useThemeMode = create<ThemeModeState>((set, get) => ({
  mode: initial(),
  toggle: () => {
    const mode: Mode = get().mode === "light" ? "dark" : "light";
    try {
      localStorage.setItem(KEY, mode);
    } catch {
      /* not remembered */
    }
    set({ mode });
  },
}));
