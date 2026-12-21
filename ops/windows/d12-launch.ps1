# Enveloppe de la lecture unique D12 sur le compte de démo A (module traderia.mt5.d12_launch ; fiche D12 v1.4), sur le
# modèle exact du lanceur D11 (observation-launch.ps1), qu'elle ne modifie pas.
#
# RIEN NE LANCE CE SCRIPT SANS L'ACCORD ÉCRIT DU PROPRIÉTAIRE (une seule exécution, par lui, sur la fiche finale et le
# SHA relu). Il ne lit ni mot de passe, ni coffre ; les fichiers de comptes et de débits sont passés au module, qui
# seul les lit. Il ne prend jamais -TolererApiServe : l'API reste arrêtée pendant D12.
#
# Ce qu'il fait, une seule fois :
# 0. lancement conforme (fiche, § 7 bis) : il lit la ligne de commande de son propre processus ($PID). Seule forme
#    admise, celle du runbook : powershell.exe -NoProfile -File <chemin>\d12-launch.ps1 ... Une ligne illisible, sans
#    ce script, par -Command ou -EncodedCommand, ou un dot-source : refus « lancement non conforme », code 2, avant
#    toute autre lecture et toute écriture ;
# 1. il refuse d'écraser quoi que ce soit : le rapport JSON, son issue et sa sortie d'erreur doivent être absents ;
# 1 bis. période prudentielle (D4-bis) et exclusion mutuelle (§ 7 bis) : refus sans rien démarrer si un autre processus
#    Python du projet tourne (règle de D11, inchangée), si un processus nomme le module de HISTO-XM ou un PowerShell
#    son enveloppe (HISTO_EN_COURS), si un PowerShell nomme la boucle d'observation ou le lanceur d'observation, ou si
#    la ligne d'un autre PowerShell est illisible (OBSERVATION_EN_COURS) ; PowerShell s'entend de powershell.exe,
#    pwsh.exe et powershell_ise.exe ; sinon il attend 60 s, vérifie de nouveau, et refuse de même ; un refus écrit
#    l'issue « refusé » (PID et image seulement) et sort avec le code 2 ;
# 2. il lance le module par « uv run --no-sync », depuis la racine du dépôt, la sortie standard (le rapport JSON) dans
#    -Rapport et la sortie d'erreur (journaux filtrés) à côté ;
# 3. il attend 120 s au plus ;
# 4. au-delà, il arrête SEULEMENT le processus Python du module et ses enfants (enfants du lanceur uv, nés après le
#    lancement), jamais terminal64.exe ni ce qui en descend, jamais le lanceur uv lui-même ;
# 5. il écrit l'issue à côté du JSON (<rapport>.issue.json) : « terminé » avec le code de sortie, ou « interrompu » ;
#    toute issue porte l'attente prudentielle et ses heures ;
# 6. il ne relance rien. Code de sortie du script : 0 terminé, 1 interrompu, 2 refusé.
#
# Commande (console PowerShell ordinaire, non élevée), depuis la racine du dépôt :
#   powershell.exe -NoProfile -File .\ops\windows\d12-launch.ps1 -Accounts 'config\demo\accounts.yaml' `
#       -Compliance 'config\compliance.yaml' -Rapport 'C:\TraderIA-Observation\d12-a.json'

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Accounts,
    [Parameter(Mandatory = $true)]
    [string]$Compliance,
    [Parameter(Mandatory = $true)]
    [string]$Rapport
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$D12WrapperScript = 'd12-launch.ps1'
$D12Module = 'traderia.mt5.d12_launch'
$ObservationLoopScript = 'observation-loop.ps1'
$ObservationLaunchScript = 'observation-launch'
$HistoModule = 'traderia.mt5.histo_launch'
$HistoWrapperScript = 'histo-launch.ps1'
$DelaiSecondes = 120
$AttentePrudentielleSecondes = 60
$ImageTerminal = 'terminal64.exe'

