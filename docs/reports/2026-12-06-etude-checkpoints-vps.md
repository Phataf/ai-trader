# Étude : stockage externe des points de contrôle pour le VPS H24

Date : 2026-12-06. Statut : **étude, aucune décision prise, aucun service souscrit**. Toute souscription, même
gratuite, attend l'accord du propriétaire. Référence : ADR 0033, `docs/runbook/points-de-controle.md`.

## 1. Rappel du besoin

Sur le poste de développement, le propriétaire a validé une clé USB ou un support externe indépendant comme dépôt
`--offsite-sink`. Sur le VPS, aucune intervention manuelle quotidienne n'est possible : il faut un dépôt **automatisé,
indépendant du VPS** qui assure :

| Exigence | Traduction technique |
| --- | --- |
| Chiffrement | Chiffrement côté client avant l'envoi (le fournisseur ne voit que des blocs chiffrés) et chiffrement au repos du fournisseur |
| Versionnement et conservation des anciens points | Versionnement d'objets activé ; aucun écrasement ; conservation minimale de 400 jours |
| Protection contre la modification et la suppression | Verrou d'objet en **mode conformité** (WORM) : personne, pas même le compte racine, ne supprime ni ne raccourcit la conservation |
| Vérification de la fraîcheur | Contrôle, hors du VPS, que le dernier point a moins de 26 heures (seuil actuel, à réévaluer avant le réel) ; alerte s'il manque |
| Récupération après incident | Clé de lecture et procédure détenues par le propriétaire, hors du VPS ; essai de restauration trimestriel |
| Séparation stockage principal / preuves | Sauvegardes de la base (lourdes) et points de contrôle (légers) dans **deux emplacements distincts**, de préférence chez deux fournisseurs, avec des clés d'accès distinctes |

Modèle de menace retenu : le VPS est compromis (attaquant avec les droits du service). Il ne doit pas pouvoir effacer,
modifier ou remplacer les anciens points de contrôle, ni masquer l'absence de nouveaux points.

## 2. Options étudiées

| Option | Immuabilité | Coût indicatif (à vérifier) | Atouts | Limites |
| --- | --- | --- | --- | --- |
| **A. Backblaze B2 avec Object Lock** (API S3) | Mode conformité : aucune suppression ni écrasement, même par le compte racine, pendant la conservation | Offre gratuite de quelques Go annoncée par le fournisseur (montant à vérifier) ; les points de contrôle pèsent quelques Mo par an | Clés d'application à droits fins (écriture sans `deleteFiles`), versionnement, compatible `rclone` et `restic` | Fournisseur américain ; compte à créer par le propriétaire |
| B. AWS S3 avec Object Lock | Mode conformité, mêmes garanties | Gratuit ou presque à ce volume ; facturation à surveiller | Référence du marché, IAM très fin | Console et IAM complexes ; risque de coûts annexes |
| C. Cloudflare R2 avec verrous de compartiment | Règles de conservation par compartiment ou préfixe | Offre gratuite de 10 Go-mois de stockage standard | Simple, sans frais de sortie | Les règles de verrou sont administrables par le compte : un compte compromis peut les retirer. Garantie plus faible que le mode conformité |
| D. Azure Blob, stockage immuable | Politique de rétention verrouillée | Faible à ce volume | Équivalent au mode conformité une fois verrouillé | Complexité |
| E. Serveur `restic` en mode ajout seul sur une autre machine | Ajout seul côté serveur | Coût d'une seconde machine | Contrôle total | Une seconde machine à maintenir et à sécuriser |
| F. Second dépôt GitHub privé, ensemble de règles sans suppression | Contournable par l'administrateur du dépôt | Gratuit | Déjà en place | Pas une immuabilité : témoin d'appoint seulement |
| G. Horodatage public de l'empreinte (OpenTimestamps ou RFC 3161) | L'empreinte est ancrée dans un registre public ; impossible de l'antidater | Gratuit | Prouve qu'un point existait à une date, indépendamment de tout fournisseur | Ne conserve pas le contenu ; ne remplace pas un stockage |
| H. Rapport quotidien au propriétaire (Telegram, courriel) | Copie hors de portée du VPS | Gratuit | Déjà prévu au jalon 1.9 | Conservation manuelle ; pas un dépôt vérifiable automatiquement |

## 3. Recommandation (à décider par le propriétaire)

Architecture à trois couches indépendantes :

1. **Dépôt de référence : stockage objet en mode conformité** (option A, ou B à défaut).
   - Compartiment dédié aux points de contrôle, versionnement et Object Lock en mode **conformité**. Conservation
     par défaut de 400 jours, après un essai de 1 jour sur un compartiment de test.
   - Chiffrement côté client avant l'envoi (`age` ou chiffrement de `restic`/`rclone crypt`) avec une clé publique
     de chiffrement : le VPS chiffre sans pouvoir déchiffrer. La clé privée de déchiffrement reste chez le
     propriétaire, hors ligne, comme la clé `owner-2026`.
   - Le VPS reçoit une clé d'application **en écriture seule** (`writeFiles`, sans `deleteFiles` ni
     `bypassGovernance`), limitée à ce compartiment et rangée dans le coffre-fort du compte de service.
   - Les points de contrôle restent signés par la clé de points de contrôle (ADR 0033) : le stockage protège contre la
     suppression, la signature contre la falsification.
2. **Sauvegardes de la base dans un autre compartiment**, avec une autre clé, et si possible chez un autre
   fournisseur : un incident sur l'un ne touche pas l'autre.
3. **Témoins de fraîcheur indépendants du VPS** :
   - empreinte de chaque point de contrôle horodatée publiquement (option G) et jointe au rapport quotidien (option
     H) ;
   - contrôle quotidien **depuis le poste du propriétaire** (tâche planifiée, clé en lecture seule distincte) :
     dernier objet de moins de 26 heures, signature valide, chaîne sans recul ; alerte sinon ;
   - en complément, un service de « veille par absence » (le VPS signale chaque dépôt réussi ; l'absence de signal
     pendant 26 heures déclenche une alerte) : à choisir parmi des offres gratuites, sur accord.

Récupération : depuis un poste sain, télécharger le dernier point et la dernière sauvegarde avec les clés du
propriétaire, déchiffrer, `traderia db verify` contre le point de contrôle, puis reprendre (runbook §7, à compléter au
jalon 1.10).

## 4. Suite proposée

1. Le propriétaire choisit le fournisseur (A recommandé) et crée lui-même le compte ; aucun moyen de paiement n'est
   requis pour l'essai si l'offre gratuite suffit, à vérifier sur la page officielle.
2. Jalon 1.10 (chantier 1) : sous-commande de publication vers un dépôt S3 en ajout seul (`--offsite-sink s3://…`),
   tests contre un faux stockage local, essai de conservation de 1 jour, contrôle de fraîcheur depuis le poste.
3. Avant tout mode réel : réévaluer le seuil de 26 heures (par exemple point de contrôle à chaque événement critique
   et toutes les heures) et la durée de conservation.
4. Une ADR consignera le choix une fois l'essai réussi.

## Sources consultées

- Backblaze, Object Lock : https://www.backblaze.com/docs/cloud-storage-object-lock
- Backblaze, capacités des clés d'application : https://backblaze.com/docs/cloud-storage-application-key-capabilities
- Cloudflare R2, verrous de compartiment : https://developers.cloudflare.com/changelog/2025-03-06-r2-bucket-locks
- Cloudflare R2, tarifs : https://developers.cloudflare.com/r2/pricing
