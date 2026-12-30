import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { apiFetch, getToken, onUnauthorized, setToken } from "../api/client";
import type { HandlerInfo } from "../api/contracts";
import { TokenGate } from "./TokenGate";

type AuthState = {
  authorized: boolean;
  checking: boolean;
  login: (token: string) => Promise<void>;
};

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [authorized, setAuthorized] = useState(false);
  const [checking, setChecking] = useState(true);

  useEffect(() => onUnauthorized(() => {
    setToken("");
    setAuthorized(false);
    setChecking(false);
  }), []);

  useEffect(() => {
    let active = true;
    apiFetch<HandlerInfo[]>("/api/v1/handlers")
      .then(() => { if (active) setAuthorized(true); })
      .catch(() => { if (active) setAuthorized(false); })
      .finally(() => { if (active) setChecking(false); });
    return () => { active = false; };
  }, []);

  const login = useCallback(async (token: string) => {
    setToken(token.trim());
    try {
      await apiFetch<HandlerInfo[]>("/api/v1/handlers");
      setAuthorized(true);
    } catch (error) {
      setToken("");
      throw error;
    }
  }, []);

  if (checking) return <div className="boot-screen"><div className="brand-mark">S</div><span>正在连接 SCML</span></div>;
  if (!authorized) return <TokenGate hasSavedToken={Boolean(getToken())} onLogin={login} />;
  return <AuthContext.Provider value={{ authorized, checking, login }}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth 必须在 AuthProvider 内使用");
  return value;
}
