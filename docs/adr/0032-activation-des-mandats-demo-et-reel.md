# ADR 0032 — Activation des mandats : démo immédiate, réel différé

Statut : acceptée, 2026-12-06 (décision du propriétaire à la validation du jalon 1.1).

Précise l'ADR 0023 (délai de 24 heures) et l'ADR 0008.

## Contexte

Au jalon 1.1, le registre anti-rejeu appliquait le délai de 24 heures à toute version qui n'était pas un pur
resserrement, y compris la première version d'un mandat de démo. Ce délai protège le capital réel contre une hausse
de risque précipitée ou forcée. En démo, il ne protège rien et retarde les expériences.

## Décision

1. **Démo.** Un mandat de démo, première version comprise, prend effet **dès sa réception** par le service, au plus
   tôt à son `valid_from`. Il faut d'abord que sa signature, sa forme canonique, sa conformité (comptes `xm-demo-*`
   seulement) et sa période de validité soient vérifiées. Les nouvelles versions et les nouveaux mandats
   expérimentaux prennent effet sans délai artificiel.
2. **Contrôles inchangés en démo.** Les règles anti-rejeu restent obligatoires : enveloppe déjà vue, version ancienne,
   déjà enregistrée ou qui saute une version, recul d'horloge. Le Risk Engine, le Compliance Engine et le budget de
   perte de chaque expérience s'appliquent comme avant.
3. **Réel.**
   - La première version d'un mandat réel et toute hausse de risque prennent effet 24 heures après leur réception
     (`mandate_increase_delay_hours`, plancher de 24 heures), comptées sur l'horloge du service.
   - Un pur resserrement de la version en vigueur **et** de la dernière version enregistrée prend effet
     immédiatement.
   - Le budget global de perte suit les mêmes règles : une baisse est immédiate, une hausse attend 24 heures.
   - L'arrêt d'urgence ne passe pas par les mandats et prend effet immédiatement (ADR 0006 et 0028).
4. **Aucun contournement par changement de mode, de mandat ou de compte.**
   - Un mandat ne change jamais de mode d'une version à l'autre : le registre refuse la version.
   - Un mandat de démo ne vise que des comptes `xm-demo-*`.
   - Un mandat réel nouveau est une première version réelle, donc soumise au délai.
   - Tout document réel reste refusé tant que le réel est verrouillé (ADR 0026), avant même le registre.
5. Le mode réel reste intégralement verrouillé.

## Conséquences

- `traderia.control.registry.activation` est une règle pure : elle est testée sur des mandats réels construits comme
  objets de contrat, jamais signés ni enregistrés, sans toucher au verrou du réel. Les chemins enregistrés sont
  testés en démo (prise d'effet immédiate) et sur le budget global (délai).
- Le runbook de la CLI indique qu'un mandat de démo s'active à l'enregistrement.

## Alternatives écartées

- **Délai de 24 heures partout** : sans bénéfice en démo, il retarde chaque expérience d'un jour.
- **Aucun délai, même en réel** : il supprimerait la protection contre une hausse de risque précipitée ou forcée.
