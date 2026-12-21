import { useEffect } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { Box, CircularProgress } from "@mui/material";
import { api } from "./api/client";
import { useAuth } from "./store/auth";
import { Layout } from "./components/Layout";
import { LoginPage } from "./pages/LoginPage";
import { SystemPage } from "./pages/SystemPage";
import { NewsPage } from "./pages/NewsPage";
import { EventsPage } from "./pages/EventsPage";
import { SentimentPage } from "./pages/SentimentPage";
import { MarketPage } from "./pages/MarketPage";
import { CardsPage } from "./pages/CardsPage";
import { JournalPage } from "./pages/JournalPage";
import { HistoryPage } from "./pages/HistoryPage";
import { ReviewsPage } from "./pages/ReviewsPage";
import { EntitiesPage } from "./pages/EntitiesPage";
import { ProposalsPage } from "./pages/ProposalsPage";
import { EvaluationPage } from "./pages/EvaluationPage";
import { MetricsPage } from "./pages/MetricsPage";
import { SettingsPage } from "./pages/SettingsPage";

export function App() {
  const { authed, setAuthed } = useAuth();

  useEffect(() => {
    api.GET("/api/v1/auth/me").then((r) => setAuthed(r.data?.authenticated ?? false), () => setAuthed(false));
  }, [setAuthed]);

  if (authed === null)
    return (
      <Box sx={{ display: "grid", placeItems: "center", height: "100vh" }}>
        <CircularProgress />
      </Box>
    );
  if (!authed) return <LoginPage />;

  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/cards" element={<CardsPage />} />
        <Route path="/history" element={<HistoryPage />} />
        <Route path="/journal" element={<JournalPage />} />
        <Route path="/reviews" element={<ReviewsPage />} />
        <Route path="/proposals" element={<ProposalsPage />} />
        <Route path="/evaluation" element={<EvaluationPage />} />
        <Route path="/metrics" element={<MetricsPage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/system" element={<SystemPage />} />
        <Route path="/news" element={<NewsPage />} />
        <Route path="/events" element={<EventsPage />} />
        <Route path="/entities" element={<EntitiesPage />} />
        <Route path="/sentiment" element={<SentimentPage />} />
        <Route path="/market" element={<MarketPage />} />
        <Route path="*" element={<Navigate to="/cards" replace />} />
      </Route>
    </Routes>
  );
}
