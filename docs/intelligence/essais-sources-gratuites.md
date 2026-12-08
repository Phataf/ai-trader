# Premiers essais des sources gratuites — préparation

Date : 2026-12-07. Autorisation du propriétaire (Q3) : premiers appels réels aux sources gratuites, **hors CI**, après
vérification des conditions d'utilisation, de la configuration et des limites de requêtes. Aucune offre payante ni
période d'essai à facturation automatique.

**Statut : préparation seulement. Aucun appel réel n'a été fait. Chaque essai est un point d'arrêt.**

## 1. Procédure pour chaque source

1. **Lire les conditions** sur la page officielle, avec la date de lecture et l'URL. Relever les huit droits de
   `LicenceRights`. Tout droit non établi par écrit vaut « non ».
2. **Renseigner le descripteur** (`config/sources/registry.yaml`, à créer depuis l'exemple) :
   - droits, preuve, URL et date ;
   - quotas et intervalle minimal, **plus stricts** que les limites publiées ;
   - statut `CANDIDATE`.
3. **Clé éventuelle.** Le propriétaire la saisit lui-même dans le coffre-fort, sous la référence `secret_ref`. Elle
   n'est jamais demandée dans une conversation.
4. **Écrire l'adaptateur** contre la documentation officielle. Il est testé sur des fixtures synthétiques
   (`httpx.MockTransport`), sans réseau en CI.
5. **Essai manuel, sur accord explicite du propriétaire pour chaque source.** Commande dédiée, hors CI, avec un seul
   appel puis un appel incrémental. Le compte rendu porte sur :
   - le nombre de contenus et leur latence apparente ;
   - le respect des quotas ;
   - les révisions observées.
6. **Passage `ACTIVE`** sur décision du propriétaire seulement.

## 2. Sources prévues, dans l'ordre

| Ordre | Source | Clé | Limites publiées (à vérifier) | Conditions à lire | Particularité |
| --- | --- | --- | --- | --- | --- |
| 1 | CFTC COT | Non | Portail public | cftc.gov | Calendrier de publication : passage annoncé à deux publications par semaine, à vérifier |
| 2 | FRED / ALFRED | Oui, gratuite | À relever | `fred.stlouisfed.org/docs/api/terms_of_use.html` | Millésimes (`realtime_start`, `realtime_end`) : disponibilité prouvée, base `OFFICIAL_VINTAGE` |
| 3 | DBnomics | Non | À relever | `db.nomics.world` et conditions de chaque producteur | Les droits sont ceux du producteur d'origine |
| 4 | SEC EDGAR | Non | 10 requêtes par seconde au plus | `sec.gov/os/accessing-edgar-data` | `User-Agent` obligatoire avec un nom et un contact. **Le propriétaire fournit le contact**, une donnée personnelle qui n'entre jamais dans le dépôt : elle est lue depuis la configuration locale |
| 5 | RSS des banques centrales (Fed, BCE, BoE, BoJ) | Non | Raisonnables, intervalle de 15 min au moins | Mentions légales de chaque site | Communiqués : `OFFICIAL`, `untrusted` comme tout contenu |
| 6 | Myfxbook | Identifiants du compte | Session liée à l'adresse IP | `myfxbook.com/terms`, à lire en entier | API annoncée pour les données personnelles ; calendrier et RSS « non commerciaux ». **Un droit d'usage automatisé non établi vaut refus** |

Le calendrier MetaTrader 5 vient par le gardien MQL5 (chantier 1). Ses retards seront mesurés en démo, sur le compte A.

## 3. Ce qui reste interdit

- Moissonnage, contournement de limite, de CAPTCHA ou d'authentification (règle 9).
- Tout appel en CI.
- Toute offre payante, tout essai qui demande un moyen de paiement.
- Toute transmission à un modèle d'IA sans le droit `ai_transmission` établi. Le gestionnaire filtre avant la
  passerelle.
