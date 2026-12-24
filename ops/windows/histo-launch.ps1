# Enveloppe de la lecture unique HISTO-XM de l'historique de barres EUR/USD du compte de démo A (module
# traderia.mt5.histo_launch), sur le modèle de celle de D12 (d12-launch.ps1), qu'elle ne modifie pas.
#
# RIEN NE LANCE CE SCRIPT SANS L'ACCORD ÉCRIT DU PROPRIÉTAIRE (une seule exécution, par lui, sur la fiche finale et le
# SHA relu). Il ne lit ni mot de passe, ni coffre ; les fichiers de comptes et de débits sont passés au module, qui
# seul les lit. Il ne prend jamais -TolererApiServe : l'API reste arrêtée pendant la lecture.
#
# Ce qu'il fait, une seule fois :
# 0. lancement conforme : il lit la ligne de commande de son propre processus ($PID). Seule forme admise :
#    powershell.exe -NoProfile -File <chemin>\histo-launch.ps1 ... Une ligne illisible, sans ce script, par -Command ou
#    -EncodedCommand, ou un dot-source : refus, code 2, avant toute autre lecture et toute écriture ;
# 0 bis. console non élevée : une console d'administrateur, ou une élévation illisible, est refusée de même, code 2 ;
# 0 ter. forme des deux champs de l'écart du serveur (-EcartSecondes, -EcartMesureLe), recopiés du constat de D12 : un
#    défaut est refusé de même, code 2 ; le module les contrôle de nouveau, avec leur valeur ;
# 1. il refuse d'écraser quoi que ce soit : le rapport JSON, son issue et sa sortie d'erreur doivent être absents. Le
#    dossier des barres, lui, est fixé et contrôlé par le module ;
# 1 bis. période prudentielle et exclusion mutuelle : refus sans rien démarrer si un autre processus Python du projet
#    tourne (AUTRE_PROCESSUS_PYTHON), si un processus nomme le module de D12 ou un PowerShell son enveloppe
#    (D12_EN_COURS), si un PowerShell nomme la boucle ou un lanceur d'observation, ou si la ligne d'un autre PowerShell
#    est illisible (OBSERVATION_EN_COURS) ; PowerShell s'entend de powershell.exe, pwsh.exe et powershell_ise.exe ;
#    sinon il attend 60 s, vérifie de nouveau, et refuse de même ; un refus écrit l'issue « refusé » (PID et image
#    seulement) et sort avec le code 2 ;
# 2. il lance le module par « uv run --no-sync », depuis la racine du dépôt, la sortie standard (le rapport JSON) dans
#    -Rapport et la sortie d'erreur (journaux filtrés) à côté ;
# 3. il attend 120 s au plus ;
# 4. au-delà, il arrête SEULEMENT le processus Python du module et ses enfants (enfants du lanceur uv, nés après le
#    lancement), jamais terminal64.exe ni ce qui en descend, jamais le lanceur uv lui-même. Un dossier de barres resté
#    sans manifest.json n'est pas importable ;
# 5. il écrit l'issue à côté du JSON (<rapport>.issue.json) : « terminé » avec le code de sortie, ou « interrompu » ;
#    toute issue porte l'attente prudentielle et ses heures ;
# 6. il ne relance rien. Code de sortie du script : 0 terminé, 1 interrompu, 2 refusé.
#
# Commande (console PowerShell ordinaire, non élevée), depuis la racine du dépôt :
#   powershell.exe -NoProfile -File .\ops\windows\histo-launch.ps1 -Accounts 'config\demo\accounts.yaml' `
#       -Compliance 'config\compliance.yaml' -Rapport 'C:\TraderIA-Observation\histo-a.json' `
#       -EcartSecondes <secondes> -EcartMesureLe <AAAA-MM-JJTHH:MM:SSZ>

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Accounts,
    [Parameter(Mandatory = $true)]
    [string]$Compliance,
    [Parameter(Mandatory = $true)]
    [string]$Rapport,
    [Parameter(Mandatory = $true)]
    [string]$EcartSecondes,
    [Parameter(Mandatory = $true)]
    [string]$EcartMesureLe
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$HistoWrapperScript = 'histo-launch.ps1'
$HistoModule = 'traderia.mt5.histo_launch'
$ObservationLoopScript = 'observation-loop.ps1'
$ObservationLaunchScript = 'observation-launch'
$D12Module = 'traderia.mt5.d12_launch'
$D12WrapperScript = 'd12-launch.ps1'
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
    # Seule forme admise : powershell.exe -NoProfile -File <chemin>\histo-launch.ps1 ...
    if ($invocation -eq '.') { return $false }
    if ($null -eq $ligne -or [string]::IsNullOrWhiteSpace([string]$ligne)) { return $false }
    $forme = '^\s*(?:"[^"]*\\|[^\s"]*\\)?powershell(?:\.exe)?"?\s+-NoProfile\s+-File\s+' +
        '(?:"[^"]*[\\/]|[^\s"]*[\\/])?' + [regex]::Escape($HistoWrapperScript) + '"?(?:\s|$)'
    return ([string]$ligne -match ('(?i)' + $forme))
}

