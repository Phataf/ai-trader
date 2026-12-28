# ADR 0049 — amendement 3

**Statut.** Approuvé par le propriétaire le 2026-12-26, texte approuvé SHA-256
`88eab275fbefb67e07f136baa5adb33f1599e4489d12bd862b4d2e9f6dff8b12`. Il prévaut sur l'ADR 0049 et sur les
amendements 1 et 2 pour les points ci-dessous.
La phrase sur la migration a été corrigée le 2026-12-27, avec l'approbation du propriétaire.

## 1. Point d'envoi et quota du courtier

Au point 5 de la décision, la puce du refus qui fait foi devient :

   - **Le refus qui fait foi est au point d'envoi**, dans la passerelle. Il se fait dans la même transaction que
     l'inscription « envoyée » : si la règle du point 4 refuse, rien n'est inscrit ni envoyé. La place du quota du
     courtier, réservée avant, à la préparation, n'est pas rendue. La réserve des fermetures n'est pas touchée.

## 2. Étiquette des commandes

Au point 3 de la décision, la puce de l'inscription et de l'étiquette devient :

   - À l'inscription, chaque commande reçoit l'étiquette (`campaign_id`, `phase_id`, SHA-256 de l'enveloppe du plan),
     dans une table liée au journal, en ajout seul.
     Le compte se fait **par étiquette**, jamais par fenêtre de temps : il ne dépend ni des horloges ni du
     chevauchement de deux versions.
     Une entrée dont l'étiquette ne s'écrit pas ne part pas. Une fermeture part quand même. Tant qu'elle n'a pas
     d'étiquette, elle compte dans la phase en vigueur au moment où l'on compte, et dans sa campagne : une phase
     suivante peut donc la compter aussi, jamais l'oublier.

Dans « Conséquences », la première ligne de la puce de la migration devient, ses sous-puces inchangées :

- **Une migration, certaine** : la table des étiquettes des commandes, la table où le contrôle prépare chaque
  étiquette (avant le départ d'une entrée, après celui d'une fermeture), et la table de `PHASE_CEILING`.

## 3. Budget de perte atteint

Au point 3 de la décision, après « Le budget atteint pose `PHASE_CEILING`. Les sorties restent libres. », s'ajoute :

     - **Atteint** : dès que la perte nette réalisée, suivie mouvement par mouvement, l'a touché à un moment, ou que
       la perte du moment (réalisé plus perte au stop de la position ouverte) le touche. Les mouvements sont suivis
       deux fois, dans l'ordre du registre et dans l'ordre des heures de transaction du courtier (à heure égale, la
       perte d'abord) : il suffit que l'un des deux touche le budget. Dépôts, retraits et réserve n'y comptent pas. Un
       gain ultérieur ne rouvre pas les entrées. Un mouvement réunit les écritures d'une même transaction du courtier,
       corrections à part. Une correction compte à sa place dans le registre, et après les transactions dans le suivi
       par heure : elle peut ajouter un arrêt, jamais en lever un. La même règle vaut pour le budget de la campagne.
     - **Limites écrites** : un arrêt décidé mais pas encore écrit quand le programme s'arrête est oublié (1) si le
       budget n'était touché qu'avec le stop d'une position qui s'est ensuite fermée mieux ; (2) si une ouverture
       d'issue inconnue faisait atteindre un plafond d'ouvertures ou d'ordres de recette, puis est prouvée non
       exécutée (le plafond n'est pas dépassé). (3) Une perte pas encore lue ne compte pas encore : une entrée peut
       passer avant sa lecture. (4) Suivre deux ordres peut arrêter une phase pour un niveau de perte qui n'a jamais
       existé (gain lu en retard, deux mouvements à la même heure). L'heure de transaction est celle du serveur du
       courtier, convertie ; si son décalage est faux entre deux transactions rapprochées, leur ordre par heure peut
       l'être. Un arrêt de trop sur la campagne tient jusqu'à sa date de fin.
