# Projet — Preuve d'audit : aucune ouverture sans audit, aucun refus sans trace (version 5)

Statut : **Approuvé le 2026-12-22**, pour la CI et DEV-SIM seulement. Remplace la fiche de migration version 3, dont
l'accord de principe date du même jour (« 3.1 : migration de la preuve d'audit en CI et DEV-SIM uniquement »), et la
version 4, jamais présentée. Réponse à la question du texte : une intention perdue rouvre le compte une fois sa perte
inscrite et comptée.

Décisions appliquées, mot pour mot :
- 2026-12-21 : « En cas d'échec d'audit d'une ouverture, celle-ci doit rester durablement bloquée, y compris après
  redémarrage. »
- 2026-12-22 : « Ne pas présenter des refus non enregistrés comme une absence de refus. Conserver le compteur des refus
  non enregistrés et traiter la preuve d'audit avant le trading XM. »

## Ce qui change depuis la version 3

La version 3 ne couvrait que les ouvertures. Celle-ci couvre **chaque intention d'entrée**, avec une seule table au lieu
d'une table par cas. L'événement `order_command.issued`, que la version 3 attendait, est maintenant sur `main`.

## Pourquoi

Aujourd'hui, une intention d'entrée peut finir de trois façons, et chacune peut disparaître sans trace durable :

| Fin de l'intention | Ce qui reste en base | Ce qui peut manquer |
| --- | --- | --- |
| Ouverture signée | la commande, puis l'événement d'audit, en deux transactions | l'audit : l'ouverture n'est pas remise dans ce processus, mais rien en base ne la retient |
| Refus d'une règle | l'événement `order_command.refused`, puis les deux décisions, au mieux | l'un, l'autre ou les deux : seul un journal technique le dit |
| **Non jugée** (lecture manquante, mandat absent, erreur) | **rien** | tout : `runtime/entry_sending.py` acquitte le message ; il reste une ligne de journal et un compteur en mémoire |

## La règle

1. **Une intention d'entrée a une issue en base, avec la preuve de son audit.** Une seule, qui ne change jamais.
2. **Une ouverture ne part que si sa propre issue est en base.** L'absence de preuve bloque, quelle qu'en soit la cause.
3. **Aucune ouverture du compte ne part tant qu'une autre intention du compte est échue sans issue ni commande.**

Les sorties ne lisent aucune de ces règles.

La règle est inversée exprès : écrire « bloqué » au moment d'une panne ne suffit pas, car la même panne empêche souvent
cette écriture. Ici, c'est l'absence de trace qui bloque.

### Les quatre issues

| Issue | Sens | Événement d'audit exigé | Ce que la base exige en plus |
| --- | --- | --- | --- |
| `ISSUED` | ouverture signée et auditée | `order_command.issued` | la commande est celle de l'intention, et l'événement la nomme |
| `REFUSED` | refusée | `order_command.refused` | aucune commande pour cette intention ; pour un refus à l'assemblage, **les deux décisions nommées sont en base** |
| `NOT_JUDGED` | le service n'a pas pu juger | `entry_intent.not_judged` | aucune commande pour cette intention |
| `LOST` | échue sans issue prouvée | `entry_intent.lost` | aucune commande pour cette intention ; intention échue, à l'heure de la base aussi |

**`LOST` ne dit pas pourquoi.** L'intention a pu être refusée, non jugée ou jamais lue : la trace manque, et l'issue le
dit. Elle **compte comme un refus non enregistré**, à l'écran et dans les rapports.

## La migration

| Point | Valeur |
| --- | --- |
| Environnement | **CI et DEV-SIM seulement.** La base du propriétaire (révision 0016) n'est jamais touchée |
| Numéro et `down_revision` | donnés à l'arrivée, après l'essai ; une seule tête |
| Données existantes | aucune ligne modifiée ni supprimée ; un index est ajouté sur `tia.trade_intents` |
| Retour en arrière | possible tant que la table est vide ; refusé ensuite ; il remet le corps exact de la fonction précédente |
| Le MVP l'attend-il ? | **Non.** Elle est nécessaire avant toute ouverture sur un compte XM |

### Une table en ajout seul

