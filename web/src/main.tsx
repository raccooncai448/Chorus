import React from 'react';
import ReactDOM from 'react-dom/client';
import UserApp from './user/UserApp';
import { useUser } from './user/store';
import './index.css';

// One view, at every path (`/`, and `/chat` for old links).
ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <UserApp />
  </React.StrictMode>,
);

if (import.meta.env.DEV) {
  // Handy in the console: window.__store.getState()
  (window as unknown as { __store: unknown }).__store = useUser;
}
