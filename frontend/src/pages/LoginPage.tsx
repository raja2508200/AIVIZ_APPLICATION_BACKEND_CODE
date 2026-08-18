import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Box, Card, CardContent, TextField, Button, Typography, Alert,
  InputAdornment, IconButton,
} from '@mui/material';
import { Visibility, VisibilityOff } from '@mui/icons-material';
import mainLogo from '../assets/logowbg.png';
import logoWbg from '../assets/logowbg.png';
import tpSolarLogo from '../assets/tpsolar.png';
import { useStore } from '../store';

export default function LoginPage() {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPw, setShowPw] = useState(false);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const login = useStore((s) => s.login);
  const navigate = useNavigate();

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);
    try {
      await login(username, password);
      navigate('/');
    } catch (err: any) {
      const status = err.response?.status;
      if (status === 401) {
        setError('Incorrect password. Please try again.');
      } else if (status === 400) {
        setError('Username and password are required.');
      } else {
        setError(err.response?.data?.error || 'Login failed. Please try again.');
      }
    } finally {
      setLoading(false);
    }
  };

  return (
    <Box
      sx={{
        minHeight: '100vh',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        background: 'linear-gradient(135deg, #f5f7fa 0%, #e8ecf0 50%, #dde3ea 100%)',
        position: 'relative',
        overflow: 'hidden',
      }}
    >
      <Card
        sx={{
          width: { xs: '92%', sm: 420 },
          maxWidth: 420,
          p: { xs: 1.5, sm: 2 },
          borderRadius: 3,
          background: '#ffffff',
          border: '1px solid rgba(0,0,0,0.08)',
          boxShadow: '0 8px 40px rgba(0,0,0,0.12)',
        }}
      >
        <CardContent>
          {/* Top blue accent bar */}
          <Box sx={{
            height: 3, borderRadius: 1,
            background: 'linear-gradient(90deg, #0d47a1, #1565c0, #1976d2)',
            mb: 3, mx: -2, mt: -1,
          }} />

          <Box sx={{ textAlign: 'center', mb: 2.5 }}>
            <Box
              component="img"
              src={mainLogo}
              alt="Logo"
              sx={{ height: 72, mx: 'auto', mb: 2, display: 'block', objectFit: 'contain' }}
            />
            <Box sx={{
              display: 'inline-flex', alignItems: 'center', gap: 0.75,
              px: 1.5, py: 0.4,
              borderRadius: 1,
              background: 'rgba(21,101,192,0.08)',
              border: '1px solid rgba(21,101,192,0.22)',
            }}>
              <Box sx={{
                width: 6, height: 6, borderRadius: '50%', bgcolor: '#1565c0',
                animation: 'pulse 2s ease-in-out infinite',
                '@keyframes pulse': { '0%,100%': { opacity: 1 }, '50%': { opacity: 0.4 } },
              }} />
              <Typography variant="body2" sx={{
                color: '#1a3a6b', fontWeight: 600, fontSize: '0.72rem',
                letterSpacing: 1.2, textTransform: 'uppercase',
              }}>
                Human Detection System
              </Typography>
            </Box>
          </Box>

          {error && (
            <Typography sx={{ mb: 1.5, color: '#dc2626', fontSize: '0.82rem', fontWeight: 600, textAlign: 'center' }}>
              {error}
            </Typography>
          )}

          <Box component="form" onSubmit={handleSubmit}>
            <TextField
              fullWidth
              label="Username"
              value={username}
              onChange={(e) => { setError(''); setUsername(e.target.value); }}
              margin="normal"
              required
              autoFocus
              InputLabelProps={{ shrink: true }}
              sx={{
                mt: 0.5,
                '& .MuiInputLabel-root': { color: '#6b7280' },
                '& .MuiInputLabel-root.Mui-focused': { color: '#1565c0' },
                '& .MuiOutlinedInput-root': {
                  color: '#111827',
                  bgcolor: '#f9fafb',
                  '& fieldset': { borderColor: '#d1d5db' },
                  '&:hover fieldset': { borderColor: '#1565c0' },
                  '&.Mui-focused fieldset': { borderColor: '#1565c0' },
                },
              }}
            />
            <TextField
              fullWidth
              label="Password"
              type={showPw ? 'text' : 'password'}
              value={password}
              onChange={(e) => { setError(''); setPassword(e.target.value); }}
              margin="normal"
              required
              InputLabelProps={{ shrink: true }}
              sx={{
                mt: 0.5,
                '& .MuiInputLabel-root': { color: '#6b7280' },
                '& .MuiInputLabel-root.Mui-focused': { color: '#1565c0' },
                '& .MuiOutlinedInput-root': {
                  color: '#111827',
                  bgcolor: '#f9fafb',
                  '& fieldset': { borderColor: '#d1d5db' },
                  '&:hover fieldset': { borderColor: '#1565c0' },
                  '&.Mui-focused fieldset': { borderColor: '#1565c0' },
                },
              }}
              InputProps={{
                endAdornment: (
                  <InputAdornment position="end">
                    <IconButton
                      onClick={() => setShowPw(!showPw)}
                      edge="end"
                      sx={{ color: '#6b7280', '&:hover': { color: '#1565c0' } }}
                    >
                      {showPw ? <VisibilityOff /> : <Visibility />}
                    </IconButton>
                  </InputAdornment>
                ),
              }}
            />
            <Button
              fullWidth
              type="submit"
              variant="contained"
              size="large"
              disabled={loading}
              sx={{
                mt: 3, py: 1.5,
                background: 'linear-gradient(135deg, #0d47a1, #1565c0)',
                color: '#fff',
                fontWeight: 800,
                fontSize: '0.95rem',
                letterSpacing: 0.8,
                textTransform: 'uppercase',
                boxShadow: '0 4px 14px rgba(21,101,192,0.35)',
                '&:hover': {
                  background: 'linear-gradient(135deg, #1a237e, #0d47a1)',
                  boxShadow: '0 6px 18px rgba(21,101,192,0.45)',
                },
                '&:disabled': { background: '#e5e7eb', color: '#9ca3af' },
              }}
            >
              {loading ? 'Signing in...' : 'Sign In'}
            </Button>
          </Box>
        </CardContent>
      </Card>

      {/* TP Solar logo — bottom-right watermark, enlarged */}
      <Box
        component="img"
        src={tpSolarLogo}
        alt="TP Solar"
        sx={{
          position: 'fixed',
          bottom: 40,
          right: 50,
          height: 105,
          width: 'auto',
          objectFit: 'contain',
          opacity: 0.85,
          pointerEvents: 'none',
        }}
      />
    </Box>
  );
}
