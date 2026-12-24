## [Non publié] — 2026-12-22, dernier compte du terminal vérifié avant le rattachement

- Le mode observation refuse, avant tout appel à MetaTrader 5, un terminal dont le dernier compte n'est pas le compte
  déclaré (`LAST_ACCOUNT_MISMATCH`), ou dont le fichier de réglages ne permet pas de le dire
  (`LAST_ACCOUNT_UNREADABLE`). Vaut pour A, B, C, D12 et HISTO-XM. Aucune valeur lue n'est affichée ni journalisée.
- Un seul fichier est lu, `Config\common.ini` du terminal désigné. Sa forme est une hypothèse à constater sur A
  (H-LAST-ACCOUNT-KEY, H-LAST-ACCOUNT-WRITE). Les contrôles du compte après le rattachement ne changent pas.
