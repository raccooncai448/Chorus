import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import './index.css';

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);

if (import.meta.env.DEV) {
  // Handy in the console and for the screenshot script: window.__store.getState()
  void import('./state/store').then((m) => ((window as unknown as { __store: unknown }).__store = m.useStore));
}
