# Exécution simulée de bout en bout (SIMULATED)

Exécution simulée dans les bancs de test. Ce n'est ni une mesure XM, ni une qualification d'une stratégie, ni un service en marche.

Trace complète : `trace.jsonl`, 201 lignes. Refaite et comparée à chaque passage des tests.

## Ce que le banc remplace

| Fait | Remplacé par |
| --- | --- |
| statut de la stratégie | statut fourni par le banc, aucune admission : aucune stratégie n'est admise en démo |
| horizon enregistré | « intrajournalier », fourni par le banc : aucun registre n'est lu |
| mandat | un mandat de test, jamais signé par le propriétaire ; son empreinte est fictive |
| clé de signature des commandes | une clé de test des bancs, sans usage ailleurs |
| intégrité | « nouvelle prise de risque permise » à chaque lecture : aucune vérification n'est faite |
| calendrier | un seul événement fictif, toujours six heures plus tard |
| mesures de coût et de spread | des valeurs fixes de test |
| arrêt d'urgence | « aucun », répondu par le banc |
| budget de requêtes | un budget toujours suffisant |
| gardien | des fichiers écrits juste avant chaque lecture : rien ne vient du vrai gardien MQL5 |
| journal des commandes | en mémoire : le journal durable en base n'est pas utilisé ici |
| registre du mandat | en mémoire |
| courtier et prix | FakeBroker et une marche pseudo-aléatoire en EURUSD : aucun prix XM |
| sortie signée | décidée par le scénario, pas par une règle de sortie |
| horloge | avancée par le banc |

## Ce qui est le vrai code

- stratégies de la bibliothèque
- Risk Engine
- Compliance Engine
- signature et vérification des commandes
- contrôle d'entrée EntryGate
- préparation et passerelle (Dispatcher)
- réconciliation

## Bilan

- 288 barres M15 de EURUSD, graine 20261216.
- 25 intentions, 16 entrées signées, 16 ordres transmis au courtier factice.
- Ces ordres : entrées 15, fermetures signées 1. Entrées signées jamais transmises : 1.
- Sorties : 1 par COMMANDE, 6 par OBJECTIF, 8 par STOP.
- Positions ouvertes à la fin : 0.

Règles qui ont refusé une intention :

| Règle | Refus |
| --- | --- |
| compliance.risk_decision | 1 |
| compliance.symbol.stops_level | 7 |
| compliance.symbol.volume | 1 |
| risk.ledger.loss_pause | 1 |

## Une entrée acceptée jusqu'à sa sortie (C-05, fermée par C-06)

| Ligne | Heure | Événement | Détail |
| --- | --- | --- | --- |
| 50 | 2027-01-05T04:15:00Z | etat_commande | etat PENDING, motif signée |
| 51 | 2027-01-05T04:15:00Z | entree_signee | intention I-06, sens BUY, volume 0.03, stop 1.10225, objectif 1.10326 |
| 52 | 2027-01-05T04:15:00Z | etat_commande | etat SENDING, motif appel au terminal |
| 53 | 2027-01-05T04:15:00Z | ordre_transmis | volume 0.03 |
| 54 | 2027-01-05T04:15:00Z | etat_commande | etat FILLED, motif code du courtier 10009 |
| 55 | 2027-01-05T04:15:00Z | transaction | position P-05, sens_position ENTREE, motif COMMANDE, volume 0.03, prix 1.10279, resultat 0 |
| 57 | 2027-01-05T04:30:00Z | fermeture_signee | ferme C-05, position P-05, volume 0.03 |

| Ligne | Heure | Événement | Détail |
| --- | --- | --- | --- |
| 56 | 2027-01-05T04:30:00Z | etat_commande | etat PENDING, motif signée |
| 57 | 2027-01-05T04:30:00Z | fermeture_signee | ferme C-05, position P-05, volume 0.03 |
| 58 | 2027-01-05T04:30:00Z | etat_commande | etat SENDING, motif appel au terminal |
| 59 | 2027-01-05T04:30:00Z | ordre_transmis | volume 0.03 |
| 60 | 2027-01-05T04:30:00Z | etat_commande | etat FILLED, motif code du courtier 10009 |
| 61 | 2027-01-05T04:30:00Z | transaction | position P-05, sens_position SORTIE, motif COMMANDE, volume 0.03, prix 1.10248, resultat -0.93 |

## Une issue inconnue, réconciliée sans renvoi (C-03)

| Ligne | Heure | Événement | Détail |
| --- | --- | --- | --- |
| 25 | 2027-01-04T17:00:00Z | etat_commande | etat PENDING, motif signée |
| 26 | 2027-01-04T17:00:00Z | entree_signee | intention I-03, sens SELL, volume 0.02, stop 1.10349, objectif 1.10197 |
| 27 | 2027-01-04T17:00:00Z | incident | nature réponse perdue, effet le courtier exécute sans répondre |
| 28 | 2027-01-04T17:00:00Z | etat_commande | etat SENDING, motif appel au terminal |
| 29 | 2027-01-04T17:00:00Z | ordre_transmis | volume 0.02 |
| 30 | 2027-01-04T17:00:00Z | etat_commande | etat UNKNOWN, motif réponse perdue après transmission |
| 31 | 2027-01-04T17:00:00Z | transaction | position P-03, sens_position ENTREE, motif COMMANDE, volume 0.02, prix 1.10290, resultat 0 |
| 34 | 2027-01-04T17:15:00Z | reconciliation | trouve FILLED |
| 35 | 2027-01-04T17:15:00Z | etat_commande | etat FILLED, motif réconciliation : FILLED |

## Une entrée signée, arrêtée par le contrôle d'entrée (C-08)

| Ligne | Heure | Événement | Détail |
| --- | --- | --- | --- |
| 75 | 2027-01-05T05:45:00Z | etat_commande | etat PENDING, motif signée |
| 76 | 2027-01-05T05:45:00Z | entree_signee | intention I-08, sens BUY, volume 0.02, stop 1.10116, objectif 1.10292 |
| 77 | 2027-01-05T05:45:00Z | incident | nature gardien muet, effet état du gardien trop ancien |
| 78 | 2027-01-05T05:45:00Z | etat_commande | etat CANCELLED, motif gardien silencieux depuis plus de 10 s (H-GUARD-02) |
