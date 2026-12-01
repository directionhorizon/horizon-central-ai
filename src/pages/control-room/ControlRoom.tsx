import { useCallback, useEffect, useMemo, useState } from 'react';
import { Boxes, Factory, GitBranch, Radio } from 'lucide-react';
import { agentsApi } from '../../api/agents';
import { missionsApi } from '../../api/missions';
import { modelsApi } from '../../api/models';
import { orchestratorsApi } from '../../api/orchestrators';
import { systemApi, coreApi } from '../../api/system';
import { syncApi } from '../../api/sync';
import { describeApiError } from '../../api/errors';
import type {
  Agent,
  Mission,
  Orchestrator,
  SystemStatus,
  SyncStatus,
} from '../../api/entities';
import { CoreHub, type CoreTelemetry } from '../../components/CoreHub';
import { ConveyorMap } from '../../components/ConveyorMap';

const RUNNING = new Set([
  'running',
  'queued',
  'started',
  'dispatching',
  'waiting_for_approval',
  'stopping',
]);

/**
 * Salle de contrôle — vue d'usine de HORIZON CENTRAL AI.
 *
 * Le haut de page est le **poste de pilotage central** (HORIZON CORE) ; dessous,
 * les **chaînes de circulation** montrent les lignes de production agentiques.
 * Toutes les valeurs proviennent d'états mesurés : aucun indicateur décoratif.
 */
export function ControlRoom() {
  const [orchestrators, setOrchestrators] = useState<Orchestrator[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [missions, setMissions] = useState<Mission[]>([]);
  const [providers, setProviders] = useState(0);
  const [available, setAvailable] = useState(0);
  const [system, setSystem] = useState<SystemStatus | null>(null);
  const [sync, setSync] = useState<SyncStatus | null>(null);
  const [core, setCore] = useState<{ status?: string; orchestrator?: { name?: string } } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [systems, agentList, missionList, models, status, syncStatus, routed] = await Promise.all([
        orchestratorsApi.list(),
        agentsApi.list(),
        missionsApi.list(),
        modelsApi.list(),
        systemApi.status(),
        syncApi.status(),
        coreApi.route().catch(() => null),
      ]);
      setOrchestrators(systems.items);
      setAgents(agentList.items);
      setMissions(missionList.items);
      setProviders(models.items.length);
      setAvailable(models.items.filter((item) => item.status === 'available').length);
      setSystem(status);
      setSync(syncStatus);
      setCore(routed as { status?: string; orchestrator?: { name?: string } } | null);
      setError(null);
    } catch (caught) {
      setError(describeApiError(caught));
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 30_000);
    return () => window.clearInterval(timer);
  }, [load]);

  const running = useMemo(() => missions.filter((m) => RUNNING.has(m.status)).length, [missions]);
  const failed = useMemo(() => missions.filter((m) => m.status === 'failed').length, [missions]);
  const conflicts = sync?.queue?.conflicts ?? 0;
  const activeSystems = orchestrators.filter((item) => item.status === 'active').length;

  const telemetry: CoreTelemetry[] = [
    {
      label: 'Fournisseur IA',
      value: providers === 0 ? 'AUCUN' : `${available}/${providers} vérifiés`,
      state: available > 0 ? 'ok' : providers > 0 ? 'warn' : 'err',
    },
    {
      label: 'Lignes de production',
      value: `${activeSystems}/${orchestrators.length} actives`,
      state: activeSystems > 0 ? 'ok' : 'idle',
    },
    {
      label: 'Produits en circulation',
      value: String(running),
      state: running > 0 ? 'core' : 'idle',
    },
    {
      label: 'Interventions requises',
      value: String(failed + conflicts),
      state: failed + conflicts > 0 ? 'warn' : 'ok',
    },
  ];

  return (
    <div className="hz-enter space-y-5">
      <header className="space-y-1">
        <p className="hz-eyebrow">Poste de pilotage central</p>
        <h1 className="hz-title" style={{ fontSize: 26, margin: 0 }}>
          Salle de contrôle
        </h1>
        <p className="hz-subtitle" style={{ margin: 0 }}>
          HORIZON CORE pilote les lignes de production agentiques. Chaque indicateur reflète un
          état mesuré — routeur : {core?.orchestrator?.name ?? 'sélection en cours'}.
        </p>
      </header>

      {error && (
        <p className="hz-alert hz-alert--danger">
          <span className="hz-alert__text">{error}</span>
        </p>
      )}

      <CoreHub telemetry={telemetry} busy={running > 0} />

      <section className="space-y-3">
        <div className="hz-headrail">
          <Factory size={15} aria-hidden />
          <h2 className="hz-title" style={{ margin: 0, fontSize: 18 }}>
            Chaînes de circulation
          </h2>
          <span className="hz-headrail__slot" aria-hidden />
          <span className="hz-led-label"><Boxes size={12} /> {agents.length} postes</span>
          <span className="hz-led-label"><GitBranch size={12} /> {missions.length} produits</span>
          <span className="hz-led-label"><Radio size={12} /> {system?.llm?.status ?? 'inconnu'}</span>
        </div>
        <ConveyorMap systems={orchestrators} agents={agents} missions={missions} />
      </section>
    </div>
  );
}
