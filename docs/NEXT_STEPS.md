# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-06 (clôture du jalon 1.2, lancement des
chantiers parallèles). Les étapes propres à chaque chantier sont dans `docs/chantiers/etat-chantier-N.md`.

## Point d'arrêt en cours : PR de coordination et ouverture des chantiers

1. **Propriétaire** : fusionner la PR de coordination (`coord/lancement-chantiers`) une fois les quatre contrôles
   verts sur son dernier commit, par un commit de fusion comme les PR précédentes. Aucune fusion automatique.
2. **Coordination** : vérifier la CI de `main`, synchroniser le dépôt principal et les quatre worktrees
   (`docs/chantiers/README.md` §4).
3. **Propriétaire** : ouvrir les sessions des chantiers 1 et 2 (`docs/chantiers/README.md` §5). Chantiers 3 et 4
   progressivement (§6).

## Actions du propriétaire (rien n'est exécuté sans accord explicite)

1. **S2 (interrompue)** — dans une console PowerShell **élevée**, depuis le dépôt, diagnostic en lecture seule :

   ```powershell
   Get-ScheduledTask -TaskPath '\TraderIA\' -ErrorAction SilentlyContinue | Format-List TaskName, State
   ```

   - tâche absente : `.\ops\s2\s2.ps1 -Step Cleanup -Apply` (retire compte, profil, droits, dossier), puis
     `.\ops\s2\s2.ps1 -Step Setup -Apply`, puis la suite du runbook (`docs/runbook/experiences-s1-s3.md`,
     « S2 complète ») ;
   - tâche présente : reprendre à `-Step OwnerPhase -Phase write -Apply`.

   Communiquez le résultat du diagnostic à la session de coordination ; S2 reste partiellement validée tant que
   toutes les preuves ne sont pas réunies, puis est répétée sur le VPS.
2. **Clé `owner-2026`** (existe et reste valide ; aucune nouvelle clé) : `traderia keys check` par vous (phrase de
   passe saisie par vous), sauvegarde chiffrée sur deux clés USB BitLocker To Go, empreinte sur papier, puis essai de
   restauration (`docs/runbook/cle-proprietaire.md` §3 et §4). L'assistant ne lit jamais la clé privée.
3. **WSL2** : accord explicite pour appliquer `ops/dev/wslconfig.proposed.ini` (6 Go, 4 processeurs, 2 Go
   d'échange, récupération graduelle). Effets : arrêt de WSL2 et de Docker Desktop, donc de `traderia-pg16`
   (relance : `uv run traderia db up`) ; réglage global qui touche aussi BRVM, ziga, vision-plateforme et Epicure
   (tous arrêtés aujourd'hui) ; sauvegarde `.wslconfig.brvm-2026-12-06` conservée. À faire avant d'ouvrir le
   chantier 3, et hors d'une session de tests d'intégration.
4. **MT5** : installer le terminal de démo XM et MetaEditor, créer le compte de démo A, saisir son mot de passe au
   coffre (`docs/runbook/install-poste-dev.md` §1), pendant les jalons 1.3 et 1.4 du chantier 1.
5. **Stockage externe des points de contrôle du VPS** : choisir l'option (recommandée : stockage objet en mode
   conformité) avant le jalon 1.10 ; aucune souscription sans votre accord
   (`docs/reports/2026-12-06-etude-checkpoints-vps.md`).
6. **Écart d'application de l'ADR 0033** (marqueur `.migrated.json` au lieu d'un renommage `*.imported`) : à
   confirmer.
7. **Visibilité** : passage en privé après vérification de GitHub Pro (`docs/runbook/protection-branche-main.md`).

## Coordination (session principale)

- Intégrer chaque PR de jalon après votre fusion : CI de `main`, report des fichiers d'état dans `PROGRESS`,
  `NEXT_STEPS`, `CHANGELOG`, signal de rebase aux autres chantiers.
- Tenir le registre des migrations et les PR de dépendance (une à la fois).
- Relire l'ajout de `BrokerPort` (jalon 1.3) et toute interface entre le contrôle et l'IA (`COORDINATION.md` §5).
- Accompagner S2, la clé, WSL2 ; préparer l'ADR du stockage externe des points de contrôle après votre choix.
- Avant tout mode réel : réévaluer le seuil de fraîcheur de 26 heures.

## Ensuite

Priorité aux preuves concrètes : connexion XM en démo, collecte, AI Research Lab, Market Intelligence Engine, AI
Trader autonome, interface. Le mode réel reste intégralement verrouillé.
