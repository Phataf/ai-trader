## [Non publié] — 2026-12-25, image PostgreSQL de la CI prise dans trois dépôts

- CI seulement : quand un dépôt public refuse l'image de la base d'essai (« Data limit exceeded »), un script l'essaie
  dans deux autres. L'empreinte exigée est la même partout. Si aucun ne répond, le contrôle échoue, comme avant.
- Mêmes essais, mêmes noms de contrôles. Aucun secret, aucun compte, aucun code du programme ne change.
