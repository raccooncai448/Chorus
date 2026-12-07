import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import UserApp from './user/UserApp';
import './index.css';

/** One SPA, two views: `/chat` is the user view, everything else the system view. */
export const isUserView = (pathname: string) => /^\/chat(\/|$)/.test(pathname);

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {isUserView(location.pathname) ? <UserApp /> : <App />}
  </React.StrictMode>,
);

if (import.meta.env.DEV) {
  // Handy in the console and for the screenshot script: window.__store.getState()
  void import('./state/store').then((m) => ((window as unknown as { __store: unknown }).__store = m.useStore));
}
