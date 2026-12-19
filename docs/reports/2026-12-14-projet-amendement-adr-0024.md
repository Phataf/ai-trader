# Projet d'amendement de l'ADR 0024 : une part des requêtes réservée aux sorties

Statut : **texte seul, chantier 1, 2026-12-14, à approuver par le propriétaire.** Rien n'est branché, aucune configuration
n'est modifiée. Le propriétaire en a accepté le principe le 2026-12-14 (6 requêtes de trading sur 9, 81 lectures). Il
complète `2026-12-13-projet-partage-quota-fermeture.md`.

## Ce que l'amendement ajoute

Les plafonds de l'ADR 0024 ne changent pas : 19 requêtes de trading et 199 lectures d'information par minute et par compte,
60 et 600 pour le système. **Aucun n'est relevé.** Sous ces plafonds, le connecteur garde une part que les entrées et les
lectures ordinaires ne peuvent pas prendre.

| Par compte, sur toute période de 60 s | Total du connecteur | Réservé aux sorties | Demandes ordinaires |
| --- | --- | --- | --- |
| Requêtes de trading | 9 | 6 | **3 au plus** |
| Lectures d'information | 199 | 81 | 118 au plus |
| Rafale de lectures | 3 | 2 | 1 à la fois |

- Une sortie garde accès au **total** : 9 requêtes de trading si aucune entrée n'est partie, 6 au moins sinon.
- La part ordinaire n'augmente jamais, même quand la réserve est inutilisée.
- 81 = 9 sorties × 9 lectures, le nombre de lectures qu'une sortie demande aujourd'hui.
- Pour les trois comptes ensemble : 9 entrées par minute au plus.

**Condition préalable.** Le total de 9 suppose les deux parts fixes, 9 pour le gardien et 9 pour le connecteur. Elles ne
sont pas encore écrites : aujourd'hui le connecteur a droit aux 19. Les deux changements vont ensemble, ou aucun.

## Qui a droit à la réserve

| Demande | Part |
| --- | --- |
| Fermer ou réduire une position, annuler un ordre en attente, arrêt d'urgence, et les lectures que cela exige | Sortie |
| Ouvrir une position, poser un ordre en attente | Ordinaire |
| Resserrer un stop | Ordinaire (proposé) |
| Toute demande qui ne dit pas ce qu'elle est | Ordinaire |

**Pourquoi un resserrement de stop serait ordinaire** : avec un stop suiveur, une seule position peut en demander six par
minute et vider la réserve. S'il est retardé, le stop déjà posé chez le courtier reste en place. Le prix à payer :
resserrements et entrées se partagent les trois mêmes requêtes.

C'est le contrôle qui déclare une sortie, d'après la commande signée. Ni une stratégie ni l'agent ne le peuvent.

## Ce que cela ne garantit pas

**Ce n'est pas une garantie de six fermetures par minute.** La réserve empêche seulement nos propres entrées et lectures de
prendre la place des sorties. Une sortie peut encore attendre ou échouer :

- un refus du courtier consomme une requête, et une nouvelle tentative en consomme une autre ;
- une fermeture partielle demande plusieurs requêtes ;
- la rafale de trading est de 1, donc rien ne peut y être réservé : si une entrée vient de partir, la sortie attend jusqu'à
  6 secondes environ (0,18 requête par seconde) ;
- après un redémarrage, les compteurs repartent vides et la première sortie attend ;
- base en panne : le connecteur n'envoie plus rien, sorties comprises. Restent les stops du courtier et la main du
  propriétaire dans le terminal. Le gardien n'a jamais été chargé ;
- marché fermé, terminal déconnecté ou courtier lent : aucun quota n'y change rien ;
- les demandes faites à la main dans le terminal ne sont comptées par personne.

Les durées déjà données (36 s pour dix fermetures) viennent d'un modèle avec les anciennes limites de trading. Avec 9 par
minute, dix fermetures dépassent la minute. Rien n'est mesuré sur XM.

## Texte proposé pour l'ADR 0024

> **Amendement (date de l'accord).** Sous les plafonds existants, inchangés, une part des requêtes du connecteur est
> réservée aux sorties : fermeture, réduction, annulation d'un ordre en attente et arrêt d'urgence, avec leurs lectures. Par
> compte et sur toute période de 60 secondes, les demandes ordinaires s'arrêtent à 3 requêtes de trading sur les 9 du
> connecteur, et à 118 lectures d'information sur 199. Une demande est ordinaire si elle ne déclare rien ; un resserrement
> de stop est ordinaire. La configuration refuse une réserve nulle, ou égale au total. La réserve est tenue par le budget
> partagé en base ; si un plafond y manque, la demande ordinaire est refusée. Elle protège les sorties de nos propres
> requêtes. Elle ne garantit ni un nombre de fermetures par minute, ni un délai.

## Avant tout branchement

1. Accord du propriétaire sur ce texte et sur les deux parts fixes.
2. Contrat `RateLimitPolicy` : il refuse tout champ inconnu, donc la réserve y demande une nouvelle version, les schémas et
   les types de l'interface. Numéro de version choisi par la coordination.
3. Base : deux plafonds de plus par compte, dans la table existante. Je n'attends pas de migration ; c'est à confirmer dans
   un créneau.
4. Code des requêtes de trading et marquage des sorties, revus à part. Seule la réserve des lectures est écrite
   (`99ad07d`), branchée nulle part.
5. Preuves sur PostgreSQL, dans un créneau :
   - entrées et sorties lancées en même temps par plusieurs processus, sur trois comptes ;
   - jamais plus de 3 demandes ordinaires, de 9 par connecteur, de 19 par compte ni de 60 au total sur 60 s glissantes ;
   - les 6 restent libres après 3 entrées ; plafond absent ; arrêt et redémarrage au milieu.

## Question au propriétaire

Approuvez-vous ce texte, y compris le resserrement d'un stop compté parmi les demandes ordinaires ?
