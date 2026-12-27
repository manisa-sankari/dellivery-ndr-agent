import { Navigate, Route, Routes } from "react-router-dom";
import AppShell from "./components/AppShell";
import RequireAuth from "./components/RequireAuth";
import CaseDetailPage from "./pages/CaseDetailPage";
import ConnectPage from "./pages/ConnectPage";
import ConversationDetailPage from "./pages/ConversationDetailPage";
import ConversationExplorerPage from "./pages/ConversationExplorerPage";
import CustomerChatPage from "./pages/CustomerChatPage";
import DashboardPage from "./pages/DashboardPage";
import NdrDetailPage from "./pages/NdrDetailPage";
import NdrPage from "./pages/NdrPage";
import QueuePage from "./pages/QueuePage";

function NotFound() {
  return <div className="rounded-xl border border-line bg-white p-10 text-center"><h1 className="text-xl font-semibold text-ink">Page not found</h1><p className="mt-2 text-sm text-muted">The requested operations page does not exist.</p></div>;
}

export default function App() {
  return (
    <Routes>
      <Route path="/connect" element={<ConnectPage />} />
      <Route element={<RequireAuth />}>
        <Route element={<AppShell />}>
          <Route index element={<DashboardPage />} />
          <Route path="/chat" element={<CustomerChatPage />} />
          <Route path="/conversations" element={<ConversationExplorerPage />} />
          <Route path="/conversations/:conversationId" element={<ConversationDetailPage />} />
          <Route path="/ndrs" element={<NdrPage />} />
          <Route path="/ndrs/:eventId" element={<NdrDetailPage />} />
          <Route path="/queue" element={<QueuePage />} />
          <Route path="/cases/:caseId" element={<CaseDetailPage />} />
          <Route path="*" element={<NotFound />} />
        </Route>
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
