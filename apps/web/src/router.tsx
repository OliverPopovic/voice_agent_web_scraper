import { createBrowserRouter, Navigate } from "react-router";

import { AdminLayout, CustomerLayout, RootLayout } from "./layouts";
import { ChatPage } from "./pages/ChatPage";
import { SourcesPage } from "./pages/SourcesPage";
import { TracesPage } from "./pages/TracesPage";

export const router = createBrowserRouter([
  {
    element: <RootLayout />,
    children: [
      { index: true, element: <Navigate to="/admin/sources" replace /> },
      {
        path: "admin",
        element: <AdminLayout />,
        children: [
          { index: true, element: <Navigate to="/admin/sources" replace /> },
          { path: "sources", element: <SourcesPage /> },
          { path: "traces", element: <TracesPage /> },
        ],
      },
      {
        element: <CustomerLayout />,
        children: [{ path: "chat", element: <ChatPage /> }],
      },
      { path: "*", element: <Navigate to="/admin/sources" replace /> },
    ],
  },
]);
