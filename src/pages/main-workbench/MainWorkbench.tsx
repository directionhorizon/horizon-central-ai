import { useEffect, useRef, useState } from 'react';
import { ArrowUp, Bot, CheckCircle2, FileText, Paperclip, Plus, Sparkles, User } from 'lucide-react';
import { useChatSession } from '../../shared/ChatSessionContext';
import { AskHero } from '../../components/AskHero';
import { PageHeader } from '../../components/PageHeader';
import { modelsApi } from '../../api/models';

/** Fichier en attente d'envoi : l'objet `File` réel est conservé (jamais son seul nom). */
type PendingFile = {
  id: string;
  file: File;
};

//: Plafond du texte extrait par fichier (aligné sur le serveur).
const TEXT_LIMIT = 200_000;
//: Plafond du nombre de fichiers traités par message (aligné sur le serveur).
const MAX_FILES = 10;
//: Plafond du binaire transmis (aligné sur le serveur : 8 Mo avant base64).
const MAX_BINARY_BYTES = 8 * 1024 * 1024;

const formatSize = (bytes: number): string => {
  if (bytes < 1024) return `${bytes} o`;
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} Ko`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} Mo`;
};

/**
 * Le fichier est-il lisible comme du TEXTE ?
 *
 * On se fie au type MIME puis à l'extension. Un binaire (image, PDF, zip…) n'est
 * PAS extrait : il est transmis avec ses métadonnées, et l'interface le dit —
 * plutôt que d'inventer un contenu.
 */
const isTextLike = (file: File): boolean => {
  if (file.type.startsWith('text/')) return true;
  if (/^application\/(json|xml|x-yaml|javascript|typescript)$/.test(file.type)) return true;
  return /\.(md|txt|csv|tsv|json|ya?ml|xml|html?|css|js|jsx|ts|tsx|py|java|cs|go|rs|rb|php|sql|sh|ini|toml|cfg|conf|log|env)$/i.test(
    file.name,
  );
};

/** Lit un fichier en texte, plafonné. Un binaire renvoie '' (rien n'est inventé). */
const readAsText = async (file: File): Promise<string> => {
  if (!isTextLike(file)) return '';
  try {
    const text = await file.text();
    return text.length > TEXT_LIMIT ? `${text.slice(0, TEXT_LIMIT)}\n\n[...tronqué]` : text;
  } catch {
    return '';
  }
};

const fileKey = (file: File): string => `${file.name}:${file.size}:${file.lastModified}`;

/**
 * Lit un fichier binaire en base64 (data-URL).
 *
 * Le navigateur ne sait pas lire un PDF : il l'envoie donc tel quel, et c'est le
 * **serveur** qui en extrait le texte (pypdf pour un PDF, OCR pour une image). Au
 * delà de la limite serveur, rien n'est envoyé — et l'interface le dira.
 */
const readAsDataUrl = (file: File): Promise<string> =>
  new Promise((resolve) => {
    if (file.size > MAX_BINARY_BYTES) {
      resolve('');
      return;
    }
    const reader = new FileReader();
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
    reader.onerror = () => resolve('');
    reader.readAsDataURL(file);
  });