```sql
CREATE TABLE tia.entry_outcomes (
    intent_id    uuid PRIMARY KEY REFERENCES tia.trade_intents (intent_id),
    account_ref  text NOT NULL CHECK (length(account_ref) BETWEEN 1 AND 40),
    outcome      text NOT NULL CHECK (outcome IN ('ISSUED', 'REFUSED', 'NOT_JUDGED', 'LOST')),
    command_id   uuid UNIQUE REFERENCES tia.order_commands (command_id),
    audit_stream text NOT NULL,
    audit_seq    bigint NOT NULL,
    audit_hash   char(64) NOT NULL CHECK (audit_hash ~ '^[0-9a-f]{64}$'),
    recorded_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (audit_stream, audit_seq),
    FOREIGN KEY (audit_stream, audit_seq) REFERENCES tia.audit_events (stream, seq),
    CHECK ((outcome = 'ISSUED') = (command_id IS NOT NULL))
);
CREATE INDEX trade_intents_account_expiry ON tia.trade_intents (account_ref, expires_at);
```

### Une seule voie d'écriture

`tia.record_entry_outcome(intention, issue, commande, chaîne, rang, empreinte)`, `SECURITY DEFINER`, pour `tia_control`
seul. Elle refuse, avec un code propre, si l'un de ces points est faux :

- la chaîne est `services.audit`, et l'événement existe à ce rang avec cette empreinte ;
- l'événement parle de cette intention et de ce compte ;
- son action et les exigences de l'issue sont celles du tableau des quatre issues.

La même issue réécrite ne fait rien. **Une issue ne change jamais** : une intention refusée, non jugée ou perdue ne peut
pas devenir une ouverture, même rejugée après un redémarrage. Une commande signée ne peut pas être inscrite comme refus.

### Deux conditions de plus dans `tia.move_command`

Pour une commande d'entrée qui passe à `SENDING`, après la reconnaissance d'un passage déjà écrit :

```sql
IF entry_leaves AND NOT EXISTS (
        SELECT 1 FROM tia.entry_outcomes AS x WHERE x.command_id = p_command_id) THEN
    -- refus OPENING_NOT_AUDITED
END IF;
IF entry_leaves AND EXISTS (
        SELECT 1 FROM tia.trade_intents AS i
        WHERE i.account_ref = wanted.account_ref AND i.expires_at <= p_noted_at
            AND NOT EXISTS (SELECT 1 FROM tia.entry_outcomes AS x WHERE x.intent_id = i.intent_id)
            AND NOT EXISTS (SELECT 1 FROM tia.order_commands AS o WHERE o.intent_id = i.intent_id)) THEN
    -- refus INTENT_WITHOUT_OUTCOME
END IF;
```

Une intention qui a une commande est laissée au journal des commandes : une commande échue sans suite écrite rend déjà
le compte incertain (`JOURNAL_UNCERTAIN`), jusqu'à ce que le balayage écrive `EXPIRED`.

## Côté Python

1. **Avant de juger**, le service regarde si l'intention a déjà une commande ou une issue. Si oui, son message est
   acquitté : elle n'est pas rejugée, et aucun refus « déjà servie » n'est écrit à l'audit.
2. Sinon, il juge, écrit l'audit, puis l'issue. Une intention non jugée écrit `entry_intent.not_judged`, avec le code et
   la cause, sans texte libre.
3. **Refus et non jugée** : le message n'est acquitté qu'après l'écriture de l'issue. Si elle échoue, le service retient
   les entrées du compte tout de suite et réessaie cette seule écriture, avec le même jugement.
4. **Ouverture dont l'audit ou l'issue échoue** : le message est acquitté tout de suite, comme aujourd'hui ; rien n'est
   réessayé. La commande reste sans issue, ne part pas, puis expire. Si le message revient, le point 1 l'acquitte.
5. **Décisions qui ne parlent pas de cette intention**, ou compte qui n'est pas celui du service : leurs décisions ne
   peuvent pas être enregistrées. L'issue est `NOT_JUDGED`, avec un code propre à ce défaut.
6. **Intention absente de la base** : elle n'a ni issue, ni effet sur la règle 3. Son refus reste à l'audit.
7. **Balayage des intentions perdues**, au démarrage puis régulièrement : une intention échue, sans commande et sans
   issue, reçoit l'événement `entry_intent.lost`, puis l'issue `LOST`. Tant que cette écriture échoue, le compte reste
   bloqué.
