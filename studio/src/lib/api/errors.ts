export type StudioErrorKind =
  | "unauthorized"
  | "forbidden"
  | "conflict"
  | "network"
  | "timeout"
  | "aborted"
  | "malformed_response"
  | "http";

export class StudioApiError extends Error {
  readonly kind: StudioErrorKind;
  readonly status: number | null;
  readonly code: string;
  readonly requestId: string | null;

  constructor(options: {
    kind: StudioErrorKind;
    message: string;
    code: string;
    status?: number | null;
    requestId?: string | null;
  }) {
    super(options.message);
    this.name = "StudioApiError";
    this.kind = options.kind;
    this.status = options.status ?? null;
    this.code = options.code;
    this.requestId = options.requestId ?? null;
  }
}

export function isAuthFailure(error: unknown): boolean {
  return (
    error instanceof StudioApiError && (error.kind === "unauthorized" || error.kind === "forbidden")
  );
}

export function isNetworkUnavailable(error: unknown): boolean {
  return error instanceof StudioApiError && (error.kind === "network" || error.kind === "timeout");
}

/**
 * True when a mutating request may have committed on the server even though
 * the client did not receive a reliable acknowledgment.
 */
export function isAmbiguousMutationError(error: unknown): boolean {
  return (
    error instanceof StudioApiError &&
    (error.kind === "network" || error.kind === "timeout" || error.kind === "malformed_response")
  );
}
