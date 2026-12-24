import type { ReactNode } from "react";
import { ConnectPanel } from "./ConnectPanel";
import { useAuth } from "./AuthContext";

/**
 * Shared guard for read-only authenticated views in Stage 14A.
 * When disconnected, renders the explicit in-memory token connection panel.
 */
export function RequireSession({ children }: { children: ReactNode }) {
  const { isAuthenticated } = useAuth();
  if (!isAuthenticated) {
    return (
      <div className="py-6">
        <ConnectPanel />
      </div>
    );
  }
  return <>{children}</>;
}
