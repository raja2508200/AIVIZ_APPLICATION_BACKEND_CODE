import { createTheme } from '@mui/material/styles';

// ── Industrial AI Monitoring — Dark: Amber/Steel  |  Light: Blue/Steel ─────
// Dark:  deep gunmetal #0c0e14 / steel #13161e   accent #f59e0b (amber)
// Light: clean white/grey                         accent #1565c0 (blue)

export const getTheme = (dark: boolean) =>
  createTheme({
    palette: {
      mode: dark ? 'dark' : 'light',
      primary: {
        main: dark ? '#f59e0b' : '#1565c0',
        light: dark ? '#fbbf24' : '#1976d2',
        dark: dark ? '#92400e' : '#0d47a1',
        contrastText: dark ? '#0c0e14' : '#ffffff',
      },
      secondary: { main: '#10b981', light: '#34d399', dark: '#065f46' },
      error:   { main: '#ef4444' },
      warning: { main: '#f97316' },
      success: { main: '#10b981' },
      background: {
        default: dark ? '#0c0e14' : '#ede9e3',
        paper:   dark ? '#13161e' : '#faf8f4',
      },
      text: {
        primary:   dark ? '#e8e4dc' : '#1c1917',
        secondary: dark ? '#78716c' : '#57534e',
        disabled:  dark ? '#3a3730' : '#a8a29e',
      },
      divider: dark ? '#1e2130' : '#d4cdc4',
    },
    typography: {
      fontFamily: '"Inter", "Roboto", "Helvetica", "Arial", sans-serif',
      h4: { fontWeight: 800, letterSpacing: -0.5 },
      h5: { fontWeight: 700 },
      h6: { fontWeight: 700 },
    },
    shape: { borderRadius: 10 },
    components: {
      MuiCssBaseline: {
        styleOverrides: {
          body: {
            background: dark
              ? 'linear-gradient(160deg, #0a0c11 0%, #0c0e14 60%, #0e1018 100%)'
              : 'linear-gradient(160deg, #e8e3db 0%, #ede9e3 60%, #e4dfd8 100%)',
            minHeight: '100vh',
          },
        },
      },
      MuiCard: {
        styleOverrides: {
          root: {
            borderRadius: 12,
            background: dark
              ? 'linear-gradient(135deg, #13161e 0%, #141720 100%)'
              : 'linear-gradient(135deg, #faf8f4 0%, #f5f1eb 100%)',
            border: `1px solid ${dark ? '#1e2130' : '#d4cdc4'}`,
            boxShadow: dark
              ? '0 4px 24px rgba(0,0,0,0.7), inset 0 1px 0 rgba(245,158,11,0.04)'
              : '0 4px 20px rgba(10,30,80,0.09)',
            transition: 'transform 0.2s ease, box-shadow 0.2s ease',
            '&:hover': {
              transform: 'translateY(-2px)',
              boxShadow: dark
                ? '0 8px 32px rgba(0,0,0,0.75), inset 0 1px 0 rgba(245,158,11,0.08)'
                : '0 8px 28px rgba(10,30,80,0.14)',
            },
          },
        },
      },
      MuiAppBar: {
        styleOverrides: {
          root: {
            background: dark
              ? 'linear-gradient(90deg, #0a0c11 0%, #0e1018 100%)'
              : 'linear-gradient(90deg, #ffffff 0%, #f5f1eb 100%)',
            borderBottom: `1px solid ${dark ? '#1e2130' : '#d4cdc4'}`,
            boxShadow: dark
              ? '0 2px 20px rgba(0,0,0,0.8)'
              : '0 2px 8px rgba(0,0,0,0.08)',
          },
        },
      },
      MuiButton: {
        styleOverrides: {
          root: {
            textTransform: 'none',
            fontWeight: 700,
            borderRadius: 8,
            padding: '8px 20px',
            letterSpacing: 0.3,
          },
          containedPrimary: {
            background: dark
              ? 'linear-gradient(135deg, #d97706, #f59e0b)'
              : 'linear-gradient(135deg, #0d47a1, #1565c0)',
            color: dark ? '#0c0e14' : '#ffffff',
            boxShadow: dark ? '0 4px 14px rgba(180,83,9,0.4)' : '0 4px 14px rgba(21,101,192,0.4)',
            '&:hover': {
              background: dark
                ? 'linear-gradient(135deg, #f59e0b, #fbbf24)'
                : 'linear-gradient(135deg, #1a237e, #0d47a1)',
              boxShadow: dark ? '0 6px 18px rgba(180,83,9,0.5)' : '0 6px 18px rgba(21,101,192,0.5)',
            },
          },
        },
      },
      MuiDialog: {
        styleOverrides: {
          paper: {
            borderRadius: 14,
            background: dark ? '#13161e' : '#faf8f4',
            border: `1px solid ${dark ? '#1e2130' : '#d4cdc4'}`,
          },
        },
      },
      MuiTextField: {
        styleOverrides: {
          root: {
            '& .MuiOutlinedInput-root': {
              '& fieldset': { borderColor: dark ? '#2a2830' : '#c8c2b8' },
              '&:hover fieldset': { borderColor: dark ? '#f59e0b' : '#1565c0' },
              '&.Mui-focused fieldset': { borderColor: dark ? '#f59e0b' : '#1565c0' },
            },
          },
        },
      },
      MuiTableHead: {
        styleOverrides: {
          root: {
            '& .MuiTableCell-head': {
              background: dark ? '#0e1018' : '#e8e1d8',
              color: dark ? '#f59e0b' : '#1565c0',
              fontWeight: 700,
              fontSize: '0.75rem',
              letterSpacing: 0.8,
              textTransform: 'uppercase',
              borderBottom: `1px solid ${dark ? '#1e2130' : '#c8c0b4'}`,
            },
          },
        },
      },
      MuiTableRow: {
        styleOverrides: {
          root: {
            '&:hover': {
              background: dark ? 'rgba(245,158,11,0.06)' : 'rgba(21,101,192,0.05)',
            },
          },
        },
      },
      MuiTableCell: {
        styleOverrides: {
          root: {
            borderBottom: `1px solid ${dark ? 'rgba(30,33,48,0.7)' : 'rgba(212,205,196,0.6)'}`,
          },
        },
      },
      MuiChip: {
        styleOverrides: {
          root: {
            fontWeight: 600,
            borderRadius: 6,
          },
        },
      },
      MuiSelect: {
        styleOverrides: {
          root: {
            '& .MuiOutlinedInput-notchedOutline': {
              borderColor: dark ? '#2a2830' : '#c8c2b8',
            },
          },
        },
      },
    },
  });

