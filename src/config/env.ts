/**
 * Configuration runtime du frontend.
 *
 * Une seule source de vérité pour l'URL du backend et les chemins d'API.
 * Aucune clé, aucun secret, aucun token n'est lu ici : uniquement des URL publiques.
 */

/**
 * Par défaut : même origine que l'interface (`''`), donc aucune adresse en dur.
 * C'est indispensable dès que l'application n'est plus ouverte sur la machine
 * qui l'héberge (test distant, HTTPS, domaine public) : `127.0.0.1` désignerait
 * alors le poste du visiteur et non le serveur.
 */
const DEFAULT_API_BASE_URL = '';

const trimTrailingSlashes = (value: string): string => value.replace(/\/+$/, '');

const readBaseUrl = (): string => {
  const raw = import.meta.env.VITE_HORIZON_API_URL as string | undefined;
  if (typeof raw === 'string' && raw.trim().length > 0) {
    return trimTrailingSlashes(raw.trim());
  }
  return DEFAULT_API_BASE_URL;
};

const readTimeout = (): number => {
  const raw = Number(import.meta.env.VITE_HORIZON_API_TIMEOUT_MS);
  if (Number.isFinite(raw) && raw > 0) return raw;
  return 8000;
};

/**
 * Délai d'un ENVOI DE MESSAGE — volontairement long, et distinct des lectures.
 *
 * Un envoi déclenche le VRAI travail : extraction des pièces jointes (PDF, OCR…)
 * puis appel du modèle. Mesuré en production : ~11 s pour un simple PDF, bien
 * au-delà des 8 s ci-dessus. Un délai trop court fait **abandonner une requête
 * que le serveur, lui, mène à bien** : le client croit que rien ne s'est passé
 * alors que la réponse existe. On laisse donc plusieurs minutes.
 */
const readMessageTimeout = (): number => {
  const raw = Number(import.meta.env.VITE_HORIZON_MESSAGE_TIMEOUT_MS);
  if (Number.isFinite(raw) && raw > 0) return raw;
  return 180000;
};

