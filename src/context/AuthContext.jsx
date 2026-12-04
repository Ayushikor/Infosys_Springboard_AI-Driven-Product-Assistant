import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";

import { apiClient } from "../api/apiClient";

const AuthContext = createContext(null);

// Reuse an in-flight session check during React StrictMode effect replay.
let sessionRestorePromise = null;

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [isLoading, setIsLoading] = useState(true);

  const refreshUser = useCallback(async () => {
    if (!sessionRestorePromise) {
      sessionRestorePromise = (async () => {
        try {
          return await apiClient.auth.currentUser?.();
        } finally {
          sessionRestorePromise = null;
        }
      })();
    }

    try {
      const res = await sessionRestorePromise;

      if (res?.success && res.data?.user) {
        setUser(res.data.user);
        return res.data.user;
      }

      setUser(null);
      return null;
    } catch (error) {
      console.error("Session restoration failed:", error);
      setUser(null);
      return null;
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    refreshUser();
  }, [refreshUser]);

  const login = useCallback(async (email, password, remember) => {
    const res = await apiClient.auth.login(email, password, remember);
    if (res?.success && res.data?.user) setUser(res.data.user);
    return res;
  }, []);

  const register = useCallback(async (payload) => {
    return apiClient.auth.register(payload);
  }, []);

  const logout = useCallback(async () => {
    try {
      return await apiClient.auth.logout();
    } finally {
      setUser(null);
    }
  }, []);

  const value = useMemo(
    () => ({
      user,
      isAuthenticated: !!user,
      isLoading,
      login,
      register,
      logout,
      refreshUser,
    }),
    [user, isLoading, login, register, logout, refreshUser]
  );

  return (
    <AuthContext.Provider value={value}>
      {children}
    </AuthContext.Provider>
  );
}

export const useAuth = () => {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
};