function Get-OwnCommandLine {
    # Ligne de commande de ce processus ; $null si elle ne se lit pas. Jamais écrite.
    $moi = @(Get-CimInstance -ClassName Win32_Process -Filter ('ProcessId = ' + [int]$PID))
    if ($moi.Count -ne 1) { return $null }
    return $moi[0].CommandLine
}

function Test-ConformingLaunch([object]$ligne, [string]$invocation) {
    # Seule forme admise : powershell.exe -NoProfile -File <chemin>\d12-launch.ps1 ... (fiche, § 7 bis).
    if ($invocation -eq '.') { return $false }
    if ($null -eq $ligne -or [string]::IsNullOrWhiteSpace([string]$ligne)) { return $false }
    $forme = '^\s*(?:"[^"]*\\|[^\s"]*\\)?powershell(?:\.exe)?"?\s+-NoProfile\s+-File\s+' +
        '(?:"[^"]*[\\/]|[^\s"]*[\\/])?' + [regex]::Escape($D12WrapperScript) + '"?(?:\s|$)'
    return ([string]$ligne -match ('(?i)' + $forme))
}

if (-not (Test-ConformingLaunch -ligne (Get-OwnCommandLine) -invocation $MyInvocation.InvocationName)) {
    Write-Host 'D12 refusée : lancement non conforme (forme du runbook : powershell.exe -NoProfile -File ...).'
    exit 2
}

$Racine = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

if ([IO.Path]::GetExtension($Rapport) -ne '.json') {
    throw 'Le rapport doit être un fichier .json.'
}
if ($Accounts.Contains('"') -or $Compliance.Contains('"')) {
    throw 'Chemin refusé.'
}
$Issue = [IO.Path]::ChangeExtension($Rapport, '.issue.json')
$Erreurs = [IO.Path]::ChangeExtension($Rapport, '.stderr.txt')
foreach ($fichier in @($Rapport, $Issue, $Erreurs)) {
    if (Test-Path -LiteralPath $fichier) {
        throw "Fichier déjà présent, rien n'est écrasé ni lancé : $fichier"
    }
}

function Write-Issue([System.Collections.IDictionary]$contenu) {
    $texte = ($contenu | ConvertTo-Json -Depth 3)
    [IO.File]::WriteAllText($Issue, $texte + "`r`n", (New-Object Text.UTF8Encoding($false)))
}

