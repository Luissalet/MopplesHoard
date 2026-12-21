import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import './hoard-theme.css';
import './styles/fs-bridge.css';
import './styles/fs-components.css';
import './app.css';

// The family's shared panels: what is known about the thing on screen, and the changes proposed for it.
for (const file of ['known.js', 'proposals.js']) {
  const script = document.createElement('script');
  script.type = 'module';
  script.src = `/api/family/${file}`;
  document.head.append(script);
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
