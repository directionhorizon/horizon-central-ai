/**
 * Client HTTP centralisé, unique point de sortie réseau du frontend.
 *
 * - base URL lue dans src/config/env.ts
 * - délai maximal par requête (AbortController)
 * - erreurs normalisées en ApiError
 * - aucune clé ni secret n'est jamais transmis
 */

import { apiConfig } from '../config/env';
import { ApiError } from './errors';

export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

export interface RequestOptions {
  method?: HttpMethod;
  /** Corps JSON. `undefined` = pas de corps envoyé. */
  body?: unknown;
  signal?: AbortSignal;
  timeoutMs?: number;
  headers?: Record<string, string>;
}

interface BackendErrorBody {
  detail?: unknown;
}

/**
 * Jeton administrateur : **dernier recours**, pour déverrouiller un nouvel appareil.
 *
 * Il est échangé une seule fois contre une session serveur (cookie HttpOnly),
 * puis **effacé du navigateur** : ensuite, aucune saisie n'est plus demandée.
 */
const TOKEN_STORAGE_KEY = 'horizon-local-ai:admin-token:v1';

const readToken = (): string => {
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY)?.trim() ?? '';
  } catch {
    return '';
  }
};

const forgetToken = (): void => {
  try {
    window.localStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch {
    /* stockage indisponible : rien à effacer */
  }
};

const askToken = (): string => {
  const value = window.prompt('Déverrouillage de cet appareil — jeton HORIZON :')?.trim() ?? '';
  return value;
};

/**
 * Déverrouille l'appareil : échange le jeton (s'il existe) contre une session.
 * Appelé une seule fois par chargement de page, et seulement si l'API répond 401.
 */
const unlock = async (token: string): Promise<boolean> => {
  try {
    const response = await fetch(buildUrl('/api/v1/auth/session'), {
      method: 'POST',
      credentials: 'same-origin',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({
        token,
        device: (navigator.userAgent || '').slice(0, 120),
      }),
    });
    return response.ok;
  } catch {
    return false;
  }
};

let unlockAttempt: Promise<boolean> | null = null;

const ensureUnlocked = (): Promise<boolean> => {
  if (!unlockAttempt) {
    unlockAttempt = (async () => {
      const legacy = readToken();
      const ok = await unlock(legacy);
      // Migration : une fois la session obtenue, plus aucun secret ne reste ici.
      if (ok && legacy) forgetToken();
      return ok;
    })();
  }
  return unlockAttempt;
};

const buildUrl = (path: string): string => {
  const base = apiConfig.baseUrl;
  if (/^https?:\/\//i.test(path)) return path;
  return `${base}${path.startsWith('/') ? path : `/${path}`}`;
};

const extractDetail = (payload: unknown): string | null => {
  if (!payload || typeof payload !== 'object') return null;
  const detail = (payload as BackendErrorBody).detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (item && typeof item === 'object' && 'msg' in item) {
          const msg = (item as { msg?: unknown }).msg;
          return typeof msg === 'string' ? msg : null;
        }
        return null;
      })
      .filter((item): item is string => Boolean(item));
    if (parts.length > 0) return parts.join(' · ');
  }
  return null;
};

const readBody = async (response: Response): Promise<unknown> => {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
};

/**
 * Exécute une requête et désérialise la réponse JSON.
 * `T` est le type attendu du contrat backend.
 */
export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, signal, timeoutMs, headers } = options;
  const controller = new AbortController();
  const effectiveTimeout = timeoutMs ?? apiConfig.timeoutMs;
  let timedOut = false;

  const timeoutId = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, effectiveTimeout);

  const onExternalAbort = () => controller.abort();
  if (signal) {
    if (signal.aborted) controller.abort();
    else signal.addEventListener('abort', onExternalAbort, { once: true });
  }

  try {
    const send = (token: string) =>
      fetch(buildUrl(path), {
        method,
        credentials: 'same-origin',
        signal: controller.signal,
        headers: {
          Accept: 'application/json',
          ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
          ...(token ? { 'X-Horizon-Token': token } : {}),
          ...headers,
        },
        ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
      });

    let response = await send('');

    if (response.status === 401) {
      // 1. Session silencieuse : le cookie de cet appareil, ou la migration du
      //    jeton encore stocké (échangé puis effacé).
      if (await ensureUnlocked()) {
        response = await send('');
      }
      // 2. Dernier recours : un jeton saisi une seule fois, échangé, jamais conservé.
      if (response.status === 401) {
        const token = askToken();
        if (token && (await unlock(token))) {
          unlockAttempt = Promise.resolve(true);
          response = await send('');
        } else if (token) {
          response = await send(token);
        }
      }
    }

    const payload = await readBody(response);

    if (!response.ok) {
      const detail = extractDetail(payload);
      const kind = response.status === 422 ? 'validation' : 'http';
      throw new ApiError({
        kind,
        status: response.status,
        message: detail ?? `HTTP ${response.status} ${response.statusText}`.trim(),
        details: payload,
      });
    }

    if (response.status === 204) return undefined as T;
    return payload as T;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new ApiError({
        kind: timedOut ? 'timeout' : 'aborted',
        message: timedOut
          ? `Délai dépassé (${effectiveTimeout} ms)`
          : 'Requête annulée',
        details: error,
      });
    }
    throw new ApiError({
      kind: 'network',
      message: error instanceof Error ? error.message : 'Échec réseau inconnu',
      details: error,
    });
  } finally {
    window.clearTimeout(timeoutId);
    if (signal) signal.removeEventListener('abort', onExternalAbort);
  }
}

/** Variante avec une seule nouvelle tentative, réservée aux lectures (GET). */
export async function requestWithRetry<T>(
  path: string,
  options: RequestOptions = {},
  retries = 1,
): Promise<T> {
  let lastError: unknown;
  for (let attempt = 0; attempt <= retries; attempt += 1) {
    try {
      return await request<T>(path, options);
    } catch (error) {
      lastError = error;
      const retryable =
        error instanceof ApiError && (error.kind === 'network' || error.kind === 'timeout');
      if (!retryable || attempt === retries) break;
      await new Promise((resolve) => window.setTimeout(resolve, 300 * (attempt + 1)));
    }
  }
  throw lastError;
}

export const http = { request, requestWithRetry } as const;