function Get-ProjectPythonProcesses {
    # Autres processus Python du projet : ligne de commande qui nomme traderia, ou exécutable sous la racine du dépôt.
    # Un processus Python dont ni la ligne de commande ni l'exécutable ne se lisent compte aussi (prudence).
    $prefixe = $Racine.TrimEnd('\') + '\'
    $trouves = New-Object System.Collections.Generic.List[object]
    foreach ($processus in @(Get-CimInstance -ClassName Win32_Process)) {
        if (-not ($processus.Name -like 'python*.exe' -or $processus.Name -like 'pythonw*.exe')) { continue }
        if ([int]$processus.ProcessId -eq $PID) { continue }
        $illisible = ($null -eq $processus.CommandLine -and $null -eq $processus.ExecutablePath)
        $nomme = ($null -ne $processus.CommandLine -and $processus.CommandLine -like '*traderia*')
        $sousRacine = ($null -ne $processus.ExecutablePath -and
            $processus.ExecutablePath.StartsWith($prefixe, [StringComparison]::OrdinalIgnoreCase))
        if ($illisible -or $nomme -or $sousRacine) { $trouves.Add($processus) }
    }
    return $trouves
}

function Get-ObservationConflicts {
    # Exclusion mutuelle (fiche, § 7 bis) : un PowerShell qui nomme la boucle d'observation ou le lanceur
    # d'observation, ou un autre PowerShell dont la ligne est illisible (prudence). Jamais soi-même.
    # Images PowerShell : la même liste que la boucle, le lanceur et le module de D12 (test d'accord).
    $images = @('powershell.exe', 'pwsh.exe', 'powershell_ise.exe')
    $trouves = New-Object System.Collections.Generic.List[object]
    foreach ($processus in @(Get-CimInstance -ClassName Win32_Process)) {
        if ($images -notcontains ([string]$processus.Name).ToLowerInvariant()) { continue }
        if ([int]$processus.ProcessId -eq $PID) { continue }
        $ligne = $processus.CommandLine
        if ($null -eq $ligne) { $trouves.Add($processus); continue }
        $boucle = $ligne.IndexOf($ObservationLoopScript, [StringComparison]::OrdinalIgnoreCase) -ge 0
        $lanceur = $ligne.IndexOf($ObservationLaunchScript, [StringComparison]::OrdinalIgnoreCase) -ge 0
        if ($boucle -or $lanceur) { $trouves.Add($processus) }
    }
    return $trouves
}

function Get-HistoConflicts {
    # Exclusion mutuelle avec HISTO-XM : un processus qui nomme son module (python, uv), ou un PowerShell qui nomme son
    # enveloppe. Une ligne illisible relève de Get-ObservationConflicts (PowerShell) ou de D4-bis (Python). Jamais
    # soi-même.
    # Images PowerShell : la même liste que la boucle, le lanceur et le module de D12 (test d'accord).
    $images = @('powershell.exe', 'pwsh.exe', 'powershell_ise.exe')
    $trouves = New-Object System.Collections.Generic.List[object]
    foreach ($processus in @(Get-CimInstance -ClassName Win32_Process)) {
        if ([int]$processus.ProcessId -eq $PID) { continue }
        $ligne = $processus.CommandLine
        if ($null -eq $ligne) { continue }
        $module = $ligne.IndexOf($HistoModule, [StringComparison]::OrdinalIgnoreCase) -ge 0
        $coquille = $images -contains ([string]$processus.Name).ToLowerInvariant()
        $enveloppe = $coquille -and $ligne.IndexOf($HistoWrapperScript, [StringComparison]::OrdinalIgnoreCase) -ge 0
        if ($module -or $enveloppe) { $trouves.Add($processus) }
    }
    return $trouves
}

function Format-Utc($instant) {
    if ($null -eq $instant) { return $null }
    return $instant.ToString('o')
}

function Write-Refusal([string]$motif, [string]$verification, [object[]]$processus) {
    # Refus sans rien démarrer : rien n'est lancé ni arrêté ; seuls le PID et l'image de chaque processus sont écrits.
    $liste = @(foreach ($p in $processus) { [ordered]@{ pid = [int]$p.ProcessId; image = [string]$p.Name } })
    Write-Issue ([ordered]@{
        issue                  = 'refusé'
        motif                  = $motif
        verification           = $verification
        processus              = $liste
        attente_prudentielle_s = $AttentePrudentielleSecondes
        debut_attente_utc      = (Format-Utc $debutAttente)
        fin_attente_utc        = (Format-Utc $finAttente)
    })
    Write-Host ('D12 refusée (' + $motif + ', ' + $verification + ') : ' + $liste.Count + `
        ' processus ; rien n''est lancé.')
    exit 2
}

function Assert-NothingRunning([string]$verification) {
    $autres = @(Get-ProjectPythonProcesses)
    if ($autres.Count -gt 0) {
        Write-Refusal -motif 'AUTRE_PROCESSUS_PYTHON' -verification $verification -processus $autres
    }
    $histo = @(Get-HistoConflicts)
    if ($histo.Count -gt 0) {
        Write-Refusal -motif 'HISTO_EN_COURS' -verification $verification -processus $histo
    }
    $observation = @(Get-ObservationConflicts)
    if ($observation.Count -gt 0) {
        Write-Refusal -motif 'OBSERVATION_EN_COURS' -verification $verification -processus $observation
    }
}

function Get-D12Processes([int]$lanceur, [datetime]$depuis) {
    # Descendants du lanceur uv nés après le lancement ; terminal64.exe et ses descendants sont exclus.
    $tous = @(Get-CimInstance -ClassName Win32_Process)
    $trouves = New-Object System.Collections.Generic.List[object]
    $parents = New-Object System.Collections.Generic.Queue[int]
    $parents.Enqueue($lanceur)
    while ($parents.Count -gt 0) {
        $parent = $parents.Dequeue()
        foreach ($enfant in $tous) {
            if ($enfant.ParentProcessId -ne $parent -or $enfant.ProcessId -eq $lanceur) { continue }
            if ($null -eq $enfant.CreationDate -or $enfant.CreationDate -lt $depuis) { continue }
            if ($enfant.Name -ieq $ImageTerminal) { continue }
            $trouves.Add($enfant)
            $parents.Enqueue([int]$enfant.ProcessId)
        }
    }
    return $trouves
}

# Période prudentielle (D4-bis) et exclusion mutuelle : vérification, attente, nouvelle vérification ; aucun lancement
# avant.
$debutAttente = $null
$finAttente = $null
Assert-NothingRunning -verification 'avant_attente'
$debutAttente = [DateTime]::UtcNow
Start-Sleep -Seconds $AttentePrudentielleSecondes
$finAttente = [DateTime]::UtcNow
Assert-NothingRunning -verification 'apres_attente'

$debut = [DateTime]::UtcNow
$depuis = (Get-Date).AddSeconds(-1)
$arguments = @(
    'run', '--no-sync', 'python', '-m', $D12Module,
    '--accounts', ('"' + $Accounts + '"'), '--compliance', ('"' + $Compliance + '"')
)
$lanceur = Start-Process -FilePath 'uv' -ArgumentList $arguments -WorkingDirectory $Racine -NoNewWindow -PassThru `
    -RedirectStandardOutput $Rapport -RedirectStandardError $Erreurs
$null = $lanceur.Handle  # garde le descripteur : le code de sortie reste lisible après la fin

if ($lanceur.WaitForExit($DelaiSecondes * 1000)) {
    $lanceur.WaitForExit()
    Write-Issue ([ordered]@{
        issue       = 'terminé'
        code_sortie = $lanceur.ExitCode
        debut_utc   = $debut.ToString('o')
        fin_utc     = [DateTime]::UtcNow.ToString('o')
        delai_s     = $DelaiSecondes
        attente_prudentielle_s = $AttentePrudentielleSecondes
        debut_attente_utc      = (Format-Utc $debutAttente)
        fin_attente_utc        = (Format-Utc $finAttente)
    })
    Write-Host ("D12 terminée, code de sortie " + $lanceur.ExitCode + '.')
    exit 0
}

# Au-delà du délai : le processus Python du module et ses enfants seulement, les plus profonds d'abord.
$cibles = @(Get-D12Processes -lanceur $lanceur.Id -depuis $depuis)
[array]::Reverse($cibles)
$arretes = 0
$nonArretes = 0
foreach ($cible in $cibles) {
    if ($cible.Name -ieq $ImageTerminal) { continue }  # jamais le terminal
    try {
        Stop-Process -Id ([int]$cible.ProcessId) -Force -ErrorAction Stop
        $arretes += 1
    } catch {
        $nonArretes += 1  # déjà terminé entre la lecture et l'arrêt, ou refusé : compté, jamais relancé
    }
}
$lanceurTermine = $lanceur.WaitForExit(10000)
Write-Issue ([ordered]@{
    issue             = 'interrompu'
    code_sortie       = $null
    debut_utc         = $debut.ToString('o')
    fin_utc           = [DateTime]::UtcNow.ToString('o')
    delai_s           = $DelaiSecondes
    processus_arretes = $arretes
    non_arretes       = $nonArretes
    lanceur_termine   = $lanceurTermine
    attente_prudentielle_s = $AttentePrudentielleSecondes
    debut_attente_utc      = (Format-Utc $debutAttente)
    fin_attente_utc        = (Format-Utc $finAttente)
})
Write-Host ("D12 interrompue après " + $DelaiSecondes + ' s ; ' + $arretes + ' processus arrêtés ; rien relancé.')
exit 1
