import { NavLink, Outlet } from "react-router";

import { StatusChip } from "./components/StatusChip";

export function RootLayout() {
  return (
    <div className="app">
      <header className="topbar">
        <span className="brand">Website Knowledge Chat</span>
        <nav className="topnav" aria-label="Main">
          <NavLink to="/admin/sources">Knowledge Sources</NavLink>
          <NavLink to="/admin/traces">Conversations &amp; traces</NavLink>
          <NavLink to="/chat">Chat</NavLink>
        </nav>
        <StatusChip />
      </header>
      <Outlet />
    </div>
  );
}

export function AdminLayout() {
  return (
    <div className="admin">
      <div className="banner banner-admin" role="note">
        Admin area · Local demo without authentication — not a security boundary. Do not expose this service on a network.
      </div>
      <main className="content">
        <Outlet />
      </main>
    </div>
  );
}

export function CustomerLayout() {
  return (
    <main className="content content-customer">
      <Outlet />
    </main>
  );
}
