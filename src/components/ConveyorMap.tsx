import { Boxes, Cog, Factory, ShieldAlert } from 'lucide-react';
import type { Agent, Mission, Orchestrator } from '../api/entities';

/**
 * Chaînes de circulation (systèmes d'orchestration).
 *
 * Chaque **système** est une ligne de production, chaque **agent** un poste, et les
 * liaisons entre postes sont des convoyeurs lumineux dont la couleur traduit l'état
 * réel : cyan = cycle en cours, émeraude = ligne opérationnelle, ambre = échec,
 * gris = poste à l'arrêt. Aucune animation n'est affichée sans activité réelle.
 */
interface Props {
  systems: Orchestrator[];
  agents: Agent[];
  missions: Mission[];
}

const RUNNING = new Set([
  'running',
  'queued',
  'started',
  'dispatching',
  'waiting_for_approval',
  'stopping',
]);

type LineState = 'core' | 'ok' | 'err' | 'idle';

const LED: Record<LineState, string> = {
  core: 'hz-led hz-led--core hz-led--live',
  ok: 'hz-led hz-led--ok',
  err: 'hz-led hz-led--err',
  idle: 'hz-led',
};

const CONVEYOR: Record<LineState, string> = {
  core: 'hz-conveyor',
  ok: 'hz-conveyor hz-conveyor--ok',
  err: 'hz-conveyor hz-conveyor--crit',
  idle: 'hz-conveyor hz-conveyor--idle',
};

function Post({ agent, live }: { agent: Agent; live: boolean }) {
  const isCoordinator = agent.role === 'orchestrator';
  return (
    <div className="hz-post">
      <span className="hz-post__name">
        <i
          className={`${isCoordinator ? 'hz-led hz-led--core' : 'hz-led hz-led--ok'}${live ? ' hz-led--live' : ''}`}
          aria-hidden
        />{' '}
        {agent.name}
      </span>
      <span className="hz-post__role">
        {isCoordinator ? 'coordination' : 'spécialiste'} ·{' '}
        {agent.status === 'active' ? 'en service' : 'hors service'}
      </span>
    </div>
  );
}

export function ConveyorMap({ systems, agents, missions }: Props) {
  if (systems.length === 0) {
    return (
      <p className="hz-telemetry" style={{ color: 'var(--muted-foreground)' }}>
        Aucune ligne de production enregistrée.
      </p>
    );
  }

  return (
    <div className="space-y-4">
      {systems.map((system) => {
        const lineAgents = agents.filter((agent) => agent.orchestrator_id === system.id);
        const line = missions.filter((mission) => mission.orchestrator_id === system.id);
        const running = line.filter((mission) => RUNNING.has(mission.status)).length;
        const done = line.filter((mission) => mission.status === 'completed').length;
        const failed = line.filter((mission) => mission.status === 'failed').length;
        const state: LineState = failed
          ? 'err'
          : running
            ? 'core'
            : system.status === 'active'
              ? 'ok'
              : 'idle';
        const coordinator = lineAgents.find((agent) => agent.role === 'orchestrator');
        const specialists = lineAgents.filter((agent) => agent.role !== 'orchestrator');

        return (
          <section
            key={system.id}
            className={`hz-module hz-module--interactive px-4 py-3 ${state === 'core' ? 'hz-module--core' : state === 'err' ? 'hz-module--crit' : state === 'ok' ? 'hz-module--ok' : ''}`}
            aria-label={`Ligne ${system.name}`}
          >
            <header className="hz-headrail" style={{ marginBottom: 12 }}>
              <i className={LED[state]} aria-hidden />
              <h3 className="hz-title" style={{ margin: 0, fontSize: 16 }}>{system.name}</h3>
              <span className="hz-telemetry" style={{ color: 'var(--muted-foreground)' }}>
                {system.kind} · v{system.version || '—'}
              </span>
              <span className="hz-headrail__slot" aria-hidden />
              <span className="hz-led-label">
                <Boxes size={12} /> {lineAgents.length} postes
              </span>
              <span className="hz-led-label">
                <Cog size={12} /> {running} en cycle
              </span>
              <span className="hz-led-label" style={{ color: 'var(--sig-ok)' }}>
                {done} validées
              </span>
              {failed > 0 && (
                <span className="hz-led-label" style={{ color: 'var(--sig-danger)' }}>
                  <ShieldAlert size={12} /> {failed} échec{failed > 1 ? 's' : ''}
                </span>
              )}
            </header>

            <div className="flex flex-wrap items-center gap-y-3">
              {coordinator ? (
                <Post agent={coordinator} live={running > 0} />
              ) : (
                <div className="hz-post" style={{ borderColor: 'rgba(245,158,11,0.5)' }}>
                  <span className="hz-post__name" style={{ color: 'var(--sig-crit)' }}>
                    <i className="hz-led hz-led--warn" aria-hidden /> Coordination absente
                  </span>
                  <span className="hz-post__role">ligne non exécutable</span>
                </div>
              )}

              {specialists.map((agent) => (
                <div key={agent.id} className="flex min-w-[28px] flex-1 items-center">
                  <span className={CONVEYOR[state]} style={{ flex: 1 }} aria-hidden />
                  <Post agent={agent} live={running > 0} />
                </div>
              ))}

              {specialists.length === 0 && (
                <div className="flex min-w-[28px] flex-1 items-center">
                  <span className={CONVEYOR[state]} style={{ flex: 1 }} aria-hidden />
                  <span className="hz-telemetry" style={{ color: 'var(--muted-foreground)' }}>
                    aucun poste spécialisé
                  </span>
                </div>
              )}
            </div>

            <p className="hz-telemetry mt-3" style={{ color: 'var(--muted-foreground)', margin: 0 }}>
              <Factory size={11} /> {line.filter((m) => RUNNING.has(m.status)).map((m) => m.title).join(' · ') || 'aucun produit en circulation'}
            </p>
          </section>
        );
      })}
    </div>
  );
}
