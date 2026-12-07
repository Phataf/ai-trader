# Droits d'usage de l'historique FTMO : fin de la vérification

Date : 2026-12-06. Auteur : session de coordination, à la demande du propriétaire (« Termine la vérification des
droits d'usage, de conservation et d'exploitation »). Ce rapport n'est pas un avis juridique. Il complète la
vérification documentaire du chantier 2 (`docs/lab/donnees.md` § 5, branche `lot2/jalon-2.1`), dont le seul point
ouvert était la lecture des conditions générales de FTMO.

## Source lue

- Page `https://ftmo.com/en/terms-and-conditions/`, entrée « General Terms and Conditions — Global ».
- Document lié : *FTMO Challenge Terms and Conditions*, FTMO s.r.o. (Prague), mis à jour le 1er novembre 2026,
  23 pages (PDF sur `cdn.ftmo.com`). Le document a été lu ; aucune donnée de marché n'a été téléchargée.

## Ce que disent les conditions (résumé, numéros de clause)

| Clause | Contenu |
| --- | --- |
| 5.2 | Les cotations utilisées par FTMO proviennent de ses fournisseurs de liquidité. Elles servent seulement à reproduire les conditions de marché d'un environnement simulé. |
| Définitions, « Content » | Le contenu protégé comprend le site, les services et toutes les données et informations qui les composent. |
| 9.1 | Ce contenu est la propriété de FTMO ou de ses concédants. Le client n'en reçoit qu'une autorisation d'usage personnelle, limitée, non transférable et révocable, pour utiliser les services. |
| 9.3 | Aucun autre droit n'est accordé que ceux expressément prévus. |
| 9.4.3 | Interdiction de faire des copies ou des sauvegardes du contenu. |
| 9.4.5 | Interdiction de reproduire, distribuer ou diffuser le contenu hors des usages permis. |
| 9.4.6 | Interdiction de collecter par des moyens automatisés les informations disponibles par les services. |
| 7.2 | Usage personnel seulement ; aucun accès d'un tiers aux comptes ni aux données qui s'y rapportent. |

## Analyse

1. **Les données du dépôt viennent d'un compte FTMO.** Le dépôt `Gianniskas/mt5-m1-bars-us500-eurusd-xauusd` a été
   produit par un terminal MT5 connecté à FTMO-Server4 : ces données font partie du contenu au sens des conditions.
2. **Leur publication paraît contraire aux conditions qui liaient leur auteur** : copie (9.4.3), extraction
   automatisée (9.4.6), puis diffusion publique (9.4.5) sortent de l'usage personnel autorisé (9.1, 7.2).
3. **Le projet n'est pas client de FTMO** et n'est donc pas lié par ce contrat. Mais il ne peut recevoir aucun droit
   par ce dépôt : l'auteur n'avait pas le droit de concéder ce qu'il a publié. Le dépôt n'a pas de licence de données,
   et son README reconnaît que les données restent la propriété du fournisseur. Les données appartiennent à FTMO ou à
   ses fournisseurs de liquidité (9.1, 5.2).
4. **Usage, conservation, exploitation** :
   - aucune licence ne couvre la conservation d'une copie ;
   - aucune licence ne couvre l'exploitation, même privée ;
   - la redistribution est exclue.
   Le risque pratique d'une copie privée pour la recherche reste peut-être faible, mais il n'est couvert par aucun
   droit.
5. **Valeur scientifique limitée** pour le projet :
   - autre courtier et autre flux de prix ;
   - barres M1 en prix moyens (bid + ask) / 2, sans spread ;
   - heure du serveur à trancher ;
   - seize mois de données.
   Ces données ne seraient de toute façon jamais une mesure XM (`EXTERNAL_HISTORICAL`).

## Conclusion et recommandation

**Les droits d'usage, de conservation et d'exploitation ne sont pas établis, et les conditions de FTMO vont en sens
contraire.** Recommandation de la coordination, soumise à la décision du propriétaire :

- **ne pas télécharger ni importer** l'historique FTMO de ce dépôt, même pour une recherche privée ;
- l'inscrire au catalogue du laboratoire comme source **refusée**, avec ce rapport pour motif ;
- les résultats passés de `research/sim_v2` qui s'appuyaient sur ces données restent des simulations du cadrage,
  étiquetées `EXTERNAL_HISTORICAL`. Aucune copie des données n'est dans le dépôt (empreintes seulement), et ces
  résultats ne sont pas utilisés comme preuve ;
- privilégier les données XM dès que le compte de démo A est accessible (collecte, jalon 1.5), puis des sources
  externes dont la licence couvre explicitement l'usage et la conservation pour la recherche, et les données simulées
  pour la mise au point.

Le laboratoire n'est pas bloqué : adaptateurs, contrôles de qualité et générateur simulé avancent sur données
fictives.
