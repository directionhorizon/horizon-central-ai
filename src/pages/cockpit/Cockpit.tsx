import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Activity, AlertTriangle, ArrowUpRight, Boxes, Cpu, Gauge, RefreshCw,
  Settings2, ShieldCheck, Wifi, WifiOff, X,
} from 'lucide-react';
import { projectsApi } from '../../api/projects';
import { missionsApi } from '../../api/missions';
import { orchestratorsApi } from '../../api/orchestrators';
import { modelsApi } from '../../api/models';
import { systemApi } from '../../api/system';
import { syncApi } from '../../api/sync';
import { describeApiError } from '../../api/errors';
import { apiConfig } from '../../config/env';
import type { Mission, Orchestrator, ProjectSummary, SyncStatus, SystemStatus } from '../../api/entities';
import { CoreHub, type CoreTelemetry } from '../../components/CoreHub';
import { ThemeControls } from '../../theme/ThemeControls';
import { useTheme } from '../../theme/ThemeProvider';

/**
 * COCKPIT — supervision.
 *
 * Ce poste ne détient aucune donnée : il mesure l'état réel du système et
 * renvoie vers l'espace titulaire de chaque domaine. Aucune liste d'entités
 * n'est dupliquée ici, et **le dialogue ne s'y tient pas** : il vit à un seul
 * endroit, le poste de travail.
 */
type DrawerId = 'security' | 'settings';

const panel = 'hz-panel';
const chip = 'hz-btn hz-btn--ghost';
const chipOn = 'hz-btn hz-btn--primary';

const DRAWERS: ReadonlyArray<{ id: DrawerId; label: string; icon: typeof Cpu }> = [
  { id: 'security', label: 'Sécurité & permissions', icon: ShieldCheck },
  { id: 'settings', label: 'Préférences', icon: Settings2 },
];

const MISSION_BADGE: Record<string, string> = {
  running: 'hz-badge hz-badge--accent',
  completed: 'hz-badge hz-badge--ok',
  paused: 'hz-badge hz-badge--warn',
  failed: 'hz-badge hz-badge--danger',
};

