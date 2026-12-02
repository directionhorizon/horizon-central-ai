import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { CornerDownLeft, Gauge, Radio, ShieldCheck, Waypoints } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { useChatSession } from '../shared/ChatSessionContext';

/** Petit utilitaire : expose `--bevel` (taille de coupe d'angle) en style typé. */
const bevel = (size: string): CSSProperties => ({ '--bevel': size } as CSSProperties);

/**
 * HORIZON CORE — hub de commande central.
 *
 * Représentation « salle de contrôle » du hub de commande : cadre renforcé (coins
 * biseautés, rivets, liseré lumineux), télémétrie en temps réel, et l'axe de
 * dialogue avec le système. Le balayage lumineux n'apparaît **que** pendant une
 * opération réelle (`busy`), conformément à la règle de mouvement du projet.
 *
 * `composer` : le dialogue se tient **à un seul endroit** dans toute
 * l'application (le poste de travail). En supervision, on l'omet et le hub
 * renvoie vers ce poste au lieu de dupliquer une zone de saisie.
 */
export interface CoreTelemetry {
  label: string;
  value: string;
  state: 'ok' | 'core' | 'warn' | 'err' | 'idle' | 'wait';
}

interface Props {
  telemetry: CoreTelemetry[];
  busy?: boolean;
  composer?: boolean;
}

const LED_CLASS: Record<CoreTelemetry['state'], string> = {
  ok: 'hz-led hz-led--ok',
  core: 'hz-led hz-led--core',
  warn: 'hz-led hz-led--warn',
  err: 'hz-led hz-led--err',
  idle: 'hz-led',
  wait: 'hz-led hz-led--wait',
};

export function CoreHub({ telemetry, busy = false, composer = true }: Props) {
  const navigate = useNavigate();
  const { messages, status, sendMessage, errorMessage } = useChatSession();
  const [draft, setDraft] = useState('');
  const [sending, setSending] = useState(false);
  const feedRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (feedRef.current) feedRef.current.scrollTop = feedRef.current.scrollHeight;
  }, [messages.length]);

  const canSend = draft.trim().length > 0 && !sending && !busy;

  const submit = async () => {
    if (!canSend) return;
    const text = draft.trim();
    setDraft('');
    setSending(true);
    try {
      await sendMessage(text);
    } finally {
      setSending(false);
    }
  };

  const feed = messages.slice(-8);

  return (
    <section
      className={`hz-module hz-module--core hz-rivets hz-blueprint p-5 ${busy ? 'hz-scan' : ''}`}
      aria-label="HORIZON CORE — poste de pilotage central"
    >
      <header className="hz-headrail">
        <span className="hz-led hz-led--core hz-led--live" aria-hidden />
        <div>
          <p className="hz-eyebrow" style={{ margin: 0 }}>HORIZON CENTRAL AI</p>
          <h2 className="hz-title" style={{ margin: 0, fontSize: 22 }}>HORIZON CORE</h2>
        </div>
        <span className="hz-headrail__slot" aria-hidden />
        <span className="hz-telemetry" style={{ color: 'var(--muted-foreground)' }}>
          {status === 'idle' ? 'EN VEILLE' : busy ? 'CYCLE EN COURS' : 'LIAISON ACTIVE'}
        </span>
      </header>

      <ul className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4" style={{ listStyle: 'none', padding: 0, margin: '0 0 14px' }}>
        {telemetry.map((item) => (
          <li key={item.label} className="hz-module px-3 py-2" style={bevel('7px')}>
            <span className="hz-led-label">
              <i className={LED_CLASS[item.state]} aria-hidden />
              {item.label}
            </span>
            <p className="hz-mono" style={{ margin: '4px 0 0', fontSize: 17, color: 'var(--foreground)' }}>
              {item.value}
            </p>
          </li>
        ))}
      </ul>

      <div
        ref={feedRef}
        className="hz-module hz-mesh"
        style={{
          ...bevel('8px'),
          background: 'var(--background)',
          padding: '12px 14px',
          maxHeight: 260,
          minHeight: 132,
          overflowY: 'auto',
        }}
        role="log"
        aria-live="polite"
      >
        {feed.length === 0 ? (
          <p className="hz-telemetry" style={{ margin: 0, color: 'var(--muted-foreground)' }}>
            {composer
              ? 'Console prête — adressez une instruction au système.'
              : 'Aucun échange récent. Le dialogue se tient au poste de travail.'}
          </p>
        ) : (
          feed.map((message, index) => (
            <p
              key={`${index}-${message.role}`}
              className="hz-mono"
              style={{
                margin: '0 0 8px',
                fontSize: 13,
                color: message.role === 'user' ? 'var(--accent)' : 'var(--foreground)',
              }}
            >
              <span style={{ color: 'var(--muted-foreground)' }}>
                {message.role === 'user' ? 'OPÉRATEUR ›' : 'CORE ›'}{' '}
              </span>
              {message.content}
            </p>
          ))
        )}
      </div>

      {errorMessage && (
        <p className="hz-alert hz-alert--danger" style={{ marginTop: 10 }}>
          <span className="hz-alert__text">{errorMessage}</span>
        </p>
      )}

      {composer ? (
        <div className="mt-3 flex items-end gap-2">
          <label className="sr-only" htmlFor="core-instruction">Instruction destinée à HORIZON CORE</label>
          <textarea
            id="core-instruction"
            className="hz-textarea"
            style={{ minHeight: 54, fontFamily: 'var(--font-tech)', fontSize: 13 }}
            placeholder="Décrivez la mission — le système route vers la ligne compétente."
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault();
                void submit();
              }
            }}
          />
          <button
            type="button"
            className="hz-btn hz-btn--primary"
            onClick={() => void submit()}
            disabled={!canSend}
          >
            {busy ? <Radio size={15} /> : <CornerDownLeft size={15} />}
            <span>{busy ? 'En cours' : 'Transmettre'}</span>
          </button>
        </div>
      ) : (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button
            type="button"
            className="hz-btn hz-btn--primary"
            onClick={() => navigate('/workbench')}
          >
            <Waypoints size={15} />
            <span>Ouvrir le poste de travail</span>
          </button>
          <span className="hz-telemetry" style={{ color: 'var(--muted-foreground)' }}>
            Le dialogue avec le système se tient au poste de travail — ici, supervision.
          </span>
        </div>
      )}

      <footer
        className="hz-telemetry mt-3 flex flex-wrap items-center gap-x-4 gap-y-1"
        style={{ color: 'var(--muted-foreground)' }}
      >
        <span className="hz-led-label"><Gauge size={12} /> ROUTAGE : CORE → LIGNE COMPÉTENTE</span>
        <span className="hz-led-label"><ShieldCheck size={12} /> APPROBATION HUMAINE SUR ACTIONS SENSIBLES</span>
      </footer>
    </section>
  );
}
