import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { GitBranch, Loader2, Plus, Search, Sparkles, Tag, X } from 'lucide-react';
import { skillsApi, type CreateSkillInput } from '../../api/skills';
import { orchestratorsApi } from '../../api/orchestrators';
import { agentsApi } from '../../api/agents';
import { describeApiError } from '../../api/errors';
import type { Agent, Orchestrator, Skill } from '../../api/entities';

/**
 * Bibliothèque de compétences (skills).
 *
 * Catalogue central côté serveur, visible et recherchable : on pioche ici
 * quand on crée un agent, un système d'orchestration, ou pour améliorer
 * l'existant. Aucune compétence n'est imposée.
 */

const LEVEL_LABEL: Record<string, string> = {
  standard: 'Standard',
  avance: 'Avancé',
};

const LEVEL_STYLE: Record<string, string> = {
  standard: 'bg-cyan-400/10 text-cyan-200 border-cyan-400/25',
  avance: 'bg-violet-400/10 text-violet-200 border-violet-400/25',
};

const ORIGIN_LABEL: Record<string, string> = {
  github: 'GitHub',
  gist: 'GitHub Gist',
  gitlab: 'GitLab',
  bitbucket: 'Bitbucket',
  huggingface: 'Hugging Face',
  openai: 'OpenAI',
  anthropic: 'Anthropic',
  npm: 'npm',
  pypi: 'PyPI',
  external: 'Externe',
  integrated: 'Catalogue',
  manual: 'Ajoutée',
};

const ALL = 'All';

