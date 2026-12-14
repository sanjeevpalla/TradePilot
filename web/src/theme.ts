import "@fontsource-variable/manrope";
import { alpha, createTheme, useTheme, type Theme } from "@mui/material/styles";

export type Mode = "light" | "dark";

const FONT = "'Manrope Variable', Manrope, 'Segoe UI Variable', 'Segoe UI', system-ui, -apple-system, sans-serif";

/** Design tokens of one mode: a surface ladder, one accent pair, soft borders and the up / down colours. */
export interface Tokens {
  mode: Mode;
  bg: string;
  surface: string;
  raised: string;
  border: string;
  borderStrong: string;
  text: string;
  muted: string;
  accent: string;
  accent2: string;
  onAccent: string; // text on the accent gradient
  up: string;
  down: string;
  /** A neutral tint at ``a`` opacity: slate on dark, ink on light. */
  wash: (a: number) => string;
  shadow: string;
  font: string;
}

const DARK: Tokens = {
  mode: "dark",
  bg: "#1a2233",
  surface: "#222c40",
  raised: "#2a3650",
  border: "rgba(160, 174, 200, 0.14)",
  borderStrong: "rgba(160, 174, 200, 0.26)",
  text: "#e9eef7",
  muted: "#9ba7bd",
  accent: "#7c9cff",
  accent2: "#a68bff",
  onAccent: "#0d1220",
  up: "#2cc59b",
  down: "#f25c66",
  wash: (a) => `rgba(160, 174, 200, ${a})`,
  shadow: "0 10px 30px rgba(5, 8, 15, 0.35)",
  font: FONT,
};

const LIGHT: Tokens = {
  mode: "light",
  bg: "#f3f5fa",
  surface: "#ffffff",
  raised: "#ffffff",
  border: "rgba(20, 30, 55, 0.09)",
  borderStrong: "rgba(20, 30, 55, 0.18)",
  text: "#151b2c",
  muted: "#5f6a82",
  accent: "#4f67f0",
  accent2: "#8b5cf6",
  onAccent: "#ffffff",
  up: "#0f9f77",
  down: "#e03e4c",
  wash: (a) => `rgba(20, 30, 55, ${a})`,
  shadow: "0 10px 30px rgba(30, 41, 80, 0.10)",
  font: FONT,
};

export const TOKENS: Record<Mode, Tokens> = { light: LIGHT, dark: DARK };

declare module "@mui/material/styles" {
  interface Theme {
    tokens: Tokens;
  }
  interface ThemeOptions {
    tokens?: Tokens;
  }
}

/** The current mode's tokens (charts and hand-styled boxes). */
export function useTokens(): Tokens {
  return useTheme<Theme>().tokens;
}

type Tone = "primary" | "secondary" | "success" | "error" | "warning" | "info";
const TONES: Tone[] = ["primary", "secondary", "success", "error", "warning", "info"];

