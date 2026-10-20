import { createBrowserRouter, Navigate } from "react-router";

import { AdminLayout, CustomerLayout } from "./layouts";
import { ChatPage } from "./pages/ChatPage";
import { PageDetailPage } from "./pages/PageDetailPage";
import { SourceDetailPage } from "./pages/SourceDetailPage";
import { SourcesPage } from "./pages/SourcesPage";
import { TraceDetailPage } from "./pages/TraceDetailPage";
import { TracesPage } from "./pages/TracesPage";

export const router = createBrowserRouter([
  { path: "/", element: <Navigate to="/admin/sources" replace /> },
  {
    path: "admin",
    element: <AdminLayout />,
    children: [
      { index: true, element: <Navigate to="/admin/sources" replace /> },
      { path: "sources", element: <SourcesPage /> },
      { path: "sources/:sourceId", element: <SourceDetailPage /> },
      { path: "pages/:pageId", element: <PageDetailPage /> },
      { path: "traces", element: <TracesPage /> },
      { path: "traces/:messageId", element: <TraceDetailPage /> },
    ],
  },
  {
    element: <CustomerLayout />,
    children: [{ path: "chat", element: <ChatPage /> }],
  },
  { path: "*", element: <Navigate to="/admin/sources" replace /> },
]);