export const API_ROUTES = {
  health: '/api/v1/health',
  capabilities: '/api/v1/capabilities',
  sessions: '/api/v1/sessions',
  session: (id: string) => `/api/v1/sessions/${encodeURIComponent(id)}`,
  messages: (id: string) => `/api/v1/sessions/${encodeURIComponent(id)}/messages`,
  reset: (id: string) => `/api/v1/sessions/${encodeURIComponent(id)}/reset`,

  projects: '/api/v1/projects',
  project: (id: string) => `/api/v1/projects/${encodeURIComponent(id)}`,

  orchestrators: '/api/v1/orchestrators',
  orchestrator: (id: string) => `/api/v1/orchestrators/${encodeURIComponent(id)}`,
  orchestratorCheck: (id: string) => `/api/v1/orchestrators/${encodeURIComponent(id)}/check`,
  orchestratorCapabilities: (id: string) => `/api/v1/orchestrators/${encodeURIComponent(id)}/capabilities`,
  orchestratorCapability: (id: string, capabilityId: string) =>
    `/api/v1/orchestrators/${encodeURIComponent(id)}/capabilities/${encodeURIComponent(capabilityId)}`,
  orchestratorProjects: (id: string) => `/api/v1/orchestrators/${encodeURIComponent(id)}/projects`,
  orchestratorProject: (id: string, projectId: string) =>
    `/api/v1/orchestrators/${encodeURIComponent(id)}/projects/${encodeURIComponent(projectId)}`,
  orchestratorModel: (id: string) => `/api/v1/orchestrators/${encodeURIComponent(id)}/model`,

  missions: '/api/v1/missions',
  mission: (id: string) => `/api/v1/missions/${encodeURIComponent(id)}`,
  missionSteps: (id: string) => `/api/v1/missions/${encodeURIComponent(id)}/steps`,
  missionStep: (id: string, stepId: string) =>
    `/api/v1/missions/${encodeURIComponent(id)}/steps/${encodeURIComponent(stepId)}`,
  missionCheckpoints: (id: string) => `/api/v1/missions/${encodeURIComponent(id)}/checkpoints`,
  missionDispatch: (id: string) => `/api/v1/missions/${encodeURIComponent(id)}/dispatch`,
  missionRuns: (id: string) => `/api/v1/missions/${encodeURIComponent(id)}/runs`,
  missionRun: (id: string, runId: string) =>
    `/api/v1/missions/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}`,
  missionRunStop: (id: string, runId: string) =>
    `/api/v1/missions/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}/stop`,
  missionRunApproval: (id: string, runId: string) =>
    `/api/v1/missions/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}/approval`,
  missionRunClarify: (id: string, runId: string) =>
    `/api/v1/missions/${encodeURIComponent(id)}/runs/${encodeURIComponent(runId)}/clarify`,

  models: '/api/v1/models',
  model: (id: string) => `/api/v1/models/${encodeURIComponent(id)}`,
  modelTest: (id: string) => `/api/v1/models/${encodeURIComponent(id)}/test`,
  modelSelection: '/api/v1/settings/model-selection',

  documents: '/api/v1/documents',
  document: (id: string) => `/api/v1/documents/${encodeURIComponent(id)}`,

  // Assistant d'enregistrement : proposition (aucune écriture) puis création validée.
  assistantProposition: '/api/v1/assistant/systemes/proposition',
  assistantCreation: '/api/v1/assistant/systemes/creation',

  coreRoute: '/api/v1/core/route',
  corePlan: '/api/v1/core/plan',

  operations: '/api/v1/operations',
  systemMetrics: '/api/v1/system/metrics',
  systemStatus: '/api/v1/system/status',
  systemConnectivity: '/api/v1/system/connectivity',
  systemUpdate: '/api/v1/system/update',

  syncStatus: '/api/v1/sync/status',
  syncQueue: '/api/v1/sync/queue',
  syncPush: '/api/v1/sync/push',
  syncPull: '/api/v1/sync/pull',
  syncRetry: '/api/v1/sync/retry',
  syncConflicts: '/api/v1/sync/conflicts',
  syncConflictResolve: (id: string) => `/api/v1/sync/conflicts/${encodeURIComponent(id)}/resolve`,

  integrations: '/api/v1/integrations',
  integrationsCatalog: '/api/v1/integrations/catalog',
  integration: (id: string) => `/api/v1/integrations/${encodeURIComponent(id)}`,
  integrationTest: (id: string) => `/api/v1/integrations/${encodeURIComponent(id)}/test`,
  integrationsOauthProviders: '/api/v1/integrations/oauth/providers',
  integrationOauthStart: (provider: string, name = '') =>
    `/api/v1/integrations/oauth/${encodeURIComponent(provider)}/start${name ? `?name=${encodeURIComponent(name)}` : ''}`,

  skills: '/api/v1/skills',
  skillsCategories: '/api/v1/skills/categories',
  skillsImport: '/api/v1/skills/import',
  skill: (id: string) => `/api/v1/skills/${encodeURIComponent(id)}`,
  orchestratorSkills: (id: string) => `/api/v1/orchestrators/${encodeURIComponent(id)}/skills`,
  orchestratorSkill: (id: string, skillId: string) =>
    `/api/v1/orchestrators/${encodeURIComponent(id)}/skills/${encodeURIComponent(skillId)}`,
  agents: '/api/v1/agents',
  agentSkills: (id: string) => `/api/v1/agents/${encodeURIComponent(id)}/skills`,
  agentSkill: (id: string, skillId: string) =>
    `/api/v1/agents/${encodeURIComponent(id)}/skills/${encodeURIComponent(skillId)}`,

  payments: '/api/v1/payments',
  payment: (id: string) => `/api/v1/payments/${encodeURIComponent(id)}`,
  paymentProviders: '/api/v1/payments/providers',
  paymentStats: '/api/v1/payments/stats',
  paymentPayout: '/api/v1/payments/payout',
  paymentEvents: '/api/v1/payments/events',
  paymentRefund: (id: string) => `/api/v1/payments/${encodeURIComponent(id)}/refund`,
  paymentSync: (id: string) => `/api/v1/payments/${encodeURIComponent(id)}/sync`,
  paymentReconcile: '/api/v1/payments/reconcile',

  adminDiagnostics: '/api/v1/admin/diagnostics',
} as const;

export const apiConfig = {
  baseUrl: readBaseUrl(),
  timeoutMs: readTimeout(),
  messageTimeoutMs: readMessageTimeout(),
  routes: API_ROUTES,
} as const;

export type ApiConfig = typeof apiConfig;
