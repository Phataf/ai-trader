## [Non publié] — 2026-12-27, service XM : les faits d'une entrée, avant de la prendre

- Une intention reste dans la file pendant que ses faits se lisent, un symbole par passage. Elle est prise quand tout
  est lu, puis jugée dans la même étape. Une base ou un terminal perdus pendant ces lectures ne la font plus perdre.
- L'attente a une fin : 40 secondes, ou moins de 10 secondes de validité restante. L'intention est alors refusée, et le
  journal dit pourquoi (`xm_entry_wait.over`).
- Une intention échue, d'un autre compte ou retenue par une plus ancienne est refusée sous sa vraie cause, sans rien
  lire au terminal. Nouveau code : `INTENT_EXPIRED`.
- Réglages dans `config/ops/xm-entries.yaml`, calculés et pas mesurés. Le service n'emploie toujours que le faux
  courtier. Aucun contrat, schéma ni migration ne change.
