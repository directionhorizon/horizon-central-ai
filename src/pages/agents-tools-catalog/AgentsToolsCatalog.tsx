import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Boxes, CheckCircle2, ExternalLink, Loader2, Network, Plug, RefreshCw, ShieldQuestion } from 'lucide-react';
import { orchestratorsApi } from '../../api/orchestrators';
import { integrationsApi } from '../../api/integrations';
import { agentsApi } from '../../api/agents';
import { describeApiError } from '../../api/errors';
import { PageHeader } from '../../components/PageHeader';
import type { Agent, Integration, Orchestrator, SkillSummary } from '../../api/entities';

/**
 * Espace « Outils, agents et services ».
 *
 * Toutes les lignes affichées proviennent du moteur : orchestrateurs réellement
 * enregistrés et connexions réellement déclarées. Aucun environnement fictif.
 * Chaque domaine a sa page dédiée : on y renvoie au lieu de dupliquer.
 */

const HEALTH_LABEL: Record<string, string> = {
  available: 'Vérifié disponible',
  unavailable: 'Injoignable',
  degraded: 'Dégradé',
  unverified: 'Non vérifié',
};

const INTEGRATION_LABEL: Record<string, string> = {
  connected: 'Connecté (vérifié)',
  not_configured: 'Non configuré',
  pending: 'En attente',
  expired: 'Expiré',
  unavailable: 'Indisponible',
  error: 'Erreur',
  partial: 'Partiel',
};

