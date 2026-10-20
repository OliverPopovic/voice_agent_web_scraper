import { NavLink, Outlet } from "react-router";

import { StatusChip } from "./components/StatusChip";

/** Admin experience: navigation, system status and debug views. */
export function AdminLayout() {
  return (
    <div className="app">
      <header className="topbar">
        <span className="brand">Website Knowledge Chat · Admin</span>
        <nav className="topnav" aria-label="Admin">
          <NavLink to="/admin/sources">Knowledge Sources</NavLink>
          <NavLink to="/admin/traces">Conversations &amp; traces</NavLink>
          <a href="/chat" target="_blank" rel="noopener noreferrer">
            Open customer chat ↗
          </a>
        </nav>
        <StatusChip />
      </header>
      <div className="banner banner-admin" role="note">
        Admin area · Local demo without authentication — not a security boundary. Do not expose this service on a network.
      </div>
      <main className="content">
        <Outlet />
      </main>
    </div>
  );
}

/** Customer experience: the messenger only — no admin navigation, traces or configuration. */
export function CustomerLayout() {
  return (
    <div className="app">
      <header className="topbar">
        <span className="brand">Website assistant</span>
      </header>
      <main className="content content-customer">
        <Outlet />
      </main>
    </div>
  );
}
