# Boucle d'observation périodique du compte A (OBS-CODE, décision K1 voie 1) : point d'entrée.
#
# RIEN NE LANCE CE SCRIPT SANS LA DÉCISION ÉCRITE DU PROPRIÉTAIRE. Mode d'emploi : docs/runbook/observation-periodique.md.
# Il ne lit ni mot de passe, ni coffre, ni fichier de comptes : il passe les chemins au lanceur relu, qui seul les lit.
#
# Commande unique et conforme (console Windows PowerShell 5.1 ordinaire, non élevée, depuis la racine du dépôt) :
#   powershell.exe -NoProfile -File .\ops\windows\observation-loop.ps1 -Dossier 'D:\Observation' `
#       -Accounts 'config\demo\accounts.yaml' -Compliance 'config\compliance.yaml' [-PeriodeMinutes 30]
#
# Fichiers locaux, ignorés par git, jamais écrits par la boucle :
# - config\ops\h-obs-1.local.json : constat H-OBS-1 du propriétaire, exigé dans tous les modes ;
# - config\ops\observation-loop.local.json : levée explicite de la règle D11 pour « traderia api serve », facultative.
# Code de sortie : 0 fin normale (8 heures au plus), 2 refus de démarrer, 3 arrêt définitif.

[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$Dossier,
    [Parameter(Mandatory)]
    [string]$Accounts,
    [Parameter(Mandatory)]
    [string]$Compliance,
    [string]$PeriodeMinutes = '30'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Empreinte SHA-256 du lanceur relu (C36) ; tout autre lanceur refuse le démarrage et arrête la boucle.
$EmpreinteLanceur = '65ab71350a57d9cb9adfdfff825271e0804db267ce008dfde08fd4950850d418'

$Racine = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Import-Module (Join-Path $PSScriptRoot 'observation-loop.psm1') -Force
$resultat = Invoke-ObservationLoop -Dossier $Dossier -Accounts $Accounts -Compliance $Compliance `
    -PeriodeMinutes $PeriodeMinutes -ScriptPath $PSCommandPath -InvocationName $MyInvocation.InvocationName `
    -Racine $Racine -Lanceur (Join-Path $PSScriptRoot 'observation-launch.ps1') -EmpreinteLanceur $EmpreinteLanceur `
    -Reglage (Join-Path $Racine 'config\ops\observation-loop.local.json') `
    -Constat (Join-Path $Racine 'config\ops\h-obs-1.local.json') `
    -ProcessusPropre $PID -ProvenanceAttendue 'XM_DEMO'
exit $resultat.Code