8. **Au démarrage**, le service retient les entrées tant qu'une intention créée avant lui, sans commande, n'a pas son
   issue. Elle est jugée si elle est encore valable, sinon balayée.

Le balayage est nécessaire en usage normal : la file abandonne un message après cinq essais, soit une trentaine de
secondes. Une panne un peu plus longue, ou un message devenu illisible, bloquerait sinon le compte pour toujours.

**Le compteur des refus non enregistrés reste.** Il garde sa formule et y ajoute les intentions `LOST`. L'écran qui le
lit change donc en même temps que la migration.

## Ce que le propriétaire décide

**Une intention perdue bloque-t-elle le compte pour toujours, ou jusqu'à ce que sa perte soit inscrite ?**

- **Proposé : jusqu'à ce que sa perte soit inscrite et auditée.** Rien n'est parti chez le courtier pour cette
  intention, et la perte reste comptée et visible. Risque : le motif d'un refus peut être perdu, jamais le fait.
- Autre choix : bloquer sans fin. Une panne de trente secondes suffirait à arrêter un compte pour de bon.

Une ouverture non auditée n'est pas concernée : elle a une commande, et ne part jamais.

## Tests, écrits avant le code

- Sans PostgreSQL :
  - audit en échec, issue en échec, mort du processus entre chaque écriture ;
  - refus ou non jugée : jamais acquitté avant l'issue ; ouverture : acquittée tout de suite, jamais réessayée ;
  - message d'une ouverture non auditée qui revient : aucun jugement, aucun refus à l'audit, aucune issue ;
  - décisions d'une autre intention, compte inattendu : `NOT_JUDGED` ;
  - démarrage avec une intention encore valable, puis avec une intention échue : entrées retenues jusqu'à l'issue ;
  - message abandonné par la file, message illisible : `LOST`, puis entrées rouvertes ; audit en panne pendant le
    balayage : entrées retenues ;
  - le compteur compte les `LOST` ; aucune donnée libre au journal ; une fermeture part toujours.
- Sur PostgreSQL, en CI :
  - ouverture sans issue refusée, puis refusée encore par une connexion et un processus neufs ;
  - **`REFUSED`, `NOT_JUDGED` ou `LOST` pour une intention qui a une commande : refusé** ;
  - `LOST` avant l'échéance : refusé ;
  - refus sans ses deux décisions : issue refusée, entrées du compte bloquées une fois l'intention échue ;
  - intention non jugée : son issue se relit ; sans elle, entrées bloquées une fois l'intention échue ;
  - une intention échue d'un **autre** compte ne bloque rien ;
  - intention refusée ou perdue, puis rejugée favorablement : aucune commande ne part ;
  - preuve d'une autre intention, d'un autre compte, d'une autre action, d'un autre rang, d'une autre chaîne ou d'une
    fausse empreinte : refusée ;
  - même issue écrite deux fois, par deux processus : une seule ligne ;
  - commande de gestion jamais retenue, dans chacun des cas ;
  - droits effectifs ; montée, descente, tête unique ; montée sur une base qui contient déjà des intentions.
- **Tests existants touchés** : ceux qui envoient une entrée sur PostgreSQL devront d'abord écrire son issue, et ceux
  qui nomment la tête des migrations. Chaque diff sera soumis au propriétaire avant tout commit.

## Limites

- `tia_control` écrit l'audit et l'issue. La règle protège d'une panne, pas d'une fraude de ce rôle.
- Entre un refus non écrit et son échéance (15 minutes au plus en simulation), seul le service retient les entrées. S'il
  meurt dans cet intervalle, le point 8 prend le relais au redémarrage.
- Les anciennes intentions d'un compte, sans issue ni commande, seront inscrites `LOST` au premier démarrage après la
  montée. Une session simulée emploie un compte neuf : aucune n'est concernée.
- L'écran ne montre pas encore les intentions non jugées. C'est une suite à prévoir avec l'interface.

## Ce que ce texte demande

Un accord propre à cette migration, pour la CI et DEV-SIM seulement, et la réponse à la question ci-dessus. Aucun autre
droit.
