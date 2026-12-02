import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { AlertTriangle, CheckCircle2, CreditCard, Loader2, Plus, RefreshCw } from 'lucide-react';
import { paymentsApi } from '../../api/payments';
import type { Payment, PaymentEvent, PaymentProvider, PaymentProviderStat } from '../../api/payments';
import { describeApiError } from '../../api/errors';

/**
 * Page Paiements : liste des PaymentIntents enregistrés et création.
 *
 * La validation humaine est obligatoire : sans `confirm`, le serveur répond
 * `requires_human_validation` et aucun paiement n'est créé. L'interface le dit
 * explicitement et ne cache jamais cet état.
 */
const statusStyle: Record<string, string> = {
  requires_payment_method: 'bg-amber-400/10 text-amber-300',
  requires_human_validation: 'bg-amber-400/10 text-amber-300',
  pending: 'bg-amber-400/10 text-amber-300',
  succeeded: 'bg-emerald-400/10 text-emerald-300',
  processing: 'bg-cyan-400/10 text-cyan-300',
  canceled: 'bg-slate-500/10 text-[var(--muted-foreground)]',
  failed: 'bg-rose-400/10 text-rose-300',
  refunded: 'bg-violet-400/10 text-violet-300',
  partially_refunded: 'bg-violet-400/10 text-violet-300',
};

const badge = (value: string) =>
  `rounded-full px-2 py-0.5 text-[10px] font-medium ${statusStyle[value] ?? 'bg-[var(--hover)] text-[var(--foreground)]'}`;

/** Devises sans décimale (FCFA, yen…) : le montant est déjà en unité entière. */
const ZERO_DECIMAL = new Set(['xof', 'xaf', 'jpy', 'cdf', 'kmf', 'bif', 'mga']);

const formatAmount = (amount: number, currency: string) =>
  ZERO_DECIMAL.has(currency.toLowerCase())
    ? `${Math.round(amount)} ${currency.toUpperCase()}`
    : `${(amount / 100).toFixed(2)} ${currency.toUpperCase()}`;

