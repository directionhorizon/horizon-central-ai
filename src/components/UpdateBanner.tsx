import { useUpdateAvailable } from '../shared/useUpdateAvailable';

/**
 * Bandeau « nouvelle version disponible ».
 *
 * Un onglet resté ouvert peut exécuter longtemps une version périmée de
 * l'application. Ce bandeau en informe l'utilisateur et lui propose un
 * rechargement en un clic : **aucune manipulation de cache n'est demandée**, et
 * le travail en cours n'est pas interrompu tant qu'il n'a pas cliqué.
 *
 * Il ne s'affiche que si une empreinte de build DIFFÉRENTE a réellement été
 * observée (voir `useUpdateAvailable`).
 */
export function UpdateBanner() {
  const { available, reload } = useUpdateAvailable();

  if (!available) return null;

  return (
    <div
      role="status"
      aria-live="polite"
      style={{
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        flexWrap: 'wrap',
        gap: '0.75rem',
        padding: '0.5rem 1rem',
        background: '#0f172a',
        color: '#f8fafc',
        fontSize: '0.875rem',
        lineHeight: 1.4,
        borderBottom: '1px solid rgba(248, 250, 252, 0.15)',
      }}
    >
      <span>Une nouvelle version de HORIZON est disponible.</span>
      <button
        type="button"
        onClick={reload}
        style={{
          padding: '0.25rem 0.85rem',
          borderRadius: '999px',
          border: '1px solid currentColor',
          background: 'transparent',
          color: 'inherit',
          font: 'inherit',
          cursor: 'pointer',
        }}
      >
        Recharger
      </button>
    </div>
  );
}
