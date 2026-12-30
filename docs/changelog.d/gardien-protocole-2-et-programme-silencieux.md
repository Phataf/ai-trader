### Ajouté

- Avec `on_heartbeat_stale: CLOSE_ALL`, le gardien compte le silence du programme pendant qu'il tourne lui-même, au lieu
  de lire l'âge du battement. Il n'agit que s'il y a une position ou un ordre à fermer, garde son compte quand le marché
  est fermé, et ne tient pas un démarrage, un arrêt ou une pause pour un signe de vie. Alerte, âge publié et contrats
  inchangés. Source seule : ni compilée, ni chargée ; hypothèses H-GUARD-08 et H-GUARD-09 à vérifier en démo.
- Un signe de vie nouveau, mais daté du futur, remet ce compte à zéro et laisse l'alerte ; relu, il ne compte plus.
- `EA_VERSION` 0.4.0 (ADR 0051, point 6) : la 0.3.0, compilée à l'essai, ne porte pas cette règle.
- ADR 0051 : `GuardianStatus`, `Heartbeat`, `GuardianConfig` et `GuardianRules` passent en protocole et version 2
  (`can_close`, `trade_flags`, `guardian_magic`, `lock_seen`, `qualified_ea_version`) ; `Mandate` passe en version 2 et
  `KNOWN_SIGNED_VERSIONS["Mandate"]` devient `{1, 2}`. Le pont nomme le verrou par les deux textes du fichier
  (`named_lock`), le contrôle d'entrée refuse un gardien qui ne peut pas fermer, au numéro magique ou à la version
  inattendus, avec une position sans stop ou un battement vu périmé. Une enveloppe de mandat signée avant ce changement
  n'est plus enregistrée ; un registre déjà écrit se relit. Schémas et types de l'interface régénérés.
- Le journal de l'arrêt d'urgence garde l'origine et l'instant de chaque verrou, tels que lus sur le disque ; le service
  les donne au battement. Le gardien garde en mémoire tout verrou, posé par lui ou par le service, et ne lâche que celui
  qu'un battement a nommé : sans ces textes, aucun arrêt ne se lèverait chez lui. Un programme plus ancien refuse un
  journal qui porte ces lignes (ADR 0051, amendement 1).
- Sur un compte qui n'est pas en mode de couverture, ou dont le mode ne se lit pas, le gardien n'envoie rien et n'écrit
  pas son état : les entrées sont refusées au bout de 10 s, et il ne protège rien. Il l'annonce au terminal dès le premier
  passage, avec un mot pour « pas en couverture » et un autre pour « mode illisible ». Il reprend de lui-même quand la
  couverture est relue (ADR 0051, amendement 2). Hypothèse H-GUARD-10 à vérifier en démo.
