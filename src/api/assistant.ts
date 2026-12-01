/** API de l'assistant d'enregistrement — routes réelles /api/v1/assistant. */
import { API_ROUTES } from '../config/env';
import { http } from './http';

export interface ProposedSystem {
  name: string;
  kind: string;
  version: string;
  status: string;
  description_fr: string;
  config: Record<string, string | number>;
}

export interface ProposedAgent {
  name: string;
  role: 'orchestrator' | 'specialist';
  description_fr: string;
  description_en: string;
  spec: string;
  competences: string[];
  outils: string[];
}

export interface SystemProposal {
  systeme: ProposedSystem;
  agents: ProposedAgent[];
  lacunes: string[];
  doublons_possible: Array<{ system_id: string; name: string; mots_communs: string[] }>;
  documents_proposes: { spec_md: string; soul_md: string };
  fournis: { spec_md: boolean; soul_md: boolean };
  usage: Record<string, number>;
  model?: string | null;
  provider?: string | null;
  ecriture: string;
}

export interface SystemCreationResult {
  systeme: { id: string; name: string; status: string };
  agents: Array<{ id: string; name: string; role: string }>;
  documents: Array<{ id: string; title: string }>;
}

export const assistantApi = {
  /** Propose un système complet. Aucune écriture : rien n'est créé. */
  proposer: (input: { domain: string; spec_md?: string; soul_md?: string }): Promise<SystemProposal> =>
    http.request<SystemProposal>(API_ROUTES.assistantProposition, { method: 'POST', body: input }),

  /** Crée le système validé (système + agents + attributions + documents). */
  creer: (input: {
    systeme: ProposedSystem;
    agents: ProposedAgent[];
    documents_proposes: Record<string, string>;
    project_id?: string;
  }): Promise<SystemCreationResult> =>
    http.request<SystemCreationResult>(API_ROUTES.assistantCreation, { method: 'POST', body: input }),
} as const;