export const AgentsToolsCatalog = () => {
  const navigate = useNavigate();
  const [orchestrators, setOrchestrators] = useState<Orchestrator[]>([]);
  const [integrations, setIntegrations] = useState<Integration[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  /* Lecture seule : les compétences s'attribuent dans l'espace Compétences. */
  const [agentSkills, setAgentSkills] = useState<Record<string, SkillSummary[]>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    setLoading(true);
    try {
      const [registry, connections, agentList] = await Promise.all([
        orchestratorsApi.list(),
        integrationsApi.list(),
        agentsApi.list({ status: 'active' }),
      ]);
      setOrchestrators(registry.items ?? []);
      setIntegrations(connections.items ?? []);
      setAgents(agentList.items ?? []);
      const linked = await Promise.all(
        (agentList.items ?? []).map(async (agent) => {
          const attached = await agentsApi.listSkills(agent.id);
          return [agent.id, attached.items ?? []] as const;
        }),
      );
      setAgentSkills(Object.fromEntries(linked));
    } catch (caught) {
      setError(describeApiError(caught));
    } finally {
      setLoading(false);
    }
  }, []);

  /* Les compétences s'attribuent depuis l'espace Compétences — titulaire unique de l'action. */

  useEffect(() => {
    void load();
  }, [load]);

  const available = orchestrators.filter((item) => item.health_status === 'available').length;
  const connected = integrations.filter((item) => item.status === 'connected').length;

  return (
    <div className="min-h-screen bg-[var(--background)] text-[var(--foreground)]">
      <div className="mx-auto w-full max-w-[1500px] px-6 py-8 lg:px-10">
        <PageHeader
          eyebrow="HORIZON CENTRAL AI · AGENTS & OUTILS"
          title="Ce que HORIZON peut réellement mobiliser"
          subtitle="Quels agents et quels services sont réellement déclarés et joignables — les listes viennent du moteur. Les compétences s’y lisent, mais s’attribuent dans Compétences."
          mark
          actions={
            <>
              <button type="button" className="hz-btn" onClick={() => void load()}>
                <RefreshCw size={12} className={loading ? 'animate-spin' : ''} /> Actualiser
              </button>
              <button type="button" className="hz-btn" onClick={() => navigate('/orchestrators')}>
                <Network size={12} /> Gérer les orchestrateurs
              </button>
              <button type="button" className="hz-btn" onClick={() => navigate('/integrations')}>
                <Plug size={12} /> Gérer les connexions
              </button>
            </>
          }
        />

        {error && <p className="hz-hint mb-4 text-amber-200">{error}</p>}

        <section className="hz-panel mb-4 p-4">
          <p className="hz-eyebrow">Lecture rapide</p>
          <div className="mt-2 grid gap-2 sm:grid-cols-3">
            <p className="hz-hint">
              <strong className="text-[var(--foreground)]">{orchestrators.length}</strong> orchestrateur(s) —
              <strong className="text-[var(--foreground)]"> {available}</strong> vérifié(s) disponible(s)
            </p>
            <p className="hz-hint">
              <strong className="text-[var(--foreground)]">{integrations.length}</strong> connexion(s) —
              <strong className="text-[var(--foreground)]"> {connected}</strong> vérifiée(s) réellement
            </p>
            <p className="hz-hint">
              Aucun outil n’est exécuté depuis cette page : elle décrit, elle n’agit pas.
            </p>
          </div>
        </section>

        <section className="hz-panel mb-4 p-0">
          <div className="flex items-center justify-between border-b border-[var(--border)] px-4 py-3">
            <p className="hz-eyebrow">Orchestrateurs (agents) enregistrés</p>
            <button type="button" className="hz-btn hz-btn--ghost" onClick={() => navigate('/orchestrators')}>
              Ouvrir le registre <ExternalLink size={11} className="ml-1 inline" />
            </button>
          </div>
          {loading ? (
            <p className="hz-hint flex items-center gap-2 p-4">
              <Loader2 size={12} className="animate-spin" /> Chargement…
            </p>
          ) : orchestrators.length === 0 ? (
            <p className="hz-hint p-4">
              Aucun orchestrateur enregistré. Créez-en un depuis la page Orchestrateurs pour qu’il
              apparaisse ici.
            </p>
          ) : (
            <ul className="divide-y divide-[var(--border)]">
              {orchestrators.map((item) => (
                <li key={item.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                  <span className="text-sm font-medium text-[var(--foreground)]">{item.name}</span>
                  <span className="hz-badge">{item.kind}</span>
                  <span
                    className={
                      item.health_status === 'available' ? 'hz-badge hz-badge--ok' : 'hz-badge hz-badge--warn'
                    }
                  >
                    {HEALTH_LABEL[item.health_status] ?? item.health_status}
                  </span>
                  <span className="hz-hint">
                    {item.skills.length} compétence(s) ajoutée(s) · statut {item.status}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="hz-panel mb-4 p-0">
          <div className="flex items-center justify-between border-b border-[var(--border)] px-4 py-3">
            <p className="hz-eyebrow">Agents et compétences</p>
            <span className="hz-hint">{agents.length} agent(s) actif(s)</span>
          </div>
          {loading ? (
            <p className="hz-hint flex items-center gap-2 p-4">
              <Loader2 size={12} className="animate-spin" /> Chargement…
            </p>
          ) : agents.length === 0 ? (
            <p className="hz-hint p-4">Aucun agent actif enregistré.</p>
          ) : (
            <ul className="divide-y divide-[var(--border)]">
              {agents.map((agent) => {
                const attached = agentSkills[agent.id] ?? [];
                return (
                  <li key={agent.id} className="px-4 py-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium text-[var(--foreground)]">{agent.name}</span>
                      <span className="hz-badge">{agent.role}</span>
                      <span className="hz-hint">{agent.orchestrator_id}</span>
                    </div>
                    <div className="mt-2 flex flex-wrap items-center gap-1.5">
                      {attached.length === 0 ? (
                        <span className="hz-hint">Aucune compétence rattachée.</span>
                      ) : (
                        attached.map((skill) => (
                          <span
                            key={skill.id}
                            className="inline-flex items-center gap-1 rounded-full border border-cyan-400/20 bg-cyan-400/10 px-2 py-0.5 text-[11px] text-cyan-100"
                          >
                            {skill.name}
                          </span>
                        ))
                      )}
                      <button
                        type="button"
                        onClick={() => navigate('/skills')}
                        className="rounded-lg border border-[var(--border)] bg-[var(--hover)] px-2 py-1 text-[11px] text-[var(--foreground)] hover:border-cyan-400/40 hover:text-cyan-100"
                      >
                        Attribuer depuis les compétences
                        <ExternalLink size={10} className="ml-1 inline" />
                      </button>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        <section className="hz-panel p-0">
          <div className="flex items-center justify-between border-b border-[var(--border)] px-4 py-3">
            <p className="hz-eyebrow">Services et applications connectés</p>
            <button type="button" className="hz-btn hz-btn--ghost" onClick={() => navigate('/integrations')}>
              Ouvrir les connexions <ExternalLink size={11} className="ml-1 inline" />
            </button>
          </div>
          {loading ? (
            <p className="hz-hint flex items-center gap-2 p-4">
              <Loader2 size={12} className="animate-spin" /> Chargement…
            </p>
          ) : integrations.length === 0 ? (
            <p className="hz-hint p-4">
              Aucune connexion déclarée. Ajoutez-en une depuis la page Connexions : le nom de la
              variable de clé suffit, la valeur reste côté moteur.
            </p>
          ) : (
            <ul className="divide-y divide-[var(--border)]">
              {integrations.map((item) => (
                <li key={item.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                  <span className="text-sm font-medium text-[var(--foreground)]">{item.name}</span>
                  <span className="hz-badge">{item.category}</span>
                  <span className={item.status === 'connected' ? 'hz-badge hz-badge--ok' : 'hz-badge hz-badge--warn'}>
                    {INTEGRATION_LABEL[item.status] ?? item.status}
                  </span>
                  <span className="hz-hint">
                    {item.endpoint_host || 'aucun endpoint'}
                    {item.last_checked_at
                      ? ` · testé le ${new Date(item.last_checked_at).toLocaleString()}`
                      : ' · jamais testé'}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>

        <p className="hz-hint mt-6 flex items-center gap-1.5">
          <ShieldQuestion size={12} /> Une ligne n’est « vérifiée » qu’après un test réel exécuté par
          le moteur. <CheckCircle2 size={12} /> Aucune donnée de démonstration sur cette page.
        </p>
      </div>
    </div>
  );
};