export const Payments = () => {
  const [items, setItems] = useState<Payment[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const [amount, setAmount] = useState('1000');
  const [currency, setCurrency] = useState('eur');
  const [detail, setDetail] = useState('');
  const [confirm, setConfirm] = useState(false);
  const [providers, setProviders] = useState<PaymentProvider[]>([]);
  const [provider, setProvider] = useState('');
  const [mode, setMode] = useState<'intent' | 'checkout'>('checkout');
  const [customer, setCustomer] = useState('');
  const [checkoutUrl, setCheckoutUrl] = useState<string | null>(null);
  const [events, setEvents] = useState<PaymentEvent[]>([]);
  const [refunding, setRefunding] = useState<string | null>(null);
  const [syncing, setSyncing] = useState<string | null>(null);
  const [filterProvider, setFilterProvider] = useState('');
  const [stats, setStats] = useState<PaymentProviderStat[]>([]);

  const load = useCallback(async () => {
    setError(null);
    try {
      const response = await paymentsApi.list(filterProvider || undefined);
      setItems(response.items ?? []);
    } catch (caught) {
      setError(describeApiError(caught));
    } finally {
      setLoading(false);
    }
  }, [filterProvider]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    let alive = true;
    paymentsApi
      .events()
      .then((response) => {
        if (alive) setEvents(response.items ?? []);
      })
      .catch(() => {
        /* le journal d'événements ne doit pas bloquer la page */
      });
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    let alive = true;
    paymentsApi
      .providers()
      .then((response) => {
        if (!alive) return;
        setProviders(response.items ?? []);
      })
      .catch(() => {
        /* l'absence de registre ne doit pas bloquer la page */
      });
    return () => {
      alive = false;
    };
  }, []);

  // Synthèse par fournisseur : rechargée à chaque changement de la liste.
  useEffect(() => {
    let alive = true;
    paymentsApi
      .stats()
      .then((response) => {
        if (alive) setStats(response.providers ?? []);
      })
      .catch(() => {
        /* la synthèse ne doit pas bloquer la page */
      });
    return () => {
      alive = false;
    };
  }, [items]);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!provider) {
      setError('Choisissez un fournisseur avant de créer le paiement.');
      setNotice(null);
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      // Clé d'idempotence : un double-clic ne crée jamais deux paiements.
      const idempotencyKey = crypto.randomUUID();
      const result = await paymentsApi.create(
        {
          amount: Number(amount),
          currency,
          confirm,
          detail,
          provider: provider || undefined,
          mode,
          customer: customer || undefined,
        },
        idempotencyKey,
      );
      if (result.status === 'requires_human_validation') {
        setCheckoutUrl(null);
        setNotice(
          'Validation humaine requise : aucun paiement créé. Cochez « Je confirme » puis relancez.',
        );
      } else if (result.replayed) {
        setNotice(
          `Rejeu détecté : aucun nouveau paiement créé, celui déjà enregistré est renvoyé (${result.id ?? 'inconnu'}).`,
        );
      } else {
        setNotice(`Paiement créé : ${result.id ?? 'identifiant inconnu'} (${result.status}).`);
        setCheckoutUrl(result.checkout_url ?? null);
        setConfirm(false);
        await load();
      }
    } catch (caught) {
      setError(describeApiError(caught));
    } finally {
      setBusy(false);
    }
  };

  const refund = async (payment: Payment) => {
    const label = formatAmount(payment.amount, payment.currency);
    if (!window.confirm(`Rembourser ${label} pour ${payment.id} ?`)) return;
    setRefunding(payment.id);
    setError(null);
    setNotice(null);
    try {
      const result = await paymentsApi.refund(payment.id, {});
      setNotice(
        `Remboursement ${result.status ?? 'envoyé'} : ${result.id ?? 'sans identifiant'}.`,
      );
      await load();
    } catch (caught) {
      setError(describeApiError(caught));
    } finally {
      setRefunding(null);
    }
  };

  const verify = async (payment: Payment) => {
    setSyncing(payment.id);
    setError(null);
    setNotice(null);
    try {
      const result = await paymentsApi.sync(payment.id);
      setNotice(
        `Vérification ${result.provider ?? ''} : ${result.previous} → ${result.current}` +
          (result.changed ? ' (mis à jour)' : ' (inchangé)') +
          (result.detail ? ` — ${result.detail}` : ''),
      );
      await load();
    } catch (caught) {
      setError(describeApiError(caught));
    } finally {
      setSyncing(null);
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="hz-eyebrow">Paiements</p>
          <h1 className="mt-1 flex items-center gap-2 text-lg font-semibold text-[var(--foreground)]">
            <CreditCard size={16} /> Paiements
          </h1>
          <p className="mt-1 text-xs text-[var(--muted-foreground)]">
            Création multi-fournisseurs (SasPay, Stripe, PayPal, Mollie, MoneyFusion) et suivi par fournisseur. La validation humaine est obligatoire.
          </p>
        </div>
        <button type="button" className="hz-btn hz-btn--ghost" onClick={() => void load()}>
          <RefreshCw size={12} className="mr-1 inline" /> Rafraîchir
        </button>
      </header>

      {error && (
        <div className="flex items-start gap-2 rounded-lg border border-rose-400/20 bg-rose-400/10 p-3 text-xs text-rose-200">
          <AlertTriangle size={14} className="mt-0.5 shrink-0" />
          <span>{error}</span>
        </div>
      )}
      {notice && (
        <div className="flex items-start gap-2 rounded-lg border border-cyan-400/20 bg-cyan-400/10 p-3 text-xs text-cyan-100">
          <CheckCircle2 size={14} className="mt-0.5 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {checkoutUrl && (
        <div className="flex items-start gap-2 rounded-lg border border-emerald-400/20 bg-emerald-400/10 p-3 text-xs text-emerald-100">
          <CheckCircle2 size={14} className="mt-0.5 shrink-0" />
          <span>
            Lien de paiement :{' '}
            <a className="underline" href={checkoutUrl} target="_blank" rel="noreferrer">
              {checkoutUrl}
            </a>
          </span>
        </div>
      )}

      <section className="hz-panel p-4">
        <p className="hz-eyebrow">Créer un paiement</p>
        <form className="mt-3 grid gap-3 md:grid-cols-4" onSubmit={submit}>
          <label className="text-xs text-[var(--muted-foreground)]">
            Montant ({ZERO_DECIMAL.has(currency) ? 'unité' : 'centimes'})
            <input
              type="number"
              min={1}
              value={amount}
              onChange={(event) => setAmount(event.target.value)}
              className="mt-1 w-full rounded-md border border-[var(--border)] bg-black/30 px-2 py-1.5 text-xs text-[var(--foreground)] focus:border-cyan-500/40 focus:outline-none"
              required
            />
          </label>
          <label className="text-xs text-[var(--muted-foreground)]">
            Devise
            <select
              value={currency}
              onChange={(event) => setCurrency(event.target.value)}
              className="mt-1 w-full rounded-md border border-[var(--border)] bg-black/30 px-2 py-1.5 text-xs text-[var(--foreground)] focus:border-cyan-500/40 focus:outline-none"
            >
              <option value="eur">EUR</option>
              <option value="usd">USD</option>
              <option value="gbp">GBP</option>
              <option value="xaf">XAF (FCFA Congo)</option>
              <option value="xof">XOF (FCFA UEMOA)</option>
            </select>
          </label>
          <label className="text-xs text-[var(--muted-foreground)]">
            Fournisseur
            <select
              value={provider}
              onChange={(event) => {
                const next = event.target.value;
                setProvider(next);
                // MoneyFusion : page hébergée uniquement, montants en FCFA.
                if (next === 'moneyfusion') {
                  setMode('checkout');
                  setCurrency('xaf');
                }
              }}
              className="mt-1 w-full rounded-md border border-[var(--border)] bg-black/30 px-2 py-1.5 text-xs text-[var(--foreground)] focus:border-cyan-500/40 focus:outline-none"
            >
              <option value="">— Choisir un fournisseur —</option>
              {providers.map((item) => (
                <option key={item.kind} value={item.kind}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs text-[var(--muted-foreground)]">
            Mode
            <select
              value={mode}
              onChange={(event) => setMode(event.target.value as 'intent' | 'checkout')}
              className="mt-1 w-full rounded-md border border-[var(--border)] bg-black/30 px-2 py-1.5 text-xs text-[var(--foreground)] focus:border-cyan-500/40 focus:outline-none"
            >
              <option value="checkout">Checkout (lien hébergé)</option>
              <option value="intent">PaymentIntent (direct)</option>
            </select>
          </label>
          <label className="text-xs text-[var(--muted-foreground)] md:col-span-2">
            Client (identifiant, facultatif)
            <input
              type="text"
              value={customer}
              onChange={(event) => setCustomer(event.target.value)}
              placeholder="cus_… ou adresse e-mail"
              className="mt-1 w-full rounded-md border border-[var(--border)] bg-black/30 px-2 py-1.5 text-xs text-[var(--foreground)] placeholder:text-[var(--muted-foreground)] focus:border-cyan-500/40 focus:outline-none"
            />
          </label>
          <label className="text-xs text-[var(--muted-foreground)] md:col-span-2">
            Référence (facultatif)
            <input
              type="text"
              value={detail}
              onChange={(event) => setDetail(event.target.value)}
              placeholder="Ex. Commande #123"
              className="mt-1 w-full rounded-md border border-[var(--border)] bg-black/30 px-2 py-1.5 text-xs text-[var(--foreground)] placeholder:text-[var(--muted-foreground)] focus:border-cyan-500/40 focus:outline-none"
            />
          </label>
          <label className="flex items-center gap-2 text-xs text-[var(--foreground)] md:col-span-3">
            <input
              type="checkbox"
              checked={confirm}
              onChange={(event) => setConfirm(event.target.checked)}
              className="h-3.5 w-3.5 accent-cyan-500"
            />
            Je confirme créer ce paiement (obligatoire)
          </label>
          <button type="submit" className="hz-btn" disabled={busy}>
            {busy ? (
              <Loader2 size={12} className="mr-1 inline animate-spin" />
            ) : (
              <Plus size={12} className="mr-1 inline" />
            )}
            Créer
          </button>
        </form>
      </section>

      {stats.length > 0 && (
        <section className="hz-panel p-0">
          <div className="flex items-center justify-between border-b border-[var(--border)] px-4 py-3">
            <p className="hz-eyebrow">Synthèse par fournisseur</p>
            <span className="text-[11px] text-[var(--muted-foreground)]">{stats.length}</span>
          </div>
          <ul className="divide-y divide-[var(--border)]">
            {stats.map((entry) => (
              <li key={entry.provider} className="flex flex-wrap items-center gap-3 px-4 py-2.5">
                <span className="text-xs font-medium text-[var(--foreground)]">{entry.provider}</span>
                <span className="text-[11px] text-[var(--muted-foreground)]">{entry.count} op.</span>
                {Object.entries(entry.by_mode).map(([entryMode, count]) => (
                  <span
                    key={entryMode}
                    className="rounded-full bg-[var(--hover)] px-2 py-0.5 text-[10px] text-[var(--foreground)]"
                  >
                    {entryMode} : {count}
                  </span>
                ))}
                {Object.entries(entry.amounts).map(([cur, total]) => (
                  <span key={cur} className="text-[11px] text-[var(--muted-foreground)]">
                    {formatAmount(total, cur)}
                  </span>
                ))}
                <button
                  type="button"
                  className="ml-auto text-[10px] text-cyan-300 underline"
                  onClick={() => setFilterProvider(entry.provider)}
                >
                  Filtrer
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="hz-panel p-0">
        <div className="flex flex-wrap items-center gap-2 border-b border-[var(--border)] px-4 py-3">
          <p className="hz-eyebrow">Paiements enregistrés</p>
          <select
            value={filterProvider}
            onChange={(event) => setFilterProvider(event.target.value)}
            className="rounded-md border border-[var(--border)] bg-black/30 px-2 py-1 text-[11px] text-[var(--foreground)]"
          >
            <option value="">Tous fournisseurs</option>
            {providers.map((item) => (
              <option key={item.kind} value={item.kind}>
                {item.label}
              </option>
            ))}
          </select>
          <span className="ml-auto text-[11px] text-[var(--muted-foreground)]">{items.length}</span>
        </div>
        {loading ? (
          <p className="p-4 text-xs text-[var(--muted-foreground)]">Chargement…</p>
        ) : items.length === 0 ? (
          <p className="p-4 text-xs text-[var(--muted-foreground)]">
            Aucun paiement enregistré. Créez-en un avec la validation humaine.
          </p>
        ) : (
          <ul className="divide-y divide-[var(--border)]">
            {items.map((payment) => (
              <li key={payment.id} className="flex flex-wrap items-center gap-2 px-4 py-2.5">
                <span className="font-mono text-[11px] text-[var(--foreground)]">{payment.id}</span>
                <span className="text-xs text-[var(--foreground)]">
                  {formatAmount(payment.amount, payment.currency)}
                </span>
                {payment.provider && (
                  <span className="rounded-full bg-[var(--hover)] px-2 py-0.5 text-[10px] text-[var(--foreground)]">
                    {payment.provider}
                  </span>
                )}
                {payment.mode && <span className="text-[10px] text-[var(--muted-foreground)]">{payment.mode}</span>}
                <span className={badge(payment.status)}>{payment.status}</span>
                {payment.checkout_url && (
                  <a
                    className="text-[11px] text-cyan-300 underline"
                    href={payment.checkout_url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Lien de paiement
                  </a>
                )}
                {payment.detail && (
                  <span className="text-[11px] text-[var(--muted-foreground)]">{payment.detail}</span>
                )}
                <span className="ml-auto flex items-center gap-2">
                  <button
                    type="button"
                    className="hz-btn hz-btn--ghost"
                    disabled={syncing === payment.id}
                    onClick={() => void verify(payment)}
                  >
                    {syncing === payment.id ? 'Vérification…' : 'Vérifier'}
                  </button>
                  <button
                    type="button"
                    className="hz-btn hz-btn--ghost"
                    disabled={refunding === payment.id}
                    onClick={() => void refund(payment)}
                  >
                    {refunding === payment.id ? 'Remboursement…' : 'Rembourser'}
                  </button>
                </span>
                <span className="text-[10px] text-[var(--muted-foreground)]">{payment.created_at}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="hz-panel p-0">
        <div className="flex items-center justify-between border-b border-[var(--border)] px-4 py-3">
          <p className="hz-eyebrow">Événements fournisseurs</p>
          <span className="text-[11px] text-[var(--muted-foreground)]">{events.length}</span>
        </div>
        {events.length === 0 ? (
          <p className="p-4 text-xs text-[var(--muted-foreground)]">
            Aucun webhook reçu. Déclarez /api/v1/payments/webhook/&lt;fournisseur&gt; chez le fournisseur.
          </p>
        ) : (
          <ul className="divide-y divide-[var(--border)]">
            {events.map((item) => (
              <li key={item.id} className="flex flex-wrap items-center gap-2 px-4 py-2.5">
                <span className="font-mono text-[11px] text-[var(--foreground)]">{item.id}</span>
                <span className="text-[11px] text-[var(--muted-foreground)]">{item.type}</span>
                {item.payment_id && (
                  <span className="font-mono text-[10px] text-[var(--muted-foreground)]">{item.payment_id}</span>
                )}
                <span className="ml-auto text-[10px] text-[var(--muted-foreground)]">{item.created_at}</span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
};

export default Payments;

