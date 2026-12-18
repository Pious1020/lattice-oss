import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App.jsx'
import AdminGate from './admin/AdminGate.jsx'
import './index.css'

// Path switch rather than a router dependency: the site is one marketing page
// plus one gated route, and react-router would be a lot of bundle and a lot of
// re-wiring for a single branch. /admin is served index.html by the rewrite in
// vercel.json; everything else renders the landing page.
const path = window.location.pathname.replace(/\/+$/, '')
const Root = path === '/admin' ? AdminGate : App

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <Root />
  </React.StrictMode>,
)
