# Valider à la main chaque intention de B : ce que cela demande

Date : 2026-12-14. Statut : **étude en texte, demandée par la coordination. Rien n'est codé ni activé.** Elle ne sert que si Anthropic
confirme qu'une personne doit examiner chaque recommandation (`strategie-anthropic.md`, § 3), ou si le propriétaire choisit cette prudence.

**Inconnu à ce jour :** si le propriétaire peut être lui-même la « personne qualifiée ». Sans réponse, cette solution ne suffit pas à
débloquer B.

## 1. Parcours proposé

| Étape | Qui | Ce qui se passe |
| --- | --- | --- |
| 1 | Moteur | Écrit la décision au journal, puis émet l'intention |
| 2 | Risk et Compliance Engines | Premier contrôle. Un refus s'arrête là : le propriétaire n'est jamais sollicité pour rien |
| 3 | Service de contrôle | Met l'intention en attente et fige la fiche montrée |
| 4 | Propriétaire | Accepte, réduit ou refuse |
| 5 | Risk et Compliance Engines | **Second contrôle complet** sur l'état du moment |
| 6 | Service de contrôle | Signe l'ordre seulement si les deux contrôles et l'accord tiennent |

L'accord humain est une condition **de plus**. Il ne remplace aucun contrôle et ne lève aucun refus.

## 2. Qui voit quoi

| Élément | Propriétaire | Modèle | Risk Engine |
| --- | --- | --- | --- |
| Instrument, sens, stop, objectif, échéance | Oui | Oui | Oui |
| Taille et perte maximale en dollars, coûts | Oui, calculées par le contrôle | **Non** | Oui |
| Faits cités : valeur, source, heure, fiabilité | Oui | Oui | Non |
| Faits manquants, périmés ou contradictoires | Oui, **affichés en premier** | Oui | Non |
| Avis du modèle, incertitudes, nom et version | Oui, marqués « avis d'un modèle » | — | **Non** |
| Ce que dirait la règle sans IA | Oui | Non | Non |
| Texte d'une dépêche | Oui si la source l'autorise ; texte simple, jamais un lien actif | Selon ses droits | Non |
| Décision humaine et son motif | Oui | **Non** | L'accord seul, sans le motif |

## 3. Délai et refus par défaut

- **Cinq minutes au plus** après la décision (hypothèse H-HUMAN-01). C'est l'âge maximal que le moteur admet déjà pour un instantané.
  L'intention vit deux minutes aujourd'hui ; il faudrait l'allonger pour B seul.
- **Silence = refus.** De même si l'écran est fermé, l'horloge douteuse, le service redémarré ou le journal non écrit.
- Une intention expirée n'est **jamais** reproposée. Une nouvelle situation donne une nouvelle décision.
- L'accord tombe si, depuis l'affichage : le prix s'est éloigné de plus de 0,1 R (hypothèse H-HUMAN-02), la taille calculée a augmenté, un
  fait nécessaire est périmé, ou une annonce approche.
- **Réduire** est permis : taille plus petite. Agrandir, éloigner le stop ou changer de sens ne l'est pas. Corriger autrement = refuser.
- Pas d'accord groupé, pas de « toujours accepter », pas d'accord donné d'avance.
- Le stop serveur et les fermetures de sécurité n'attendent jamais personne. Si un modèle propose de gérer une position, cela demande
  aussi un accord ; sinon la règle déterministe s'applique.

## 4. Preuve de l'accord

- L'accord cite l'identifiant de l'intention et l'empreinte de la fiche affichée. Il sert une seule fois.
- Il est donné sur l'interface locale, après identification du propriétaire. Une alerte Telegram peut prévenir, **sans bouton d'accord**.
- Au journal, en ajout seul : fiche, réponse, motif, heure d'affichage et de réponse. Les refus et les silences aussi.
- Ni l'agent ni la passerelle ne peuvent écrire un accord. Seul le contrôle le lit.

## 5. Ce que cela change

| Sujet | Conséquence |
| --- | --- |
| Présence | B ne trade que si le propriétaire est devant l'écran. Sinon il s'abstient |
| Horizons | Scalping exclu. Intrajournalier lent et swing seulement |
| Comparaison | On mesurerait « B plus le propriétaire », pas B. A, B et C ne seraient plus à égalité (ADR 0031). Garder aussi le résultat simulé des refus et des silences, sans jamais le présenter comme réel |
| Accord machinal | À surveiller : part d'accords, temps de réponse. Des fiches pièges seraient trompeuses ; mieux vaut peu d'intentions par jour |
| C | Même procédure, avec une charge plus lourde : le modèle choisit aussi l'idée |

## 6. Travail nécessaire, par accord distinct

1. Réponse d'Anthropic, puis choix du propriétaire.
2. ADR : état « en attente d'accord », document d'accord, effet sur la comparaison A/B/C.
3. Contrat nouveau pour l'accord, et sa table. Aucun contrat figé modifié si possible.
4. Contrôle des commandes : pour B, refuser toute signature sans accord valide.
5. Interface : elle ne fait que lire aujourd'hui ; écrire un accord demande une identification forte.
6. Tests : silence, accord tardif, rejoué, d'une autre intention, fiche modifiée, taille augmentée, redémarrage entre accord et envoi.

**Avis du chantier 3.** Coût élevé pour un usage limité. Attendre la réponse d'Anthropic avant tout code. En attendant, la démo de A et les
essais sur cas fabriqués avancent sans cela.
