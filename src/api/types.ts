/**
 * Types des contrats API réellement exposés par backend/app.py (v1).
 * Toute divergence constatée avec docs/contracts/CORE_API_CONTRACT_v0.1.md
 * est signalée en commentaire, sans être corrigée ici.
 */

/** Statut d'exécution renvoyé par le backend. Aucun modèle n'est branché :
 *  la valeur observée est toujours `accepted_no_model`. */
export type ExecutionStatus = 'accepted_no_model' | 'completed' | 'failed' | string;

export type MessageRole = 'user' | 'assistant' | 'system';

export interface SessionSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface SessionMessage {
  id: string;
  role: MessageRole;
  content: string;
  created_at: string;
  attachments?: SessionAttachment[];
}

/** Pièce jointe d'un message : métadonnées + référence au document de mémoire. */
export interface SessionAttachment {
  name: string;
  mime: string;
  size: number;
  /** Identifiant du document dans la mémoire documentaire (null si rien d'extrait). */
  document_id: string | null;
  /** Méthode d'extraction réellement employée : `client`, `pdf:pypdf`, `image:ocr`… */
  extract?: string;
  /** Motif lisible quand rien n'a pu être extrait (jamais un mensonge). */
  detail?: string;
  /** Liens trouvés dans le document et **lus en ligne** (contenu récupéré). */
  links?: SessionAttachmentLink[];
}

/** Lien web rencontré dans une pièce jointe (annotation PDF ou URL du texte). */
export interface SessionAttachmentLink {
  url: string;
  /** Code HTTP obtenu, ou null si la lecture a été refusée/échouée. */
  statut: number | null;
  titre: string;
  detail: string;
}

export interface SessionDetail extends SessionSummary {
  messages: SessionMessage[];
}

/** GET /sessions renvoie { items: [...] } sans métadonnées de pagination. */
export interface SessionListResponse {
  items: SessionSummary[];
}

export interface ExecutionInfo {
  status: ExecutionStatus;
  provider_id: string | null;
  model_id: string | null;
  fallback_used: boolean;
}

/** Réponse 202 de POST /sessions/{id}/messages. */
export interface MessageAcceptedResponse {
  session_id: string;
  message: SessionMessage;
  execution: ExecutionInfo;
  warnings: string[];
}

export interface SessionResetResponse {
  session_id: string;
  status: string;
  updated_at: string;
}

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  /**
   * Empreinte de l'interface réellement publiée (`index.html`).
   *
   * Elle change à chaque déploiement : c'est ce qui permet à un onglet resté
   * ouvert de savoir qu'une version plus récente existe — sans que l'utilisateur
   * ait à vider son cache. Chaîne vide si le serveur ne sait pas la calculer.
   */
  build_id?: string;
  timestamp: string;
}

export type CapabilityStatus = 'available' | 'not_configured' | 'unverified' | 'degraded' | 'unavailable';

export interface Capability {
  id: string;
  status: CapabilityStatus;
  verified_at: string | null;
  detail: string;
}

export interface CapabilitiesResponse {
  schema_version: string;
  generated_at: string;
  capabilities: Capability[];
}
