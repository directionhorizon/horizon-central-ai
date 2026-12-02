import type { ReactNode } from 'react';

type Props = {
  /** Sur-titre : espace + fonction de la page (ex. « HORIZON CENTRAL AI · SUPERVISION »). */
  eyebrow: string;
  title: string;
  subtitle?: string;
  /** Commandes de la page : actualiser, ouvrir l'espace voisin, etc. */
  actions?: ReactNode;
  /** Affiche la marque : réservé à la page d'entrée d'un espace. */
  mark?: boolean;
};

/**
 * En-tête de page unique de HORIZON.
 *
 * Une seule grammaire pour tous les espaces : sur-titre (où suis-je),
 * titre, sous-titre (ce que fait la page, et ce qu'elle ne fait pas),
 * puis les commandes. La marque n'apparaît que là où elle informe.
 */
export function PageHeader({ eyebrow, title, subtitle, actions, mark = false }: Props) {
  return (
    <header className="hz-page-head">
      <div className="hz-page-head__id">
        {mark && (
          <img
            className="hz-page-head__mark"
            src="/logo-horizon.svg"
            alt=""
            width={44}
            height={44}
            aria-hidden="true"
          />
        )}
        <div>
          <p className="hz-eyebrow">{eyebrow}</p>
          <h1 className="hz-title">{title}</h1>
          {subtitle && <p className="hz-subtitle">{subtitle}</p>}
        </div>
      </div>
      {actions && <div className="hz-page-head__actions">{actions}</div>}
    </header>
  );
}

export default PageHeader;
