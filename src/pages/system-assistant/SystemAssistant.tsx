import { useState } from 'react';
import { Plus, Sparkles, Trash2, AlertTriangle, CheckCircle2, Loader2 } from 'lucide-react';
import { assistantApi, type ProposedAgent, type SystemProposal } from '../../api/assistant';

/**
 * Assistant d'enregistrement d'un système d'orchestration.
 *
 * Étape 1 : décrire le domaine → l'assistant PROPOSE (aucune écriture).
 * Étape 2 : relire, corriger, puis CRÉER (système + agents + attributions + documents).
 */
export function SystemAssistant() {
  const [domain, setDomain] = useState('');
  const [specMd, setSpecMd] = useState('');
  const [soulMd, setSoulMd] = useState('');
  const [proposal, setProposal] = useState<SystemProposal | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [created, setCreated] = useState<{ id: string; name: string; agents: number } | null>(null);

  const updateAgent = (index: number, patch: Partial<ProposedAgent>) => {
    setProposal((current) => {
      if (!current) return current;
      const agents = current.agents.map((agent, position) =>
        position === index ? { ...agent, ...patch } : agent,
      );
      return { ...current, agents };
    });
  };

  const removeAgent = (index: number) => {
    setProposal((current) =>
      current
        ? { ...current, agents: current.agents.filter((_, position) => position !== index) }
        : current,
    );
  };

  const addAgent = () => {
    setProposal((current) =>
      current
        ? {
            ...current,
            agents: [
              ...current.agents,
              {
                name: 'Nouveau spécialiste',
                role: 'specialist' as const,
                description_fr: '',
                description_en: '',
                spec: '',
                competences: [],
                outils: [],
              },
            ],
          }
        : current,
    );
  };

  const propose = async () => {
    setBusy(true);
    setError('');
    setCreated(null);
    try {
      const result = await assistantApi.proposer({ domain, spec_md: specMd, soul_md: soulMd });
      setProposal(result);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Proposition impossible.');
    } finally {
      setBusy(false);
    }
  };

  const create = async () => {
    if (!proposal) return;
    setBusy(true);
    setError('');
    try {
      const result = await assistantApi.creer({
        systeme: proposal.systeme,
        agents: proposal.agents,
        documents_proposes: proposal.documents_proposes,
      });
      setCreated({ id: result.systeme.id, name: result.systeme.name, agents: result.agents.length });
      setProposal(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Création impossible.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <header className="space-y-2">
        <p className="hz-eyebrow">Assistant d'enregistrement</p>
        <h2 className="text-xl font-semibold">Créer un nouveau système d'orchestration</h2>
        <p className="text-sm opacity-80">
          Décrivez le métier : l'assistant propose une fiche système et ses agents, au même format que
          les systèmes existants. <strong>Rien n'est créé</strong> avant votre validation. Un appel au
          modèle par proposition.
        </p>
      </header>

      <section className="space-y-3 rounded-lg border border-slate-700 p-4">
        <label className="block text-sm font-medium" htmlFor="domaine">
          Domaine du système (une phrase)
        </label>
        <textarea
          id="domaine"
          className="h-24 w-full rounded border border-slate-600 bg-transparent p-2 text-sm"
          value={domain}
          onChange={(event) => setDomain(event.target.value)}
          placeholder="Service client : reclamations, remboursements, suivi de commande, satisfaction."
        />
        <details className="text-sm">
          <summary className="cursor-pointer opacity-80">
            Documents existants (spécification, soul) — optionnel
          </summary>
          <div className="mt-3 space-y-3">
            <textarea
              className="h-24 w-full rounded border border-slate-600 bg-transparent p-2 text-xs"
              value={specMd}
              onChange={(event) => setSpecMd(event.target.value)}
              placeholder="Coller ici votre spec.md existante (facultatif)"
            />
            <textarea
              className="h-24 w-full rounded border border-slate-600 bg-transparent p-2 text-xs"
              value={soulMd}
              onChange={(event) => setSoulMd(event.target.value)}
              placeholder="Coller ici votre soul.md existant (facultatif)"
            />
          </div>
        </details>
        <button
          type="button"
          onClick={propose}
          disabled={busy || domain.trim().length < 10}
          className="inline-flex items-center gap-2 rounded bg-sky-600 px-3 py-2 text-sm font-medium text-[var(--foreground)] disabled:opacity-40"
        >
          {busy ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} />}
          Proposer un système
        </button>
        {error && (
          <p className="flex items-center gap-2 text-sm text-amber-400">
            <AlertTriangle size={14} /> {error}
          </p>
        )}
        {created && (
          <p className="flex items-center gap-2 text-sm text-emerald-400">
            <CheckCircle2 size={14} /> Système « {created.name} » créé ({created.agents} agent(s)) —
            identifiant {created.id}
          </p>
        )}
      </section>

      {proposal && (
        <section className="space-y-4 rounded-lg border border-slate-700 p-4">
          <h3 className="text-lg font-semibold">Proposition à valider</h3>

          <div className="grid gap-3 md:grid-cols-2">
            <label className="text-sm">
              Nom du système
              <input
                className="mt-1 w-full rounded border border-slate-600 bg-transparent p-2"
                value={proposal.systeme.name}
                onChange={(event) =>
                  setProposal({
                    ...proposal,
                    systeme: { ...proposal.systeme, name: event.target.value },
                  })
                }
              />
            </label>
            <label className="text-sm">
              Statut proposé
              <input
                className="mt-1 w-full rounded border border-slate-600 bg-transparent p-2 opacity-70"
                value={proposal.systeme.status}
                readOnly
              />
            </label>
            <label className="text-sm md:col-span-2">
              Description (lue par le routeur de la direction)
              <textarea
                className="mt-1 h-20 w-full rounded border border-slate-600 bg-transparent p-2"
                value={proposal.systeme.description_fr}
                onChange={(event) =>
                  setProposal({
                    ...proposal,
                    systeme: { ...proposal.systeme, description_fr: event.target.value },
                  })
                }
              />
            </label>
            <label className="text-sm">
              Étapes maximum
              <input
                type="number"
                className="mt-1 w-full rounded border border-slate-600 bg-transparent p-2"
                value={Number(proposal.systeme.config.max_steps ?? 4)}
                onChange={(event) =>
                  setProposal({
                    ...proposal,
                    systeme: {
                      ...proposal.systeme,
                      config: { ...proposal.systeme.config, max_steps: Number(event.target.value) },
                    },
                  })
                }
              />
            </label>
            <label className="text-sm">
              Appels d'outils maximum par étape
              <input
                type="number"
                className="mt-1 w-full rounded border border-slate-600 bg-transparent p-2"
                value={Number(proposal.systeme.config.max_tool_calls ?? 2)}
                onChange={(event) =>
                  setProposal({
                    ...proposal,
                    systeme: {
                      ...proposal.systeme,
                      config: {
                        ...proposal.systeme.config,
                        max_tool_calls: Number(event.target.value),
                      },
                    },
                  })
                }
              />
            </label>
          </div>

          {proposal.doublons_possible.length > 0 && (
            <p className="flex items-start gap-2 text-sm text-amber-400">
              <AlertTriangle size={14} className="mt-0.5" />
              Recouvrement possible avec :{' '}
              {proposal.doublons_possible.map((item) => item.name).join(' · ')}
            </p>
          )}

          <div className="space-y-3">
            {proposal.agents.map((agent, index) => (
              <div key={`${agent.name}-${index}`} className="rounded border border-slate-700 p-3">
                <div className="flex items-center gap-2">
                  <input
                    className="w-full rounded border border-slate-600 bg-transparent p-2 text-sm font-medium"
                    value={agent.name}
                    onChange={(event) => updateAgent(index, { name: event.target.value })}
                  />
                  <span className="whitespace-nowrap rounded bg-slate-700 px-2 py-1 text-xs">
                    {agent.role}
                  </span>
                  <button
                    type="button"
                    onClick={() => removeAgent(index)}
                    className="rounded p-1 text-amber-400"
                    aria-label="Retirer cet agent"
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
                <textarea
                  className="mt-2 h-16 w-full rounded border border-slate-600 bg-transparent p-2 text-xs"
                  value={agent.description_fr}
                  onChange={(event) => updateAgent(index, { description_fr: event.target.value })}
                  placeholder="Description courte (lue par le planificateur)"
                />
                <textarea
                  className="mt-2 h-28 w-full rounded border border-slate-600 bg-transparent p-2 text-xs"
                  value={agent.spec}
                  onChange={(event) => updateAgent(index, { spec: event.target.value })}
                  placeholder="Mandat (bilingue) : périmètre, livrables, interdits"
                />
                <p className="mt-2 text-xs opacity-70">
                  Compétences : {agent.competences.length ? agent.competences.join(', ') : '—'} · Outils :{' '}
                  {agent.outils.length ? agent.outils.join(', ') : '—'}
                </p>
              </div>
            ))}
          </div>

          <button
            type="button"
            onClick={addAgent}
            className="inline-flex items-center gap-2 rounded border border-slate-600 px-3 py-2 text-sm"
          >
            <Plus size={14} /> Ajouter un agent
          </button>

          {proposal.lacunes.length > 0 && (
            <div className="rounded border border-amber-700 p-3 text-sm text-amber-300">
              <p className="mb-1 font-medium">À compléter dans les catalogues</p>
              <ul className="list-disc space-y-1 pl-5 text-xs">
                {proposal.lacunes.map((item, index) => (
                  <li key={index}>{item}</li>
                ))}
              </ul>
            </div>
          )}

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              onClick={create}
              disabled={busy}
              className="inline-flex items-center gap-2 rounded bg-emerald-600 px-3 py-2 text-sm font-medium text-[var(--foreground)] disabled:opacity-40"
            >
              {busy ? <Loader2 size={14} className="animate-spin" /> : <CheckCircle2 size={14} />}
              Créer ce système
            </button>
            <span className="text-xs opacity-70">
              Crée le système, ses agents, leurs attributions, et dépose la spécification et le soul.
            </span>
          </div>
        </section>
      )}
    </div>
  );
}