export function makeTheme(mode: Mode) {
  const t = TOKENS[mode];
  const dark = mode === "dark";
  const toneText = (p: { light: string; dark: string; main: string }) => (dark ? p.light : p.dark);
  return createTheme({
    tokens: t,
    palette: {
      mode,
      primary: dark
        ? { main: t.accent, light: "#a9bcff", dark: "#5d7ce6", contrastText: t.onAccent }
        : { main: t.accent, light: "#7d8ff5", dark: "#3448c9", contrastText: t.onAccent },
      secondary: { main: t.accent2 },
      success: dark ? { main: t.up, light: "#6ee0bd", dark: "#1a9c78" } : { main: t.up, light: "#4cc9a2", dark: "#0a7a5b" },
      error: dark ? { main: t.down, light: "#ff8f97", dark: "#c9404a" } : { main: t.down, light: "#f07a84", dark: "#b52a37" },
      warning: dark ? { main: "#f4b546", light: "#ffd27e", dark: "#c98a1c" } : { main: "#d98a0b", light: "#f2b34a", dark: "#a5680a" },
      info: dark ? { main: "#5cc6ff", light: "#9ddcff", dark: "#2b9ad6" } : { main: "#0b8bd1", light: "#4cb2ea", dark: "#08679c" },
      background: { default: t.bg, paper: t.surface },
      text: { primary: t.text, secondary: t.muted },
      divider: t.border,
      action: { hover: t.wash(0.05), selected: alpha(t.accent, dark ? 0.14 : 0.1) },
    },
    shape: { borderRadius: 10 },
    typography: {
      fontFamily: FONT,
      fontSize: 14.5,
      h4: { fontWeight: 700, letterSpacing: "-0.02em" },
      h5: { fontWeight: 700, letterSpacing: "-0.015em" },
      h6: { fontWeight: 650, letterSpacing: "-0.01em" },
      subtitle1: { fontWeight: 650, letterSpacing: "-0.005em" },
      subtitle2: { fontWeight: 600 },
      button: { textTransform: "none", fontWeight: 600, letterSpacing: 0 },
      overline: { fontWeight: 700, letterSpacing: "0.08em", fontSize: 11.5, lineHeight: 1.6 },
      caption: { letterSpacing: 0.1 },
    },
    components: {
      MuiCssBaseline: {
        styleOverrides: {
          html: { colorScheme: mode },
          body: {
            backgroundColor: t.bg,
            backgroundImage: `radial-gradient(1200px 600px at 85% -10%, ${alpha(t.accent, dark ? 0.1 : 0.07)}, transparent 60%),
              radial-gradient(900px 500px at -10% 110%, ${alpha(t.accent2, dark ? 0.08 : 0.05)}, transparent 60%)`,
            backgroundAttachment: "fixed",
            fontFeatureSettings: "'cv11', 'ss01'",
            WebkitFontSmoothing: "antialiased",
          },
          "*::-webkit-scrollbar": { width: 10, height: 10 },
          "*::-webkit-scrollbar-thumb": { background: t.wash(0.22), borderRadius: 10, border: `2px solid ${t.bg}` },
          "*::-webkit-scrollbar-track": { background: "transparent" },
          "::selection": { background: alpha(t.accent, 0.3) },
        },
      },
      MuiPaper: {
        styleOverrides: {
          root: { backgroundImage: "none" },
          outlined: {
            borderColor: t.border,
            borderRadius: 14,
            background: dark ? `linear-gradient(180deg, ${alpha("#ffffff", 0.025)}, transparent 120px), ${t.surface}` : t.surface,
            boxShadow: dark ? "none" : "0 1px 2px rgba(20, 30, 55, 0.04), 0 4px 16px rgba(20, 30, 55, 0.04)",
          },
        },
      },
      MuiButton: {
        defaultProps: { disableElevation: true },
        styleOverrides: {
          root: ({ ownerState }) => ({
            borderRadius: ownerState.size === "small" ? 8 : 10,
            paddingInline: ownerState.size === "small" ? 10 : 14,
            ...(ownerState.variant === "contained" && (ownerState.color ?? "primary") === "primary" && {
              background: `linear-gradient(135deg, ${t.accent}, ${t.accent2})`,
              color: t.onAccent,
              "&:hover": { background: `linear-gradient(135deg, ${t.accent}, ${t.accent2})`, filter: "brightness(1.08)" },
              "&.Mui-disabled": { background: t.wash(0.12), color: t.wash(0.45) },
            }),
            ...(ownerState.variant === "outlined" && (ownerState.color ?? "primary") === "primary" && {
              borderColor: t.borderStrong,
            }),
          }),
        },
      },
      MuiIconButton: { styleOverrides: { root: { borderRadius: 10 } } },
      MuiChip: {
        styleOverrides: {
          root: ({ ownerState, theme }) => {
            const c = ownerState.color as Tone | "default" | undefined;
            const tone = c && TONES.includes(c as Tone) ? theme.palette[c as Tone] : null;
            const base = { fontWeight: 600, borderRadius: 8, letterSpacing: 0.1 };
            if (ownerState.variant === "outlined")
              return {
                ...base,
                borderColor: tone ? alpha(tone.main, 0.45) : t.borderStrong,
                color: tone ? toneText(tone) : t.text,
              };
            return {
              ...base,
              backgroundColor: tone ? alpha(tone.main, dark ? 0.18 : 0.12) : t.wash(0.1),
              color: tone ? toneText(tone) : t.text,
              border: `1px solid ${tone ? alpha(tone.main, dark ? 0.24 : 0.2) : "transparent"}`,
            };
          },
          sizeSmall: { height: 24, fontSize: 12.5 },
        },
      },
      MuiTableCell: {
        styleOverrides: {
          root: { borderColor: t.border, fontVariantNumeric: "tabular-nums" },
          head: { color: t.muted, fontSize: 12, fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.06em" },
        },
      },
      MuiTableRow: { styleOverrides: { root: { "&.MuiTableRow-hover:hover": { backgroundColor: t.wash(0.04) } } } },
      MuiOutlinedInput: {
        styleOverrides: {
          root: {
            borderRadius: 10,
            backgroundColor: dark ? t.wash(0.05) : "#ffffff",
            "& .MuiOutlinedInput-notchedOutline": { borderColor: t.borderStrong },
            "&:hover .MuiOutlinedInput-notchedOutline": { borderColor: t.wash(0.4) },
            "&.Mui-focused .MuiOutlinedInput-notchedOutline": { borderWidth: 1.5 },
          },
        },
      },
      MuiFormHelperText: { styleOverrides: { root: { marginLeft: 2, color: t.muted } } },
      MuiTabs: { styleOverrides: { root: { minHeight: 40 }, indicator: { height: 2.5, borderRadius: 2 } } },
      MuiTab: { styleOverrides: { root: { textTransform: "none", fontWeight: 600, minHeight: 40 } } },
      MuiToggleButton: {
        styleOverrides: {
          root: {
            textTransform: "none", fontWeight: 600, borderColor: t.borderStrong, paddingBlock: 4,
            "&.Mui-selected": { backgroundColor: alpha(t.accent, 0.16), color: dark ? "#a9bcff" : "#3448c9" },
          },
        },
      },
      MuiTooltip: {
        styleOverrides: {
          tooltip: {
            backgroundColor: dark ? "#2a3650" : "#1d2436", color: "#f1f4fa", border: `1px solid ${dark ? t.borderStrong : "transparent"}`,
            fontSize: 13, padding: "6px 10px", borderRadius: 8, boxShadow: "0 8px 24px rgba(0,0,0,0.25)",
          },
        },
      },
      MuiAlert: {
        styleOverrides: {
          root: ({ ownerState, theme }) => ({
            borderRadius: 12,
            border: "1px solid",
            alignItems: "center",
            borderColor: alpha(theme.palette[ownerState.severity ?? "success"].main, 0.3),
          }),
        },
      },
      MuiSwitch: {
        styleOverrides: {
          root: { width: 46, height: 28, padding: 6 },
          switchBase: {
            padding: 7,
            "&.Mui-checked": { transform: "translateX(18px)", color: "#ffffff" },
            "&.Mui-checked + .MuiSwitch-track": { opacity: 1 },
          },
          thumb: { width: 14, height: 14, boxShadow: "none" },
          track: { borderRadius: 10, backgroundColor: t.wash(0.3), opacity: 1 },
        },
      },
      MuiLink: { defaultProps: { underline: "hover" } },
      MuiMenu: {
        styleOverrides: { paper: { border: `1px solid ${t.borderStrong}`, backgroundColor: t.raised, borderRadius: 12 } },
      },
      MuiDrawer: { styleOverrides: { paper: { backgroundImage: "none" } } },
      MuiListItemButton: { styleOverrides: { root: { borderRadius: 10 } } },
    },
  });
}