function Test-ElevatedConsole {
    # Console d'administrateur ? Une élévation illisible compte comme telle (prudence).
    try {
        $moi = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
        return $moi.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        return $true
    }
}

if (-not (Test-ConformingLaunch -ligne (Get-OwnCommandLine) -invocation $MyInvocation.InvocationName)) {
    Write-Host 'HISTO-XM refusée : lancement non conforme (forme attendue : powershell.exe -NoProfile -File ...).'
    exit 2
}
if (Test-ElevatedConsole) {
    Write-Host 'HISTO-XM refusée : console élevée, ou élévation illisible ; ouvrir une console ordinaire.'
    exit 2
}
if ($EcartSecondes -cnotmatch '^(?:[+-]?[0-9]{1,5})\z' -or
    $EcartMesureLe -cnotmatch '^(?:[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z)\z') {
    Write-Host 'HISTO-XM refusée : écart du serveur ou date de sa mesure mal formé.'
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

function Get-D12Conflicts {
    # Exclusion mutuelle avec D12 : un processus qui nomme son module (python, uv), ou un PowerShell qui nomme son
    # enveloppe. Une ligne illisible relève de Get-ObservationConflicts (PowerShell) ou de la règle Python. Jamais
    # soi-même.
    # Images PowerShell : la même liste que la boucle, le lanceur et le module de D12 (test d'accord).
    $images = @('powershell.exe', 'pwsh.exe', 'powershell_ise.exe')
    $trouves = New-Object System.Collections.Generic.List[object]
    foreach ($processus in @(Get-CimInstance -ClassName Win32_Process)) {
        if ([int]$processus.ProcessId -eq $PID) { continue }
        $ligne = $processus.CommandLine
        if ($null -eq $ligne) { continue }
        $module = $ligne.IndexOf($D12Module, [StringComparison]::OrdinalIgnoreCase) -ge 0
        $coquille = $images -contains ([string]$processus.Name).ToLowerInvariant()
        $enveloppe = $coquille -and $ligne.IndexOf($D12WrapperScript, [StringComparison]::OrdinalIgnoreCase) -ge 0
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
    Write-Host ('HISTO-XM refusée (' + $motif + ', ' + $verification + ') : ' + $liste.Count + `
        ' processus ; rien n''est lancé.')
    exit 2
}

function Assert-NothingRunning([string]$verification) {
    $autres = @(Get-ProjectPythonProcesses)
    if ($autres.Count -gt 0) {
        Write-Refusal -motif 'AUTRE_PROCESSUS_PYTHON' -verification $verification -processus $autres
    }
    $d12 = @(Get-D12Conflicts)
    if ($d12.Count -gt 0) {
        Write-Refusal -motif 'D12_EN_COURS' -verification $verification -processus $d12
    }
    $observation = @(Get-ObservationConflicts)
    if ($observation.Count -gt 0) {
        Write-Refusal -motif 'OBSERVATION_EN_COURS' -verification $verification -processus $observation
    }
}

function Get-HistoProcesses([int]$lanceur, [datetime]$depuis) {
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

# Période prudentielle et exclusion mutuelle : vérification, attente, nouvelle vérification ; aucun lancement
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
    'run', '--no-sync', 'python', '-m', $HistoModule,
    '--accounts', ('"' + $Accounts + '"'), '--compliance', ('"' + $Compliance + '"'),
    ('--server-utc-offset-seconds=' + $EcartSecondes),
    ('--server-offset-measured-at=' + $EcartMesureLe)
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
    Write-Host ("HISTO-XM terminée, code de sortie " + $lanceur.ExitCode + '.')
    exit 0
}

# Au-delà du délai : le processus Python du module et ses enfants seulement, les plus profonds d'abord.
$cibles = @(Get-HistoProcesses -lanceur $lanceur.Id -depuis $depuis)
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
Write-Host ("HISTO-XM interrompue après " + $DelaiSecondes + ' s ; ' + $arretes + ' processus arrêtés ; rien relancé.')
exit 1
