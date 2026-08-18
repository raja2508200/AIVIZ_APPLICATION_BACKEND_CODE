import { useNavigate, useLocation } from 'react-router-dom';
import {
  AppBar, Toolbar, Typography, Box, IconButton, Tooltip, Button, useTheme, useMediaQuery,
} from '@mui/material';
import logoWbg from '../assets/logowbg.png';
import tataLogo from '../assets/tata.png';
import {
  Videocam as VideocamIcon,
  Description as ReportIcon,
  Analytics as AnalyticsIcon,
  Settings as ConfigIcon,
  DarkMode as DarkIcon,
  LightMode as LightIcon,
  Person as PersonIcon,
  Logout as LogoutIcon,
} from '@mui/icons-material';
import { useStore } from '../store';

const navItems = [
  { label: 'Live Camera', path: '/', icon: <VideocamIcon fontSize="small" /> },
  { label: 'Report', path: '/report', icon: <ReportIcon fontSize="small" /> },
  { label: 'Analytics', path: '/analytics', icon: <AnalyticsIcon fontSize="small" /> },
  { label: 'Configure', path: '/configure', icon: <ConfigIcon fontSize="small" /> },
];

interface LayoutProps {
  children: React.ReactNode;
}

export default function Layout({ children }: LayoutProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const darkMode = useStore((s) => s.darkMode);
  const toggleDarkMode = useStore((s) => s.toggleDarkMode);
  const logout = useStore((s) => s.logout);
  const user = useStore((s) => s.auth.user);
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down('md'));
  const visibleNavItems = user?.access_type === 'admin' ? navItems : navItems.filter((i) => i.path === '/');

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', height: '100vh', overflow: 'hidden' }}>
      <AppBar
        position="sticky"
        elevation={0}
        sx={{
          borderBottom: '1px solid',
          borderColor: 'divider',
        }}
      >
        <Toolbar
          sx={{
            justifyContent: 'space-between',
            gap: { xs: 0.5, sm: 1 },
            minHeight: { xs: 56, sm: 64, md: 84 },
            px: { xs: 1, sm: 2, md: 3 },
          }}
        >
          {/* Left: Tata Logo */}
          <Box sx={{ display: 'flex', alignItems: 'center', flexShrink: 0, minWidth: 0 }}>
            <Box
              component="img"
              src={tataLogo}
              alt="Tata"
              onClick={() => navigate('/')}
              sx={{
                height: { xs: 40, sm: 52, md: 72 },
                maxWidth: { xs: 116, sm: 160, md: 220 },
                cursor: 'pointer',
                objectFit: 'contain',
                display: 'block',
              }}
            />
          </Box>

          {/* Centre: Title — grows to fill available space, text centred */}
          <Typography
            variant="h6"
            sx={{
              fontWeight: 800,
              color: darkMode ? 'white' : '#1c1917',
              flexGrow: 1,
              textAlign: 'center',
              display: { xs: 'none', md: 'block' },
              whiteSpace: 'nowrap',
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              letterSpacing: 1.5,
              textTransform: 'uppercase',
              fontSize: '0.95rem',
            }}
          >
            HUMAN DETECTION SYSTEM
          </Typography>

          {/* Right: Nav + icons */}
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5, flexShrink: 0, minWidth: 0 }}>
            {visibleNavItems.map((item) => (
              <Tooltip key={item.path} title={isMobile ? item.label : ''}>
                <Button
                  startIcon={item.icon}
                  onClick={() => navigate(item.path)}
                  sx={{
                    color: location.pathname === item.path
                      ? (darkMode ? '#f59e0b' : '#1565c0')
                      : (darkMode ? 'rgba(255,255,255,0.6)' : 'rgba(28,25,23,0.65)'),
                    fontWeight: location.pathname === item.path ? 700 : 500,
                    borderBottom: location.pathname === item.path ? '2px solid' : '2px solid transparent',
                    borderColor: location.pathname === item.path ? (darkMode ? '#f59e0b' : '#1565c0') : 'transparent',
                    borderRadius: 0,
                    px: { xs: 0.75, md: 2 },
                    minWidth: { xs: 36, md: 'auto' },
                    fontSize: '0.85rem',
                    '&:hover': { color: darkMode ? '#f59e0b' : '#1565c0', bgcolor: darkMode ? 'rgba(245,158,11,0.08)' : 'rgba(21,101,192,0.08)' },
                    '& .MuiButton-startIcon': { mr: { xs: 0, md: 1 } },
                  }}
                >
                  <Box component="span" sx={{ display: { xs: 'none', md: 'inline' } }}>
                    {item.label}
                  </Box>
                </Button>
              </Tooltip>
            ))}

            <Tooltip title={darkMode ? 'Light mode' : 'Dark mode'}>
              <IconButton onClick={toggleDarkMode} sx={{ ml: 1, color: darkMode ? 'rgba(255,255,255,0.7)' : 'rgba(28,25,23,0.6)', '&:hover': { color: darkMode ? '#f59e0b' : '#1565c0' } }}>
                {darkMode ? <LightIcon /> : <DarkIcon />}
              </IconButton>
            </Tooltip>

            <Tooltip title={user?.emp_name || user?.username || ''}>
              <IconButton sx={{ color: darkMode ? 'rgba(255,255,255,0.7)' : 'rgba(28,25,23,0.6)', '&:hover': { color: darkMode ? '#f59e0b' : '#1565c0' } }}>
                <PersonIcon />
              </IconButton>
            </Tooltip>

            <Tooltip title="Logout">
              <IconButton
                onClick={() => { logout(); navigate('/login'); }}
                sx={{ color: darkMode ? 'rgba(255,255,255,0.7)' : 'rgba(28,25,23,0.6)', '&:hover': { color: '#ef4444' } }}
              >
                <LogoutIcon />
              </IconButton>
            </Tooltip>

            <Box
              component="img"
              src={logoWbg}
              alt="AIviz"
              sx={{
                height: { xs: 24, sm: 30, md: 36 },
                maxWidth: { sm: 92, md: 128 },
                ml: { sm: 0.5, md: 1 },
                objectFit: 'contain',
                flexShrink: 0,
                display: { xs: 'none', sm: 'block' },
              }}
            />
          </Box>
        </Toolbar>
      </AppBar>

      <Box
        component="main"
        sx={{
          flex: 1,
          height: 0,
          overflow: 'auto',
          p: { xs: 1, sm: 1.5, md: 2 },
          bgcolor: 'background.default',
        }}
      >
        {children}
      </Box>

      <Box
        component="footer"
        sx={{
          textAlign: 'center',
          py: 1,
          bgcolor: '#0a0c11',
          color: 'rgba(255,255,255,0.45)',
          fontSize: '0.78rem',
          borderTop: '1px solid #1e2130',
          letterSpacing: 0.5,
        }}
      >
        © 2026 Intech System Chennai Pvt Ltd
      </Box>
    </Box>
  );
}
