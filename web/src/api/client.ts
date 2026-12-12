import createClient, { type Middleware } from "openapi-fetch";
import type { components, paths } from "./schema";
import { useAuth } from "../store/auth";

export type Schemas = components["schemas"];

/** RFC 9457 problem details, as every API error is returned (HLD §9.1). */
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

const onUnauthorized: Middleware = {
  onResponse({ response, request }) {
    if (response.status === 401 && !request.url.includes("/auth/")) useAuth.getState().setAuthed(false);
    return response;
  },
};

export const api = createClient<paths>({ baseUrl: "", credentials: "same-origin" });
api.use(onUnauthorized);

/** Unwrap an openapi-fetch result: return data or throw ApiError with the problem detail. */
export function unwrap<T>(res: { data?: T; error?: unknown; response: Response }): T {
  if (res.error !== undefined || res.data === undefined) {
    const p = res.error as { detail?: string; title?: string } | undefined;
    throw new ApiError(res.response.status, p?.detail ?? p?.title ?? `HTTP ${res.response.status}`);
  }
  return res.data;
}
