import { QueryClient } from "@tanstack/react-query";
import { isAuthFailure } from "@/lib/api/errors";

/**
 * Shared TanStack Query client configured for a modest 8 GB local laptop:
 * - Never retries 401/403 authorization failures.
 * - Bounded retry (1 attempt) for transient network/server errors.
 * - Disables aggressive window-focus refetch storms.
 */
export function createStudioQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: (failureCount, error) => {
          if (isAuthFailure(error)) {
            return false;
          }
          return failureCount < 1;
        },
        retryDelay: 1000,
        refetchOnWindowFocus: false,
        refetchOnReconnect: true,
        gcTime: 5 * 60_000,
      },
      mutations: {
        retry: false,
      },
    },
  });
}