const SUGGESTIONS = [{
  id: 'rerank',
  label: 'Rédiger un plan de test'
}, {
  id: 'latency',
  label: 'Analyser les compromis de latence'
}, {
  id: 'tests',
  label: 'Générer des cas d’évaluation'
}];
export const MainWorkbench = () => {
  const { messages, sendMessage, status, errorMessage, clearError, execution, sessionTitle } = useChatSession();
  const [draft, setDraft] = useState('');
  const [pending, setPending] = useState<PendingFile[]>([]);
  const [dragging, setDragging] = useState(false);
  // Disponibilité réelle du fournisseur : lue auprès du backend, jamais déduite
  // d'une exécution précédente (sinon l'accueil annonce « aucun fournisseur »
  // alors que Gemini est bien configuré).
  const [providerReady, setProviderReady] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const busy = status === 'loading';

  useEffect(() => {
    let cancelled = false;
    modelsApi
      .list()
      .then((response) => {
        if (cancelled) return;
        setProviderReady(response.items.some((provider) => provider.status === 'available'));
      })
      .catch(() => {
        if (!cancelled) setProviderReady(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);
  /** Ajoute des fichiers (trombone, collage, glisser-déposer) — sans doublon. */
  const addFiles = (incoming: FileList | File[] | null) => {
    if (!incoming) return;
    const list = Array.from(incoming);
    if (list.length === 0) return;
    setPending((current) => {
      const connus = new Set(current.map((item) => fileKey(item.file)));
      const ajouts = list
        .filter((file) => !connus.has(fileKey(file)))
        .map((file) => ({
          id: `${fileKey(file)}-${Math.random().toString(36).slice(2, 8)}`,
          file,
        }));
      return [...current, ...ajouts].slice(0, MAX_FILES);
    });
  };

  /**
   * Envoie le message AVEC ses fichiers.
   *
   * Le texte de chaque fichier est extrait ICI (`File.text()`) puis transmis au
   * serveur : c'est précisément ce qui permet à HORIZON de LIRE la pièce jointe au
   * lieu de n'en connaître que le nom.
   */
  const submitMessage = () => {
    const value = draft.trim();
    if ((!value && pending.length === 0) || busy) return;
    const files = pending;
    setDraft('');
    setPending([]);
    void (async () => {
      const attachments = await Promise.all(
        files.map(async (item) => {
          const text = await readAsText(item.file);
          // Texte : déjà lisible. Binaire (PDF, image…) : envoyé en base64, c'est
          // le SERVEUR qui en extrait le texte.
          const data = text ? '' : await readAsDataUrl(item.file);
          return {
            name: item.file.name,
            mime: item.file.type || 'application/octet-stream',
            size: item.file.size,
            content: text,
            data,
          };
        }),
      );
      await sendMessage(value, attachments);
    })();
  };
  return <div className="min-h-screen bg-[var(--background)] text-[var(--foreground)]">

      <div className="mx-auto flex min-h-screen w-full max-w-[1500px] flex-col">
        <section className="mx-auto flex w-full max-w-5xl flex-1 flex-col px-5 pb-8 pt-4 sm:px-8" aria-label="Espace de travail">
          <PageHeader
            eyebrow="HORIZON CENTRAL AI · POSTE DE TRAVAIL"
            title="Espace de travail"
            subtitle="Le dialogue avec HORIZON CORE se tient ici, et seulement ici. Les autres espaces mesurent, configurent ou relient — ils ne redonnent pas la parole."
            mark
            actions={
              <span className="hz-btn hz-btn--ghost">
                <CheckCircle2 size={13} className={status === 'error' ? 'mr-1.5 inline text-rose-400' : 'mr-1.5 inline text-emerald-400'} />
                {busy ? 'Traitement…' : sessionTitle ?? 'Session locale'}
              </span>
            }
          />

          {messages.length === 0 && <AskHero active={busy} modelReady={providerReady} />}

          {errorMessage && <div role="alert" className="mb-4 flex items-start justify-between gap-3 rounded-xl border border-rose-400/30 bg-rose-400/10 px-4 py-3 text-xs leading-5 text-rose-200"><span>{errorMessage}</span><button type="button" onClick={clearError} className="shrink-0 rounded-md border border-rose-300/30 px-2 py-1 text-[11px] hover:bg-rose-400/10">Fermer</button></div>}
          {execution && <p className="mb-4 text-[11px] text-[var(--muted-foreground)]">Dernier enregistrement serveur : <span className="text-[var(--foreground)]">{execution.status}</span>{execution.provider_id ? ` · ${execution.provider_id}` : ' · sélection automatique du fournisseur'}</p>}

          <div className="flex-1 space-y-6 overflow-y-auto pr-2 scrollbar-hide" aria-label="Conversation history">
            {messages.map(message => <article key={message.id} className={`flex gap-3 ${message.role === 'user' ? 'justify-end' : 'justify-start'}`}>
                {message.role === 'assistant' && <div className="mt-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-cyan-400/20 bg-cyan-400/10 text-cyan-300"><Bot size={16} /></div>}
                <div className={`max-w-2xl ${message.role === 'user' ? 'items-end' : 'items-start'} flex flex-col`}>
                  <div className={`mb-1.5 flex items-center gap-2 text-[11px] text-[var(--muted-foreground)] ${message.role === 'user' ? 'flex-row-reverse' : ''}`}>
                    <span className="font-semibold uppercase tracking-wider">{message.role === 'user' ? 'Vous' : 'HORIZON CORE'}</span>
                    <span>{message.time}</span>
                  </div>
                  <div className={`rounded-2xl border px-5 py-4 text-sm leading-7 shadow-xl ${message.role === 'user' ? 'rounded-tr-md border-cyan-400/20 bg-cyan-400/[0.09] text-[var(--foreground)]' : 'rounded-tl-md border-[var(--border)] bg-[var(--hover)] text-[var(--foreground)] backdrop-blur-xl'}`}>
                    <p>{message.content}</p>
                    {message.attachments && message.attachments.length > 0 && <div className="mt-4 space-y-2">{message.attachments.map((attachment, index) => <div key={`${attachment.name}-${index}`} className="flex items-center gap-3 rounded-xl border border-[var(--border)] bg-black/20 px-3 py-2.5"><div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[var(--hover)] text-[var(--foreground)]"><FileText size={16} /></div><div className="min-w-0"><p className="truncate text-xs font-medium text-[var(--foreground)]">{attachment.name}</p><p className="text-[11px] text-[var(--muted-foreground)]">{attachment.document_id ? `${formatSize(attachment.size)} · texte indexé (${attachment.extract ?? 'client'})` : `${formatSize(attachment.size)} · ${attachment.detail || 'contenu non extrait'}`}</p>{attachment.links && attachment.links.length > 0 && <ul className="mt-1 space-y-0.5">{attachment.links.map((lien, rang) => <li key={`${lien.url}-${rang}`} className="truncate text-[11px] text-cyan-300/80" title={lien.detail}>{lien.statut ? '🌐' : '⛔'} {lien.url}{lien.titre ? ` — ${lien.titre}` : ''}</li>)}</ul>}</div></div>)}</div>}
                  </div>
                </div>
                {message.role === 'user' && <div className="mt-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-[var(--border)] bg-[var(--hover)] text-[var(--foreground)]"><User size={16} /></div>}
              </article>)}
          </div>

          <div className="mt-8">
            <div className="mb-3 flex flex-wrap gap-2">
              {SUGGESTIONS.map(suggestion => <button key={suggestion.id} type="button" onClick={() => setDraft(suggestion.label)} className="rounded-full border border-[var(--border)] bg-[var(--hover)] px-3 py-1.5 text-xs text-[var(--muted-foreground)] transition hover:border-cyan-400/30 hover:text-cyan-300"><span>{suggestion.label}</span></button>)}
            </div>
            {pending.length > 0 && <div className="mb-2 flex flex-wrap gap-2">{pending.map(item => <div key={item.id} className="flex items-center gap-2 rounded-lg border border-cyan-400/20 bg-cyan-400/10 px-3 py-2 text-xs text-cyan-200"><Paperclip size={13} /><span className="max-w-[240px] truncate">{item.file.name}</span><span className="text-cyan-400/60">{formatSize(item.file.size)}</span>{!isTextLike(item.file) && item.file.size > MAX_BINARY_BYTES ? <span className="text-amber-300">⚠ trop volumineux pour extraction</span> : null}<button type="button" aria-label={`Retirer ${item.file.name}`} onClick={() => setPending(current => current.filter(entry => entry.id !== item.id))} className="rounded px-1 hover:bg-cyan-400/20">×</button></div>)}</div>}
            <div
              className={`hz-card p-2 shadow-2xl shadow-black/20 backdrop-blur-xl focus-within:border-cyan-400/40 ${dragging ? 'border-cyan-400/70 bg-cyan-400/[0.06]' : ''}`}
              onDragOver={event => {
                event.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={event => {
                event.preventDefault();
                setDragging(false);
                addFiles(event.dataTransfer?.files ?? null);
              }}
            >
              <textarea
                value={draft}
                onChange={event => setDraft(event.target.value)}
                onPaste={event => {
                  // Un FICHIER collé ne doit JAMAIS insérer de texte dans le champ :
                  // on annule l'insertion par défaut (c'est elle qui produisait le
                  // texte parasite) et on conserve le fichier.
                  const files = event.clipboardData?.files;
                  if (files && files.length > 0) {
                    event.preventDefault();
                    addFiles(files);
                  }
                }}
                onKeyDown={event => {
                  if (event.key === 'Enter' && !event.shiftKey) {
                    event.preventDefault();
                    submitMessage();
                  }
                }}
                rows={2}
                placeholder="Posez votre question à HORIZON sur ce projet…"
                aria-label="Message à HORIZON"
                className="w-full resize-none bg-transparent px-3 py-2 text-sm leading-6 text-[var(--foreground)] outline-none placeholder:text-[var(--muted-foreground)]"
              />
              <div className="flex items-center justify-between border-t border-[var(--border)] px-2 pt-2">
                <div className="flex items-center gap-1"><input ref={fileInputRef} type="file" multiple className="hidden" onChange={event => {
                  addFiles(event.target.files);
                  // Remise à zéro : permet de re-sélectionner le MÊME fichier ensuite.
                  event.target.value = '';
                }} /><button type="button" aria-label="Joindre des fichiers" onClick={() => fileInputRef.current?.click()} className="rounded-lg p-2 text-[var(--muted-foreground)] transition hover:bg-[var(--hover)] hover:text-cyan-300"><Paperclip size={17} /></button><button type="button" aria-label="Nouveau fil" onClick={() => {
                  setDraft('');
                  setPending([]);
                }} className="rounded-lg p-2 text-[var(--muted-foreground)] transition hover:bg-[var(--hover)] hover:text-[var(--foreground)]"><Plus size={17} /></button><span className="ml-2 hidden text-[11px] text-[var(--muted-foreground)] sm:inline">{dragging ? 'Déposez le fichier pour le joindre' : 'Entrée pour envoyer · Maj + Entrée pour un saut de ligne'}</span></div>
                <button type="button" onClick={submitMessage} aria-label="Envoyer le message" className="flex h-9 w-9 items-center justify-center rounded-xl bg-cyan-400 text-[#071016] shadow-lg shadow-cyan-400/20 transition hover:bg-cyan-300 disabled:cursor-not-allowed disabled:opacity-40" disabled={(!draft.trim() && pending.length === 0) || busy}><ArrowUp size={17} strokeWidth={2.5} /></button>
              </div>
            </div>
            <p className="mt-3 flex items-center justify-center gap-1.5 text-center text-[11px] text-[var(--muted-foreground)]"><Sparkles size={12} /> HORIZON peut se tromper. Vérifiez les décisions sensibles sur vos sources locales.</p>
          </div>
        </section>
      </div>
    </div>;
};
export default MainWorkbench;