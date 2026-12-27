import { createContext, useCallback, useContext, useMemo, useState } from "react";
import type { ReactNode } from "react";

type AuthContextValue = {
  token: string | null;
  connect: (token: string) => void;
  disconnect: () => void;
};

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(null);
  const connect = useCallback((value: string) => setToken(value.trim()), []);
  const disconnect = useCallback(() => setToken(null), []);
  const value = useMemo(() => ({ token, connect, disconnect }), [token, connect, disconnect]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth must be used within AuthProvider");
  return context;
}
