import type { ApiErrorBody } from './types';

export class ApiError extends Error {
  status: number;
  code: string;
  detail?: Record<string, unknown>;
  constructor(status: number, code: string, message: string, detail?: Record<string, unknown>) {
    super(message);
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

async function parseError(res: Response): Promise<ApiError> {
  let body: ApiErrorBody | null = null;
  try {
    body = (await res.json()) as ApiErrorBody;
  } catch {
    /* ignore */
  }
  const code = body?.error?.code ?? `http_${res.status}`;
  const message = body?.error?.message ?? `请求失败 (${res.status})`;
  return new ApiError(res.status, code, message, body?.error?.detail);
}

async function request<T>(method: string, path: string, body?: unknown, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  let payload: BodyInit | undefined;
  if (body instanceof FormData) {
    payload = body;
  } else if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }
  let res: Response;
  try {
    res = await fetch(path.startsWith('/api') ? path : `/api${path}`, {
      method,
      headers,
      body: payload,
      credentials: 'same-origin',
      ...init,
    });
  } catch {
    throw new ApiError(0, 'network', '无法连接本机服务，请确认 CS2Radar 已启动');
  }
  if (!res.ok) throw await parseError(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const apiGet = <T,>(path: string) => request<T>('GET', path);
export const apiPost = <T,>(path: string, body?: unknown) => request<T>('POST', path, body ?? {});
export const apiPut = <T,>(path: string, body?: unknown) => request<T>('PUT', path, body ?? {});
export const apiPatch = <T,>(path: string, body?: unknown) => request<T>('PATCH', path, body ?? {});
export const apiDelete = <T,>(path: string, body?: unknown) => request<T>('DELETE', path, body);

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  if (e instanceof Error) return e.message;
  return String(e);
}
