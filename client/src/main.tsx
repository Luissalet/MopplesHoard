import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import './hoard-theme.css';
import './styles/fs-bridge.css';
import './styles/fs-components.css';
import './app.css';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
