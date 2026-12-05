/**
 * Module API des sessions — couvre uniquement les routes déjà présentes
 * dans backend/app.py. Aucune route n'est ajoutée ici.
 *
 * Contraintes constatées côté backend :
 * - POST /sessions exige un corps JSON (422 sans corps) : on envoie toujours `{}`.
 * - Aucune route DELETE /sessions : la suppression de session n'est pas possible.
 * - POST /sessions/{id}/messages accepte `content` ET `attachments` (pièces jointes
 *   dont le texte a été extrait côté navigateur — le serveur ne devine rien).
 */

import { API_ROUTES, apiConfig } from '../config/env';
import { http } from './http';
import type {
  MessageAcceptedResponse,
  SessionDetail,
  SessionListResponse,
  SessionResetResponse,
  SessionSummary,
} from './types';

export interface CreateSessionInput {
  title?: string;
}

/** Pièce jointe transmise au serveur : métadonnées + contenu (texte ou binaire). */
export interface AttachmentPayload {
  name: string;
  mime: string;
  size: number;
  /** Texte du fichier (`File.text()`), plafonné. Vide pour un binaire. */
  content: string;
  /**
   * Contenu binaire en base64 (`FileReader.readAsDataURL`), envoyé uniquement
   * quand le navigateur ne sait pas lire le fichier : le SERVEUR en extrait alors
   * le texte (pypdf pour un PDF, OCR du modèle pour une image).
   */
  data?: string;
}

export const sessionsApi = {
  /** POST /api/v1/sessions — corps toujours présent, même vide. */
  create: (input: CreateSessionInput = {}): Promise<SessionSummary> =>
    http.request<SessionSummary>(API_ROUTES.sessions, {
      method: 'POST',
      body: input.title ? { title: input.title } : {},
    }),

  /** GET /api/v1/sessions — renvoie { items } sans métadonnées de pagination. */
  list: (): Promise<SessionListResponse> =>
    http.requestWithRetry<SessionListResponse>(API_ROUTES.sessions),

  /** GET /api/v1/sessions/{id} — inclut les messages. */
  get: (id: string): Promise<SessionDetail> =>
    http.request<SessionDetail>(API_ROUTES.session(id)),

  /**
   * POST /api/v1/sessions/{id}/messages — réponse 202 avec execution.status.
   *
   * `attachments` transporte le TEXTE extrait côté navigateur et ses métadonnées.
   * `content` peut être vide si au moins une pièce jointe est fournie : le serveur
   * choisit alors lui-même le libellé affiché (aucun texte parasite inventé ici).
   *
   * Délai LONG (`messageTimeoutMs`) : cet appel déclenche l'extraction des pièces
   * jointes et l'appel du modèle — il dépasse couramment les 8 s des lectures.
   */
  sendMessage: (
    id: string,
    content: string,
    attachments: AttachmentPayload[] = [],
  ): Promise<MessageAcceptedResponse> =>
    http.request<MessageAcceptedResponse>(API_ROUTES.messages(id), {
      method: 'POST',
      body: { content, attachments },
      timeoutMs: apiConfig.messageTimeoutMs,
    }),

  /** POST /api/v1/sessions/{id}/reset — supprime les messages de la session. */
  reset: (id: string): Promise<SessionResetResponse> =>
    http.request<SessionResetResponse>(API_ROUTES.reset(id), { method: 'POST' }),
} as const;
