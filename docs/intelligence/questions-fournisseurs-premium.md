# Questions aux fournisseurs payants (préparées, non envoyées)

Date : 2026-12-07. **Aucun contact sans accord du propriétaire (décision Q5).** Rien n'est souscrit ; aucun essai à
facturation automatique.

Les réponses doivent être **écrites** (courriel ou conditions publiées), datées, et archivées comme preuve des droits
(`LicenceRights.evidence`, `reviewed_on`). Une réponse orale ne vaut rien. Un droit sans réponse écrite vaut « non ».

## 1. Grille commune

### Profil d'usage à décrire au fournisseur

- **Qui.** Un particulier qui négocie son propre capital, sur un compte de démonstration puis, éventuellement, sur un
  petit compte réel. Ni redistribution, ni revente, ni client tiers.
- **Comment.** Un logiciel personnel collecte les données par l'API officielle et les stocke localement. Il les
  normalise et en tire des indicateurs. Il les affiche à son seul propriétaire, et il peut en transmettre des extraits
  à un fournisseur de modèles d'IA (Anthropic, OpenAI ou Google) pour analyse, sans entraînement.

### Questions

1. **Collecte automatisée.** Le plan visé autorise-t-il la collecte par programme, à l'aide de la clé d'API, pour cet
   usage ? Quelles limites s'appliquent (requêtes par minute, par jour, par mois, connexions simultanées) ?
2. **Usage algorithmique et décision de trading.** Les données peuvent-elles alimenter des décisions de trading
   automatisées sur le compte du propriétaire ?
3. **Conservation.** Pendant combien de temps les données peuvent-elles être conservées localement, y compris après
   la résiliation ?
4. **Transformation.** Les données dérivées (indicateurs, résumés, scores) sont-elles libres d'usage pour nous ?
5. **Affichage.** L'affichage au seul titulaire de l'abonnement, dans une interface privée, est-il autorisé ?
6. **Transmission à un fournisseur d'IA.**
   - Peut-on envoyer des extraits (titres, chiffres, texte) à un modèle d'IA tiers pour analyse, dans le cadre d'une
     API sans entraînement ?
   - Faut-il une licence particulière ?
7. **Apprentissage.** L'entraînement d'un modèle sur ces données est-il interdit, ou soumis à une licence ?
8. **Personnel ou commercial.** Notre usage relève-t-il d'un plan « personnel », ou d'un plan « commercial » ou
   « professionnel » ? Sur quel article des conditions repose la réponse ?
9. **Horodatage.**
   - Chaque élément porte-t-il l'heure de publication par la source primaire, et l'heure de diffusion par le
     fournisseur ?
   - Quelle latence typique sépare l'événement de la mise à disposition par l'API ?
10. **Révisions et correctifs.** Comment sont signalés un correctif d'actualité ou une révision de chiffre (nouvel
    identifiant, champ de révision, écrasement) ?
11. **Historique.** Sur quelle profondeur ? Quelle preuve de la date de disponibilité de chaque élément (pas seulement
    de sa date de publication) ?
12. **Facturation.** Prix mensuel exact, taxes comprises. Engagement, préavis de résiliation, renouvellement
    automatique, essai gratuit sans moyen de paiement.
13. **Disponibilité.** Engagement de disponibilité, page d'état, comportement en cas de dépassement de quota (refus,
    facturation de dépassement ?).

## 2. Questions propres à chaque fournisseur

### FinancialJuice (API bêta)

- **Statut de l'API.** La page développeurs est marquée bêta. Les conditions de l'API sont-elles distinctes de
  celles de l'abonnement grand public, décrites comme « usage personnel » ?
- **Contenu du plan Trader** (99 USD par mois, un seul flux) : titres ou calendrier, au choix. Le « squawk » vocal
  est-il exclu ?
- **Mode d'accès.** Requêtes ou flux poussé ? Une seule connexion à la fois ?

### Massive (ex-Polygon), jeux de données Benzinga

- **Prix.** Les 99 USD par mois et par jeu de données valent-ils pour un « individu » qui négocie son propre compte
  avec un programme ?
- **Jeux de données nécessaires.** Lesquels pour les dépêches en temps réel ?
- **Licence.** La licence Benzinga revendue par Massive autorise-t-elle la transmission d'extraits à un modèle d'IA ?

### FMP (Financial Modeling Prep)

- **Calendrier économique.** Est-il inclus dans le plan Starter ? Et les actualités ?
- **Licence.** Le plan Starter, « personnel », couvre-t-il un usage automatisé de trading personnel ? La licence
  d'affichage et de redistribution est-elle nécessaire pour un affichage privé au seul titulaire ?

### Autres, pour mémoire (palier 2)

Alpha Vantage, Marketaux, Tiingo et FXMacroData : même grille commune. Question supplémentaire pour FXMacroData :
comment les révisions sont-elles traitées, et l'horodatage à la seconde est-il celui de la source primaire ?

## 3. Après les réponses

Pour chaque fournisseur :
1. Les réponses sont archivées.
2. Les droits sont renseignés dans son `SourceDescriptor`, au statut `CANDIDATE`.
3. Une fiche de décision est présentée au propriétaire : prix vérifié sur la page officielle, droits, manque comblé
   au palier 0, mesure d'apport prévue sur 40 jours de trading.

La souscription reste la décision du propriétaire, et son plafond d'abonnements est relevé par lui seul.
