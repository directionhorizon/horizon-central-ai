/**
 * Détecte qu'une version PLUS RÉCENTE de l'interface a été publiée.
 *
 * Problème résolu : un onglet ouvert continue d'exécuter son JavaScript jusqu'au
 * bout, même après un déploiement. L'utilisateur travaille alors sur du code
 * périmé — pouvant contenir un défaut déjà corrigé — sans aucun moyen de le
 * savoir. On ne veut donc PAS dépendre de « Ctrl+F5 ».
 *
 * Principe : le serveur publie l'empreinte de son `index.html` (`build_id`). On la
 * relève au montage, au retour sur l'onglet, puis périodiquement. Si elle change,
 * une version plus récente est disponible.
 *
 * Honnêteté : serveur injoignable ou empreinte absente ⇒ **aucune alerte**. On
 * n'annonce jamais une mise à jour qu'on n'a pas réellement constatée.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { capabilitiesApi } from '../api/capabilities';

/** Intervalle de vérification : discret, sans peser sur le serveur. */
const PERIODE_MS = 60_000;

export interface UpdateAvailability {
  /** Vrai seulement si une empreinte DIFFÉRENTE a réellement été observée. */
  available: boolean;
  reload: () => void;
}

export function useUpdateAvailable(): UpdateAvailability {
  const reference = useRef<string | null>(null);
  const [available, setAvailable] = useState(false);

  const verifier = useCallback(async (): Promise<void> => {
    try {
      const sante = await capabilitiesApi.health();
      const actuel = (sante.build_id ?? '').trim();
      if (!actuel) return; // pas d'empreinte : on ne conclut rien
      if (reference.current === null) {
        reference.current = actuel; // première mesure = version en cours d'exécution
        return;
      }
      if (reference.current !== actuel) setAvailable(true);
    } catch {
      // Serveur injoignable : simple report. Aucune alerte injustifiée.
    }
  }, []);

  useEffect(() => {
    void verifier();
    const minuteur = window.setInterval(() => void verifier(), PERIODE_MS);
    const auRetour = () => {
      if (document.visibilityState === 'visible') void verifier();
    };
    document.addEventListener('visibilitychange', auRetour);
    window.addEventListener('focus', auRetour);
    return () => {
      window.clearInterval(minuteur);
      document.removeEventListener('visibilitychange', auRetour);
      window.removeEventListener('focus', auRetour);
    };
  }, [verifier]);

  const reload = useCallback((): void => {
    window.location.reload();
  }, []);

  return { available, reload };
}