export function Cockpit() {
  const navigate = useNavigate();
  const { resolved } = useTheme();

  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectId, setProjectId] = useState<string | null>(null);
  const [missions, setMissions] = useState<Mission[]>([]);
  const [orchestrators, setOrchestrators] = useState<Orchestrator[]>([]);
  const [providerCount, setProviderCount] = useState(0);
  const [availableModels, setAvailableModels] = useState(0);
  const [systemStatus, setSystemStatus] = useState<SystemStatus | null>(null);
  const [syncStatus, setSyncStatus] = useState<SyncStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [drawer, setDrawer] = useState<DrawerId | null>(null);

  const refreshContext = useCallback(async () => {
    try {
      const [projectList, orchestratorList, modelList, system, sync] = await Promise.all([
        projectsApi.list(),
        orchestratorsApi.list(),
        modelsApi.list(),
        systemApi.status(),
        syncApi.status(),
      ]);
      setProjects(projectList.items);
      setProjectId((current) => current ?? projectList.default_project_id ?? projectList.items[0]?.id ?? null);
      setOrchestrators(orchestratorList.items);
      setProviderCount(modelList.items.length);
      setAvailableModels(modelList.items.filter((item) => item.status === 'available').length);
      setSystemStatus(system);
      setSyncStatus(sync);
      setError(null);
    } catch (caught) {
      setError(describeApiError(caught));
    }
  }, []);

  useEffect(() => {
    void refreshContext();
    const timer = window.setInterval(() => void refreshContext(), 30_000);
    return () => window.clearInterval(timer);
  }, [refreshContext]);

  useEffect(() => {
    if (!projectId) return;
    void (async () => {
      try {
        const list = await missionsApi.list({ projectId });
        setMissions(list.items);
      } catch {
        setMissions([]);
      }
    })();
  }, [projectId]);

  const activeOrchestrators = useMemo(
    () => orchestrators.filter((item) => item.status === 'active'),
    [orchestrators],
  );
  const online = syncStatus?.online ?? false;
  const providerConfigured = syncStatus?.provider_configured ?? false;
  const activeProject = useMemo(
    () => projects.find((item) => item.id === projectId) ?? null,
    [projects, projectId],
  );
  const running = useMemo(() => missions.filter((item) => item.status === 'running').length, [missions]);
  const failedMissions = useMemo(() => missions.filter((item) => item.status === 'failed').length, [missions]);

  /**
   * Ce qui nécessite réellement une intervention, déduit uniquement d'états
   * mesurés (sondes, registre, file locale). Aucun élément inventé.
   */
  const interventions = useMemo(() => {
    const items: Array<{ id: string; label: string; to: string | null }> = [];
    if (error) {
      items.push({ id: 'backend', label: 'Service local injoignable : vérifier que le moteur HORIZON est démarré.', to: null });
    }
    if (syncStatus && !syncStatus.provider_configured) {
      items.push({
        id: 'sync-provider',
        label: 'Synchronisation distante non configurée : les données restent locales et rien n’est perdu.',
        to: '/sync',
      });
    }
    if (syncStatus && syncStatus.queue.conflicts > 0) {
      items.push({
        id: 'conflicts',
        label: `${syncStatus.queue.conflicts} conflit(s) de synchronisation à arbitrer — aucune donnée n'est écrasée automatiquement.`,
        to: '/sync',
      });
    }
    if (syncStatus && syncStatus.queue.failed > 0) {
      items.push({ id: 'failed', label: `${syncStatus.queue.failed} écriture(s) locale(s) en échec à relancer.`, to: '/sync' });
    }
    if (providerCount === 0) {
      items.push({ id: 'llm', label: 'Aucun fournisseur IA enregistré : HORIZON CORE répond « no_model ».', to: '/models' });
    } else if (availableModels === 0) {
      items.push({ id: 'llm-unverified', label: 'Fournisseur(s) enregistré(s) mais aucun modèle vérifié : lancer un test depuis l’espace Modèles.', to: '/models' });
    }
    if (failedMissions > 0) {
      items.push({ id: 'mission-failed', label: `${failedMissions} mission(s) en échec à reprendre.`, to: '/projects' });
    }
    if (systemStatus?.auth.auth_enabled) {
      items.push({ id: 'auth', label: 'Jeton administrateur actif : les écritures exigent un en-tête Authorization.', to: null });
    }
    return items;
  }, [error, syncStatus, providerCount, availableModels, failedMissions, systemStatus]);

  /** Télémétrie du hub : uniquement des états lus, jamais des estimations. */
  const telemetry = useMemo<CoreTelemetry[]>(() => [
    {
      label: 'SYSTÈMES',
      value: `${activeOrchestrators.length}/${orchestrators.length} actif(s)`,
      state: activeOrchestrators.length > 0 ? 'ok' : 'warn',
    },
    {
      label: 'MODÈLES',
      value: availableModels > 0 ? `${availableModels} vérifié(s)` : `${providerCount} fournisseur(s), aucun vérifié`,
      state: availableModels > 0 ? 'ok' : 'warn',
    },
    {
      label: 'CONFLITS',
      value: `${syncStatus?.queue.conflicts ?? 0} à arbitrer`,
      state: (syncStatus?.queue.conflicts ?? 0) > 0 ? 'err' : 'ok',
    },
    {
      label: 'ÉCHECS',
      value: `${syncStatus?.queue.failed ?? 0} écriture(s) en échec`,
      state: (syncStatus?.queue.failed ?? 0) > 0 ? 'err' : 'ok',
    },
    {
      label: 'STOCKAGE',
      value: syncStatus?.primary_store === 'supabase' ? 'Distant + copie locale' : 'SQLite local',
      state: 'core',
    },
    {
      label: 'RÉSEAU',
      value: online ? 'Internet détecté' : 'Hors ligne — autonome',
      state: online ? 'ok' : 'idle',
    },
  ], [activeOrchestrators.length, orchestrators.length, availableModels, providerCount, syncStatus, online]);

  return (
    <div className="min-h-screen text-[var(--foreground)]">
      <header className="hz-headrail flex flex-wrap items-center justify-between gap-3 px-5 py-3">
        <div>
          <p className="hz-eyebrow">HORIZON CENTRAL AI · SUPERVISION</p>
          <h1 className="hz-title">Cockpit</h1>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className={chip}>
            {online ? <Wifi size={11} className="mr-1 inline" /> : <WifiOff size={11} className="mr-1 inline" />}
            {online ? 'Internet détecté' : 'Hors ligne'}
          </span>
          <span className={chip}>Thème : {resolved}</span>
          <button type="button" className={chip} onClick={() => void refreshContext()} title="Actualiser l’état">
            <RefreshCw size={11} className="mr-1 inline" />Actualiser
          </button>
          <button
            type="button"
            className={chipOn}
            onClick={() => navigate('/workbench')}
            title="Le dialogue avec HORIZON CORE se tient au poste de travail"
          >
            <ArrowUpRight size={12} className="mr-1 inline" />Ouvrir le poste de travail
          </button>
        </div>
      </header>

      <p className="hz-hint px-5 py-2">
        Le Cockpit mesure et oriente. Chaque donnée reste dans son espace titulaire, et le dialogue se
        tient à un seul endroit : le poste de travail.
      </p>

      <div className="flex flex-wrap items-center gap-1.5 border-y border-[var(--border)] px-5 py-2">
        {DRAWERS.map((item) => {
          const Icon = item.icon;
          return (
            <button key={item.id} type="button" className={drawer === item.id ? chipOn : chip} onClick={() => setDrawer(item.id)}>
              <Icon size={11} className="mr-1 inline" />{item.label}
            </button>
          );
        })}
      </div>

      {error && (
        <div className="mx-5 mt-3 flex items-start gap-2 rounded-lg border border-rose-400/25 bg-rose-400/[0.07] p-3">
          <AlertTriangle size={15} className="mt-0.5 shrink-0 text-rose-300" />
          <p className="text-[11px] leading-5 text-rose-100">{error}</p>
          <button type="button" className="ml-auto text-rose-200" onClick={() => setError(null)}>
            <X size={13} />
          </button>
        </div>
      )}

      {/* Bandeau d'état : lecture immédiate de la situation réelle du système. */}
      <section className="hz-enter mx-5 mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <div className="hz-kpi hz-lift">
          <p className="hz-eyebrow flex items-center gap-1.5"><Boxes size={11} />Systèmes</p>
          <p className="mt-1 text-2xl font-semibold tracking-tight">
            {activeOrchestrators.length}<span className="text-sm text-[var(--muted-foreground)]">/{orchestrators.length}</span>
          </p>
          <p className="hz-telemetry">orchestrateur(s) actif(s) sur les enregistrés</p>
        </div>
        <div className="hz-kpi hz-lift">
          <p className="hz-eyebrow flex items-center gap-1.5"><Activity size={11} />Missions</p>
          <p className="mt-1 text-2xl font-semibold tracking-tight">
            {running}<span className="text-sm text-[var(--muted-foreground)]">/{missions.length}</span>
          </p>
          <p className="hz-telemetry">
            {activeProject ? activeProject.name : 'aucun projet actif'}
            {failedMissions > 0 ? ` · ${failedMissions} en échec` : ''}
          </p>
        </div>
        <div className="hz-kpi hz-lift">
          <p className="hz-eyebrow flex items-center gap-1.5"><Cpu size={11} />Fournisseurs IA</p>
          <p className="mt-1 text-2xl font-semibold tracking-tight">{providerCount}</p>
          <p className="hz-telemetry">{availableModels} modèle(s) vérifié(s)</p>
        </div>
        <div className="hz-kpi hz-lift">
          <p className="hz-eyebrow flex items-center gap-1.5"><Gauge size={11} />File locale</p>
          <p className="mt-1 text-2xl font-semibold tracking-tight">{syncStatus?.queue.conflicts ?? 0}</p>
          <p className="hz-telemetry">
            conflit(s) · {syncStatus?.queue.failed ?? 0} en échec · {providerConfigured ? 'relais configuré' : 'aucun relais'}
          </p>
        </div>
      </section>

      {/* Le hub : télémétrie du cœur, sans zone de saisie (le dialogue est ailleurs). */}
      <section className="mx-5 mt-4 grid grid-cols-1 gap-3 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <CoreHub telemetry={telemetry} composer={false} />

        <div className="space-y-3">
          <section className={panel}>
            <p className="px-3 py-2.5 text-[11px] font-semibold uppercase tracking-[.14em] text-[var(--muted-foreground)]">
              Ce qui demande une décision
            </p>
            {interventions.length === 0 ? (
              <p className="px-3 pb-3 text-[11px] text-[var(--muted-foreground)]">
                Aucune action requise : tous les états mesurés sont nominaux.
              </p>
            ) : (
              <ul className="space-y-1.5 px-3 pb-3">
                {interventions.map((item) => (
                  <li key={item.id} className="flex items-start gap-2 text-[11px] leading-5 text-[var(--foreground)]">
                    <AlertTriangle
                      size={12}
                      className={`mt-0.5 shrink-0 ${item.id === 'backend' || item.id === 'conflicts' ? 'text-rose-300' : 'text-amber-300'}`}
                    />
                    <span>{item.label}</span>
                    {item.to && (
                      <button
                        type="button"
                        className="ml-auto shrink-0 text-cyan-300 hover:text-cyan-200"
                        onClick={() => navigate(item.to as string)}
                      >
                        Ouvrir
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className={panel}>
            <div className="flex items-center justify-between px-3 py-2.5">
              <p className="text-[11px] font-semibold uppercase tracking-[.14em] text-[var(--muted-foreground)]">Activité récente</p>
              <button type="button" className={chip} onClick={() => navigate('/projects')}>Projets &amp; missions</button>
            </div>
            {missions.length === 0 ? (
              <p className="px-3 pb-3 text-[11px] text-[var(--muted-foreground)]">Aucune mission enregistrée sur le projet actif.</p>
            ) : (
              <ul className="space-y-1 px-3 pb-3">
                {missions.slice(0, 6).map((mission) => (
                  <li key={mission.id} className="flex items-center gap-2 text-[11px] text-[var(--foreground)]">
                    <span className={MISSION_BADGE[mission.status] ?? 'hz-badge'}>{mission.status}</span>
                    <span className="truncate" title={mission.title}>{mission.title}</span>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className={panel}>
            <p className="px-3 py-2.5 text-[11px] font-semibold uppercase tracking-[.14em] text-[var(--muted-foreground)]">
              Chaînes de circulation
            </p>
            <p className="px-3 pb-3 text-[11px] leading-5 text-[var(--muted-foreground)]">
              La circulation réelle des instructions entre systèmes, agents et postes se lit sur la page
              dédiée.
            </p>
            <div className="px-3 pb-3">
              <button type="button" className={chip} onClick={() => navigate('/production-lines')}>
                Ouvrir les lignes de production
              </button>
            </div>
          </section>
        </div>
      </section>

      {/* ---------------- Préférences et sécurité : rien n'est dupliqué ---------------- */}
      {drawer && (
        <div className="hz-overlay fixed inset-0 z-[1500] flex justify-end bg-black/55" role="dialog" aria-modal="true">
          <button type="button" aria-label="Fermer" className="flex-1 cursor-default" onClick={() => setDrawer(null)} />
          <div className="hz-drawer flex h-full w-full max-w-[min(1100px,92vw)] flex-col border-l border-[var(--border)] bg-[var(--background)]">
            <div className="flex items-center justify-between border-b border-[var(--border)] px-4 py-3">
              <p className="text-xs font-semibold uppercase tracking-[.16em] text-cyan-300">
                {DRAWERS.find((item) => item.id === drawer)?.label}
              </p>
              <button type="button" className={chip} onClick={() => setDrawer(null)}>
                <X size={12} className="mr-1 inline" />Fermer
              </button>
            </div>
            <div className="flex-1 overflow-y-auto">
              {drawer === 'settings' && (
                <div className="p-5">
                  <ThemeControls />
                  <div className={`${panel} mt-5 p-4`}>
                    <p className="text-[11px] font-semibold uppercase tracking-[.14em] text-[var(--muted-foreground)]">
                      Moteur et stockage
                    </p>
                    <ul className="mt-2 space-y-1 text-[11px] text-[var(--muted-foreground)]">
                      <li>
                        Moteur de commande : <span className="text-[var(--foreground)]">{apiConfig.baseUrl}</span> — il peut
                        être <strong>local</strong> (cet ordinateur) ou <strong>distant</strong> ; l’adresse est
                        définie par la variable <span className="text-[var(--foreground)]">VITE_HORIZON_API_URL</span>.
                      </li>
                      <li>
                        Stockage de référence :{' '}
                        <span className="text-[var(--foreground)]">
                          {syncStatus?.primary_store === 'supabase' ? 'Supabase (distant)' : 'SQLite (local)'}
                        </span>
                        {syncStatus?.secondary_store === 'sqlite'
                          ? ' — copie locale SQLite conservée pour le hors-ligne'
                          : ''}
                        .
                      </li>
                      <li>Les clés restent côté moteur : jamais dans l’interface.</li>
                      <li>Synchronisation distante : {providerConfigured ? 'configurée' : 'non configurée'}.</li>
                      <li>
                        Système :{' '}
                        {systemStatus
                          ? `${systemStatus.counts.projects} projet(s), ${systemStatus.counts.sessions} session(s)`
                          : '—'}
                      </li>
                    </ul>
                  </div>
                </div>
              )}
              {drawer === 'security' && (
                <div className="space-y-4 p-5">
                  <section className={panel}>
                    <p className="px-3 py-2.5 text-[11px] font-semibold uppercase tracking-[.14em] text-[var(--muted-foreground)]">
                      Authentification
                    </p>
                    <ul className="space-y-1 px-3 pb-3 text-[11px] text-[var(--muted-foreground)]">
                      <li>Mode : {systemStatus?.auth.mode ?? '—'}</li>
                      <li>Jeton administrateur : {systemStatus?.auth.auth_enabled ? 'activé' : 'non activé'}</li>
                      <li>Détails techniques : diagnostic protégé (espace Supervision).</li>
                    </ul>
                    <p className="px-3 pb-3 text-[10px] text-[var(--muted-foreground)]">
                      Aucune saisie de jeton n’est proposée ici : l’interface ne transporte jamais de secret.
                    </p>
                  </section>
                  <section className={panel}>
                    <div className="flex items-center justify-between px-3 py-2.5">
                      <p className="text-[11px] font-semibold uppercase tracking-[.14em] text-[var(--muted-foreground)]">
                        Journal des opérations
                      </p>
                      <button type="button" className={chip} onClick={() => navigate('/monitor')}>Supervision</button>
                    </div>
                    <p className="px-3 pb-3 text-[11px] text-[var(--muted-foreground)]">
                      Toutes les opérations sensibles sont journalisées localement et consultables dans l’espace
                      Supervision. Aucune donnée sensible n’y est écrite.
                    </p>
                  </section>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default Cockpit;

