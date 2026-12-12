import { createTheme } from "@mui/material/styles";

export const theme = createTheme({
  palette: {
    mode: "dark",
    primary: { main: "#4f9cf9" },
    success: { main: "#26a69a" },
    error: { main: "#ef5350" },
    background: { default: "#0f1216", paper: "#161b22" },
  },
  shape: { borderRadius: 8 },
  typography: { fontSize: 13 },
  components: {
    MuiTableCell: { styleOverrides: { root: { borderColor: "rgba(255,255,255,0.08)" } } },
    MuiPaper: { styleOverrides: { root: { backgroundImage: "none" } } },
  },
});

/** Up / down colours shared by tables and charts. */
export const UP = "#26a69a";
export const DOWN = "#ef5350";
