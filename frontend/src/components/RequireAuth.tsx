import { Navigate, Outlet } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";

export default function RequireAuth() {
  const { token } = useAuth();
  return token ? <Outlet /> : <Navigate to="/connect" replace />;
}
