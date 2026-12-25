import { createContext, useCallback, useContext, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { createApiClient } from "@/lib/api/client";
import type { StudioApiClient } from "@/lib/api/client";
import { StudioApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/query/keys";
import type { AuthMeResponse, SafeRuntimeStatus } from "@/types/api";

export interface AuthContextValue {
  /** Monotonically incremented on every connect/disconnect/replace. */
  sessionId: number;
  /** True only after a real authorized backend request succeeded. */
  isAuthenticated: boolean;
  /** True while verifying a supplied token against the runtime API. */
  isConnecting: boolean;
  /** Error from the most recent connection attempt, if any. */
  authError: StudioApiError | null;
  /** Safe status returned when credentials were validated (omits raw DB path). */
  validatedStatus: SafeRuntimeStatus | null;
  /** Server-derived identity and capability list from GET /api/v1/auth/me (never inferred from tokens). */
  identity: AuthMeResponse | null;
  /** Convenience presentation check against server-derived capabilities (NOT a security boundary). */
  hasCapability: (capability: string) => boolean;
  /** Shared API client bound to the in-memory token ref. */
  apiClient: StudioApiClient;
  /** Validate and store a bearer token in memory only. */
  connect: (rawToken: string) => Promise<boolean>;
  /** Clear token from memory, cancel in-flight requests, and purge auth cache. */
  disconnect: (reason?: StudioApiError) => void;
  /** Clear the displayed connection error. */
  clearAuthError: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export interface AuthProviderProps {
  children: ReactNode;
  apiClientOverride?: StudioApiClient;
}

export function AuthProvider({ children, apiClientOverride }: AuthProviderProps) {
  const queryClient = useQueryClient();
  // Bearer token lives exclusively in React memory (never localStorage/sessionStorage/URL/logs).
  const tokenRef = useRef<string | null>(null);
  const connectAbortRef = useRef<AbortController | null>(null);

  const [sessionId, setSessionId] = useState(0);
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [isConnecting, setIsConnecting] = useState(false);
  const [authError, setAuthError] = useState<StudioApiError | null>(null);
  const [validatedStatus, setValidatedStatus] = useState<SafeRuntimeStatus | null>(null);
  const [identity, setIdentity] = useState<AuthMeResponse | null>(null);

  const apiClient = useMemo(
    () =>
      apiClientOverride ??
      // eslint-disable-next-line react-hooks/refs -- getToken is invoked lazily during network requests, never during render.
      createApiClient({
        getToken: () => tokenRef.current,
      }),
    [apiClientOverride],
  );

  const purgeAuthenticatedState = useCallback(
    async (prevSessionId: number) => {
      await queryClient.cancelQueries({
        queryKey: queryKeys.authenticatedRoot(prevSessionId),
      });
      queryClient.removeQueries({
        queryKey: ["session"],
      });
    },
    [queryClient],
  );

  const disconnect = useCallback(
    (reason?: StudioApiError) => {
      connectAbortRef.current?.abort();
      connectAbortRef.current = null;
      tokenRef.current = null;
      setIsAuthenticated(false);
      setIsConnecting(false);
      setValidatedStatus(null);
      setIdentity(null);
      setAuthError(reason ?? null);
      setSessionId((prev) => {
        void purgeAuthenticatedState(prev);
        return prev + 1;
      });
    },
    [purgeAuthenticatedState],
  );

  const connect = useCallback(
    async (rawToken: string): Promise<boolean> => {
      const candidate = rawToken.trim();
      if (!candidate) {
        setAuthError(
          new StudioApiError({
            kind: "unauthorized",
            code: "MISSING_TOKEN",
            message: "Enter a local runtime bearer token to connect.",
          }),
        );
        return false;
      }

      // Cancel any previous connection probe and clear prior session cache before switching.
      connectAbortRef.current?.abort();
      const abortController = new AbortController();
      connectAbortRef.current = abortController;

      setIsConnecting(true);
      setAuthError(null);

      // Clear any previous authenticated session immediately so old data cannot linger.
      tokenRef.current = null;
      setIsAuthenticated(false);
      setValidatedStatus(null);
      setIdentity(null);
      const nextSessionId = sessionId + 1;
      setSessionId(nextSessionId);
      await purgeAuthenticatedState(sessionId);

      try {
        const status = await apiClient.getRuntimeStatus({
          tokenOverride: candidate,
          signal: abortController.signal,
        });

        if (abortController.signal.aborted) {
          return false;
        }

        // Fetch server-derived identity/capabilities from GET /api/v1/auth/me.
        // If unavailable (e.g. older server), leave identity null rather than inferring roles.
        let resolvedIdentity: AuthMeResponse | null = null;
        try {
          resolvedIdentity = await apiClient.getAuthMe({
            tokenOverride: candidate,
            signal: abortController.signal,
          });
        } catch {
          resolvedIdentity = null;
        }

        tokenRef.current = candidate;
        setValidatedStatus(status);
        setIdentity(resolvedIdentity);
        setIsAuthenticated(true);
        setIsConnecting(false);
        setAuthError(null);
        queryClient.setQueryData(queryKeys.runtimeStatus(nextSessionId), status);
        if (resolvedIdentity) {
          queryClient.setQueryData(queryKeys.authMe(nextSessionId), resolvedIdentity);
        }
        return true;
      } catch (err) {
        if (abortController.signal.aborted) {
          return false;
        }
        tokenRef.current = null;
        setIsAuthenticated(false);
        setValidatedStatus(null);
        setIdentity(null);
        setIsConnecting(false);
        setAuthError(
          err instanceof StudioApiError
            ? err
            : new StudioApiError({
                kind: "network",
                code: "CONNECT_FAILED",
                message: "Unable to validate runtime credentials.",
              }),
        );
        return false;
      }
    },
    [apiClient, purgeAuthenticatedState, queryClient, sessionId],
  );

  const clearAuthError = useCallback(() => {
    setAuthError(null);
  }, [setAuthError]);

  const hasCapability = useCallback(
    (capability: string): boolean => {
      if (!isAuthenticated || !identity) {
        return false;
      }
      return identity.capabilities.includes(capability);
    },
    [identity, isAuthenticated],
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      sessionId,
      isAuthenticated,
      isConnecting,
      authError,
      validatedStatus,
      identity,
      hasCapability,
      apiClient,
      connect,
      disconnect,
      clearAuthError,
    }),
    [
      sessionId,
      isAuthenticated,
      isConnecting,
      authError,
      validatedStatus,
      identity,
      hasCapability,
      apiClient,
      connect,
      disconnect,
      clearAuthError,
    ],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider.");
  }
  return ctx;
}
