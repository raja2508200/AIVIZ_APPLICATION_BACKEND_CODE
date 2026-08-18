import { useMemo, useEffect } from 'react';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { ThemeProvider, CssBaseline } from '@mui/material';
import { getTheme } from './theme';
import { useStore } from './store';
import Layout from './components/Layout';
import LoginPage from './pages/LoginPage';
import Dashboard from './pages/Dashboard';
import ReportsPage from './pages/ReportsPage';
import AnalyticsPage from './pages/AnalyticsPage';
import ConfigurePage from './pages/ConfigurePage';

function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const auth = useStore((s) => s.auth);
  if (!auth.token) return <Navigate to="/login" replace />;
  return <>{children}</>;
}

export default function App() {
  const darkMode = useStore((s) => s.darkMode);
  const loadAuth = useStore((s) => s.loadAuth);
  const theme = useMemo(() => getTheme(darkMode), [darkMode]);

  useEffect(() => {
    loadAuth();
  }, [loadAuth]);

  return (
    <ThemeProvider theme={theme}>
      <CssBaseline />
      <BrowserRouter>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route
            path="/*"
            element={
              <ProtectedRoute>
                <Layout>
                  <Routes>
                    <Route path="/" element={<Dashboard />} />
                    <Route path="/report" element={<ReportsPage />} />
                    <Route path="/analytics" element={<AnalyticsPage />} />
                    <Route path="/configure" element={<ConfigurePage />} />
                    <Route path="*" element={<Navigate to="/" replace />} />
                  </Routes>
                </Layout>
              </ProtectedRoute>
            }
          />
        </Routes>
      </BrowserRouter>
    </ThemeProvider>
  );
}