export const SkillsLibrary = () => {
  const [skills, setSkills] = useState<Skill[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState(ALL);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [name, setName] = useState('');
  const [newCategory, setNewCategory] = useState('');
  const [description, setDescription] = useState('');
  const [level, setLevel] = useState('standard');
  const [tags, setTags] = useState('');
  const [importUrl, setImportUrl] = useState('');
  const [importSource, setImportSource] = useState<'url' | 'npm' | 'pypi'>('url');
  const [importPackage, setImportPackage] = useState('');
  const [importing, setImporting] = useState(false);
  const [selected, setSelected] = useState<Skill | null>(null);
  const [showAdd, setShowAdd] = useState(false);
  const [showImport, setShowImport] = useState(false);
  const [orchestrators, setOrchestrators] = useState<Orchestrator[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [assignFor, setAssignFor] = useState<Skill | null>(null);
  const [assignTarget, setAssignTarget] = useState('');
  const [assignBusy, setAssignBusy] = useState(false);
  const [targetsLoaded, setTargetsLoaded] = useState(false);

  const refresh = useCallback(async (search: string, cat: string) => {
    setError(null);
    try {
      const params: { q?: string; category?: string } = {};
      if (search.trim()) params.q = search.trim();
      if (cat !== ALL) params.category = cat;
      const [list, cats] = await Promise.all([skillsApi.list(params), skillsApi.categories()]);
      setSkills(list.items);
      setCategories(cats.items);
    } catch (caught) {
      setError(describeApiError(caught));
    } finally {
      setLoading(false);
    }
  }, []);

  // Recherche et filtre pilotés par le serveur (léger anti-rebond).
  useEffect(() => {
    const id = window.setTimeout(() => void refresh(query, category), 250);
    return () => window.clearTimeout(id);
  }, [query, category, refresh]);

  const handleCreate = async (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const input: CreateSkillInput = {
        name: name.trim(),
        category: newCategory.trim() || 'Général',
        description: description.trim(),
        level,
        tags: tags.trim(),
      };
      const created = await skillsApi.create(input);
      setNotice(`Compétence ajoutée : ${created.name}`);
      setName('');
      setNewCategory('');
      setDescription('');
      setTags('');
      setLevel('standard');
      await refresh(query, category);
    } catch (caught) {
      setError(describeApiError(caught));
    } finally {
      setBusy(false);
    }
  };

  const handleImport = async () => {
    const isPackage = importSource === 'npm' || importSource === 'pypi';
    if (isPackage && !importPackage.trim()) return;
    if (!isPackage && !importUrl.trim()) return;
    setImporting(true);
    setError(null);
    setNotice(null);
    try {
      const payload = isPackage
        ? { source: importSource, package: importPackage.trim() }
        : { url: importUrl.trim(), origin: 'github' };
      const result = await skillsApi.import(payload);
      setNotice(`Import terminé : ${result.created} ajoutée(s), ${result.skipped} déjà présente(s).`);
      setImportUrl('');
      setImportPackage('');
      await refresh(query, category);
    } catch (caught) {
      setError(describeApiError(caught));
    } finally {
      setImporting(false);
    }
  };

  const openAssign = async (skill: Skill) => {
    setAssignFor(skill);
    setAssignTarget('');
    setError(null);
    setNotice(null);
    if (targetsLoaded) return;
    try {
      const [orchestratorList, agentList] = await Promise.all([
        orchestratorsApi.list(),
        agentsApi.list({ status: 'active' }),
      ]);
      setOrchestrators(orchestratorList.items ?? []);
      setAgents(agentList.items ?? []);
      setTargetsLoaded(true);
    } catch (caught) {
      setError(describeApiError(caught));
    }
  };

  const handleAssign = async () => {
    if (!assignFor || !assignTarget) return;
    setAssignBusy(true);
    setError(null);
    setNotice(null);
    try {
      const separator = assignTarget.indexOf(':');
      const kind = assignTarget.slice(0, separator);
      const id = assignTarget.slice(separator + 1);
      if (kind === 'orch') {
        await orchestratorsApi.attachSkill(id, assignFor.id);
      } else {
        await agentsApi.attachSkill(id, assignFor.id);
      }
      setNotice(`Compétence « ${assignFor.name} » affectée.`);
      setAssignFor(null);
      setAssignTarget('');
    } catch (caught) {
      setError(describeApiError(caught));
    } finally {
      setAssignBusy(false);
    }
  };

  return (
    <div className="mx-auto max-w-6xl p-6">
      <header className="mb-6 flex flex-wrap items-center gap-3">
        <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-violet-400/10 text-violet-200">
          <Sparkles size={18} />
        </span>
        <div className="flex-1">
          <h1 className="text-lg font-semibold text-[var(--foreground)]">Compétences</h1>
          <p className="text-xs text-[var(--muted-foreground)]">
            Catalogue central : filtre, puis clique sur « + » pour affecter une compétence à un système ou à un agent.
          </p>
        </div>
        <div className="flex gap-2">
          <button
            type="button"
            onClick={() => setShowImport(true)}
            className="flex items-center gap-2 rounded-lg border border-cyan-400/25 bg-cyan-400/10 px-3 py-2 text-xs font-medium text-cyan-100 hover:bg-cyan-400/20"
          >
            <GitBranch size={14} /> Importer
          </button>
          <button
            type="button"
            onClick={() => setShowAdd(true)}
            className="flex items-center gap-2 rounded-lg border border-violet-400/25 bg-violet-400/15 px-3 py-2 text-xs font-medium text-violet-100 hover:bg-violet-400/25"
          >
            <Plus size={14} /> Ajouter
          </button>
        </div>
      </header>

      {(error || notice) && (
        <p
          className={`mb-4 rounded-lg border px-3 py-2 text-xs ${
            error
              ? 'border-rose-400/25 bg-rose-400/5 text-rose-200'
              : 'border-emerald-400/25 bg-emerald-400/5 text-emerald-200'
          }`}
        >
          {error ?? notice}
        </p>
      )}

      <section className="mb-5 rounded-xl border border-[var(--border)] bg-[var(--surface)] p-4">
        <div className="relative">
          <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--muted-foreground)]" />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Rechercher une compétence (nom, description, mot-clé)…"
            className="h-10 w-full rounded-lg border border-[var(--border)] bg-[var(--hover)] pl-9 pr-3 text-sm text-[var(--foreground)] outline-none placeholder:text-[var(--muted-foreground)] focus:border-violet-400/50"
          />
        </div>
        <div className="mt-3 flex flex-wrap gap-2">
          {[ALL, ...categories].map((item) => (
            <button
              key={item}
              type="button"
              onClick={() => setCategory(item)}
              className={`rounded-full border px-3 py-1 text-[11px] transition ${
                category === item
                  ? 'border-violet-400/40 bg-violet-400/15 text-violet-100'
                  : 'border-[var(--border)] text-[var(--muted-foreground)] hover:bg-[var(--hover)]'
              }`}
            >
              {item === ALL ? 'Toutes' : item}
            </button>
          ))}
        </div>
      </section>
      <section className="mb-6">
        {loading ? (
          <p className="flex items-center justify-center gap-2 rounded-xl border border-[var(--border)] bg-[var(--surface)] p-10 text-xs text-[var(--muted-foreground)]">
            <Loader2 size={14} className="animate-spin" /> Chargement des compétences…
          </p>
        ) : skills.length === 0 ? (
          <p className="rounded-xl border border-[var(--border)] bg-[var(--surface)] p-10 text-center text-xs text-[var(--muted-foreground)]">
            Aucune compétence ne correspond à cette recherche.
          </p>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {skills.map((skill) => (
              <article
                key={skill.id}
                onClick={() => setSelected(skill)}
                className="flex cursor-pointer flex-col rounded-xl border border-[var(--border)] bg-[var(--surface)] p-4 transition hover:border-violet-400/30"
              >
                <div className="mb-2 flex items-start justify-between gap-2">
                  <h3 className="text-sm font-semibold text-[var(--foreground)]">{skill.name}</h3>
                  <div className="flex shrink-0 items-center gap-1.5">
                    <span
                      className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${
                        LEVEL_STYLE[skill.level] ?? 'border-[var(--border)] text-[var(--foreground)]'
                      }`}
                    >
                      {LEVEL_LABEL[skill.level] ?? skill.level}
                    </span>
                    <button
                      type="button"
                      onClick={(event) => {
                        event.stopPropagation();
                        void openAssign(skill);
                      }}
                      title="Affecter cette compétence à un système ou à un agent"
                      aria-label="Affecter cette compétence"
                      className="rounded-lg border border-violet-400/30 bg-violet-400/10 p-1 text-violet-200 hover:bg-violet-400/20"
                    >
                      <Plus size={14} />
                    </button>
                  </div>
                </div>
                <div className="mb-2 flex flex-wrap items-center gap-1.5">
                  <span className="inline-flex w-fit items-center gap-1 rounded-full bg-[var(--hover)] px-2 py-0.5 text-[10px] text-[var(--muted-foreground)]">
                    <Tag size={10} /> {skill.category}
                  </span>
                  <span
                    className="inline-flex w-fit items-center gap-1 rounded-full border border-[var(--border)] px-2 py-0.5 text-[10px] text-[var(--muted-foreground)]"
                    title={skill.source_url || skill.author || skill.origin}
                  >
                    <GitBranch size={10} /> {ORIGIN_LABEL[skill.origin] ?? skill.origin}
                  </span>
                </div>
                {skill.subcategory && (
                  <p className="mb-1.5 text-[10px] uppercase tracking-wide text-violet-300/70">
                    {skill.subcategory}
                  </p>
                )}
                <p className="flex-1 text-xs leading-relaxed text-[var(--muted-foreground)]">{skill.description || '—'}</p>
                {skill.tags && (
                  <p className="mt-3 flex flex-wrap gap-1">
                    {skill.tags
                      .split(',')
                      .map((tag) => tag.trim())
                      .filter(Boolean)
                      .map((tag) => (
                        <span key={tag} className="rounded bg-[var(--hover)] px-1.5 py-0.5 text-[10px] text-[var(--muted-foreground)]">
                          {tag}
                        </span>
                      ))}
                  </p>
                )}
              </article>
            ))}
          </div>
        )}
      </section>

      {showAdd && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" onClick={() => setShowAdd(false)}>
          <div className="w-full max-w-2xl rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-5" onClick={(event) => event.stopPropagation()}>
            <div className="mb-4 flex items-center justify-between">
              <h2 className="flex items-center gap-2 text-base font-semibold text-[var(--foreground)]">
                <Plus size={16} className="text-violet-300" /> Ajouter une compétence
              </h2>
              <button type="button" onClick={() => setShowAdd(false)} className="rounded-lg p-1 text-[var(--muted-foreground)] hover:bg-[var(--hover)] hover:text-[var(--foreground)]" aria-label="Fermer">
                <X size={18} />
              </button>
            </div>
        <form onSubmit={handleCreate} className="grid gap-3 md:grid-cols-2">
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="Nom (obligatoire)"
            className="h-9 rounded-lg border border-[var(--border)] bg-[var(--hover)] px-3 text-xs text-[var(--foreground)] outline-none focus:border-violet-400/50"
          />
          <input
            value={newCategory}
            onChange={(event) => setNewCategory(event.target.value)}
            placeholder="Catégorie (ex. Recherche)"
            className="h-9 rounded-lg border border-[var(--border)] bg-[var(--hover)] px-3 text-xs text-[var(--foreground)] outline-none focus:border-violet-400/50"
          />
          <input
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            placeholder="Description (ce que la compétence permet de faire)"
            className="h-9 rounded-lg border border-[var(--border)] bg-[var(--hover)] px-3 text-xs text-[var(--foreground)] outline-none focus:border-violet-400/50 md:col-span-2"
          />
          <input
            value={tags}
            onChange={(event) => setTags(event.target.value)}
            placeholder="Mots-clés séparés par des virgules"
            className="h-9 rounded-lg border border-[var(--border)] bg-[var(--hover)] px-3 text-xs text-[var(--foreground)] outline-none focus:border-violet-400/50"
          />
          <select
            value={level}
            onChange={(event) => setLevel(event.target.value)}
            className="h-9 rounded-lg border border-[var(--border)] bg-[var(--hover)] px-3 text-xs text-[var(--foreground)] outline-none focus:border-violet-400/50"
          >
            <option value="standard">Standard</option>
            <option value="avance">Avancé</option>
          </select>
          <button
            type="submit"
            disabled={busy || !name.trim()}
            className="flex h-9 items-center justify-center gap-2 rounded-lg bg-violet-400/15 text-xs font-medium text-violet-200 hover:bg-violet-400/25 disabled:opacity-40 md:col-span-2"
          >
            {busy ? <Loader2 size={14} className="animate-spin" /> : <Plus size={14} />}
            Ajouter à la bibliothèque
          </button>
        </form>
          </div>
        </div>
      )}

      {showImport && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" onClick={() => setShowImport(false)}>
          <div className="w-full max-w-2xl rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-5" onClick={(event) => event.stopPropagation()}>
            <div className="mb-2 flex items-center justify-between">
              <h2 className="flex items-center gap-2 text-base font-semibold text-[var(--foreground)]">
                <GitBranch size={16} className="text-cyan-300" /> Importer depuis une source externe
              </h2>
              <button type="button" onClick={() => setShowImport(false)} className="rounded-lg p-1 text-[var(--muted-foreground)] hover:bg-[var(--hover)] hover:text-[var(--foreground)]" aria-label="Fermer">
                <X size={18} />
              </button>
            </div>
        <p className="mb-3 text-xs leading-5 text-[var(--muted-foreground)]">
          URL d'un fichier JSON (GitHub, GitLab, Bitbucket, Hugging Face, OpenAI, Anthropic…) ou paquet npm / PyPI.
          Seules les métadonnées sont importées — aucun code n'est exécuté, rien n'est écrasé.
        </p>
        <div className="mb-2 flex flex-wrap gap-2">
          {(['url', 'npm', 'pypi'] as const).map((item) => (
            <button
              key={item}
              type="button"
              onClick={() => setImportSource(item)}
              className={`rounded-full border px-3 py-1 text-[11px] transition ${
                importSource === item
                  ? 'border-cyan-400/40 bg-cyan-400/15 text-cyan-100'
                  : 'border-[var(--border)] text-[var(--muted-foreground)] hover:bg-[var(--hover)]'
              }`}
            >
              {item === 'url' ? 'URL (GitHub, GitLab, Bitbucket, Hugging Face)' : item === 'npm' ? 'Paquet npm' : 'Paquet PyPI'}
            </button>
          ))}
        </div>
        <div className="flex flex-col gap-2 sm:flex-row">
          {importSource === 'url' ? (
            <input
              value={importUrl}
              onChange={(event) => setImportUrl(event.target.value)}
              placeholder="https://raw.githubusercontent.com/… ou huggingface.co/… ou platform.openai.com/…"
              className="h-9 flex-1 rounded-lg border border-[var(--border)] bg-[var(--hover)] px-3 text-xs text-[var(--foreground)] outline-none focus:border-cyan-400/50"
            />
          ) : (
            <input
              value={importPackage}
              onChange={(event) => setImportPackage(event.target.value)}
              placeholder={importSource === 'npm' ? 'nom du paquet npm (ex. react)' : 'nom du paquet PyPI (ex. httpx)'}
              className="h-9 flex-1 rounded-lg border border-[var(--border)] bg-[var(--hover)] px-3 text-xs text-[var(--foreground)] outline-none focus:border-cyan-400/50"
            />
          )}
          <button
            type="button"
            onClick={() => void handleImport()}
            disabled={importing || (importSource === 'url' ? !importUrl.trim() : !importPackage.trim())}
            className="flex h-9 items-center justify-center gap-2 rounded-lg bg-cyan-400/15 px-4 text-xs font-medium text-cyan-200 hover:bg-cyan-400/25 disabled:opacity-40"
          >
            {importing ? <Loader2 size={14} className="animate-spin" /> : <GitBranch size={14} />}
            Importer
          </button>
        </div>
          </div>
        </div>
      )}

      {selected && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
          onClick={() => setSelected(null)}
        >
          <div
            className="max-h-[85vh] w-full max-w-2xl overflow-auto rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-6"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="mb-4 flex items-start justify-between gap-3">
              <div>
                <h2 className="text-lg font-semibold text-[var(--foreground)]">{selected.name}</h2>
                <p className="text-xs text-[var(--muted-foreground)]">
                  {selected.category} · {selected.subcategory}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setSelected(null)}
                className="rounded-lg p-1 text-[var(--muted-foreground)] hover:bg-[var(--hover)] hover:text-[var(--foreground)]"
                aria-label="Fermer"
              >
                <X size={18} />
              </button>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="rounded-xl border border-[var(--border)] bg-[var(--hover)] p-3">
                <p className="text-[10px] font-bold uppercase tracking-wider text-[var(--muted-foreground)]">Description</p>
                <p className="mt-1 text-xs leading-relaxed text-[var(--foreground)]">{selected.description || '—'}</p>
              </div>
              <div className="rounded-xl border border-[var(--border)] bg-[var(--hover)] p-3">
                <p className="text-[10px] font-bold uppercase tracking-wider text-[var(--muted-foreground)]">Quand l'utiliser</p>
                <p className="mt-1 text-xs leading-relaxed text-[var(--foreground)]">{selected.usage || '—'}</p>
              </div>
              <div className="rounded-xl border border-[var(--border)] bg-[var(--hover)] p-3">
                <p className="text-[10px] font-bold uppercase tracking-wider text-[var(--muted-foreground)]">Livrable attendu</p>
                <p className="mt-1 text-xs leading-relaxed text-[var(--foreground)]">{selected.outputs || '—'}</p>
              </div>
              <div className="rounded-xl border border-[var(--border)] bg-[var(--hover)] p-3">
                <p className="text-[10px] font-bold uppercase tracking-wider text-[var(--muted-foreground)]">Exemple</p>
                <p className="mt-1 text-xs leading-relaxed text-[var(--foreground)]">{selected.example || '—'}</p>
              </div>
              <div className="rounded-xl border border-[var(--border)] bg-[var(--hover)] p-3">
                <p className="text-[10px] font-bold uppercase tracking-wider text-[var(--muted-foreground)]">Niveau</p>
                <p className="mt-1 text-xs text-[var(--foreground)]">{LEVEL_LABEL[selected.level] ?? selected.level}</p>
              </div>
              <div className="rounded-xl border border-[var(--border)] bg-[var(--hover)] p-3">
                <p className="text-[10px] font-bold uppercase tracking-wider text-[var(--muted-foreground)]">Provenance</p>
                <p className="mt-1 text-xs text-[var(--foreground)]">
                  {ORIGIN_LABEL[selected.origin] ?? selected.origin}
                  {selected.author ? ` · ${selected.author}` : ''}
                </p>
                {selected.source_url && (
                  <a
                    href={selected.source_url}
                    target="_blank"
                    rel="noreferrer"
                    className="mt-1 block break-all text-[11px] text-cyan-300 hover:underline"
                  >
                    {selected.source_url}
                  </a>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
      {assignFor && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
          onClick={() => setAssignFor(null)}
        >
          <div
            className="w-full max-w-lg rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-5"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="mb-3 flex items-start justify-between gap-3">
              <div>
                <h2 className="text-base font-semibold text-[var(--foreground)]">Affecter « {assignFor.name} »</h2>
                <p className="mt-1 text-xs text-[var(--muted-foreground)]">
                  Choisis le système d'orchestration ou l'agent auquel ajouter cette compétence.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setAssignFor(null)}
                className="rounded-lg p-1 text-[var(--muted-foreground)] hover:bg-[var(--hover)] hover:text-[var(--foreground)]"
                aria-label="Fermer"
              >
                <X size={18} />
              </button>
            </div>
            <select
              value={assignTarget}
              onChange={(event) => setAssignTarget(event.target.value)}
              className="h-10 w-full rounded-lg border border-[var(--border)] bg-[var(--hover)] px-3 text-xs text-[var(--foreground)] outline-none focus:border-violet-400/50"
            >
              <option value="">Sélectionner une cible…</option>
              <optgroup label="Systèmes d'orchestration">
                {orchestrators.map((item) => (
                  <option key={item.id} value={`orch:${item.id}`}>
                    {item.name}
                  </option>
                ))}
              </optgroup>
              <optgroup label="Agents">
                {agents.map((item) => (
                  <option key={item.id} value={`agent:${item.id}`}>
                    {item.name} — {item.orchestrator_id}
                  </option>
                ))}
              </optgroup>
            </select>
            <button
              type="button"
              disabled={assignBusy || !assignTarget}
              onClick={() => void handleAssign()}
              className="mt-3 flex h-9 w-full items-center justify-center gap-2 rounded-lg bg-violet-400/15 text-xs font-medium text-violet-200 hover:bg-violet-400/25 disabled:opacity-40"
            >
              {assignBusy ? <Loader2 size={14} className="animate-spin" /> : <Plus size={14} />}
              Affecter la compétence
            </button>
          </div>
        </div>
      )}
    </div>
  );
};

export default SkillsLibrary;
