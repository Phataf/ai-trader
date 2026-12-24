# Interruption externe du lanceur à paliers de l'observation du compte A (N3, V25 ; module
# traderia.mt5.observation_launch), sur le modèle exact de terminal-diagnosis.ps1.
#
# RIEN NE LANCE CE SCRIPT SANS L'ACCORD ÉCRIT DU PROPRIÉTAIRE (nouvelle demande D11, une seule exécution, par lui, sur
# le SHA relu). Il ne lit ni mot de passe, ni coffre ; les fichiers de comptes et de débits sont passés au lanceur, qui
# seul les lit.
#
# Ce qu'il fait, une seule fois :
# 1. il refuse d'écraser quoi que ce soit : le rapport JSON, son issue et sa sortie d'erreur doivent être absents ;
# 1 bis. période prudentielle (D4-bis) : si un autre processus Python du projet tourne (ligne de commande qui nomme
#    traderia, exécutable sous la racine du dépôt, ou processus Python illisible), il refuse sans rien
#    démarrer ; sinon il attend 60 s, pour que la minute de requêtes d'un éventuel processus précédent soit
#    écoulée, vérifie de nouveau, et refuse de même ; un refus écrit l'issue « refusé » (PID et image seulement)
#    et sort avec le code 2 ;
# 1 ter. exclusion mutuelle des lectures, aux deux vérifications : un PowerShell (powershell, pwsh, ISE) autre
#    que lui-même qui nomme d12-launch.ps1, histo-launch.ps1, observation-loop.ps1 ou observation-launch.ps1, ou
#    dont la ligne ne se lit pas, fait refuser de même, motif « LECTURE_EN_COURS » (PID et image seulement), code
#    2 ; le parent n'est toléré que s'il est la boucle ou une console qui ne nomme aucune lecture ;
# 2. il lance l'observation par « uv run --no-sync », depuis la racine du dépôt, avec les fichiers de comptes et de
#    débits en arguments, la sortie standard (le rapport JSON) dans -Rapport et la sortie d'erreur (journaux filtrés)
#    à côté ;
# 3. il attend 120 s au plus ;
# 4. au-delà, il arrête SEULEMENT le processus Python de l'observation et ses enfants (enfants du lanceur uv, nés après
#    le lancement), jamais terminal64.exe ni ce qui en descend, jamais le lanceur uv lui-même ;
# 5. il écrit l'issue à côté du JSON (<rapport>.issue.json) : « terminé » avec le code de sortie, ou « interrompu » ;
#    toute issue porte l'attente prudentielle et ses heures ;
# 6. il ne relance rien. Code de sortie du script : 0 terminé, 1 interrompu, 2 refusé.
#
# Commande (console PowerShell ordinaire, non élevée), depuis la racine du dépôt :
#   .\ops\windows\observation-launch.ps1 -Accounts 'config\demo\accounts.yaml' -Compliance 'config\compliance.yaml' `
#       -Rapport 'C:\TraderIA-Observation\observation-a.json'

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Accounts,
    [Parameter(Mandatory = $true)]
    [string]$Compliance,
    [Parameter(Mandatory = $true)]
    [string]$Rapport,
    [switch]$TolererApiServe
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$DelaiSecondes = 120
$AttentePrudentielleSecondes = 60
$ImageTerminal = 'terminal64.exe'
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

# --- H-OBS-1 : début du bloc partagé (identique dans observation-launch.ps1 et observation-loop.psm1) ---
# Option -TolererApiServe du lanceur (décision K1, voie 1). Sans l'option, la détection reste exactement celle de D11.
# Avec l'option, la liste des processus Python du projet trouvés est retirée en entier si, et seulement si, elle suit
# exactement la forme ci-dessous : les processus de « uv run --no-sync traderia api serve » lancé depuis la racine.
# Un processus illisible, une ligne différente, un parent différent, un processus en plus ou en moins : rien n'est
# retiré. La ligne lue n'est écrite nulle part. Ce bloc n'exécute rien : une liste fermée et une fonction de filtre.
#
# HYPOTHÈSE H-OBS-1, NON VÉRIFIÉE (docs/runbook/xm-facts.md) : un python.exe du venv, enfant de uv, puis l'interpréteur
# de base qu'il lance, avec les mêmes arguments. Relevé du 23/12 : la ligne de l'interpréteur de base porte deux
# espaces après son exécutable, celle du venv un seul ; aucun espace n'est normalisé. Gabarits : {racine} (racine du
# dépôt, sans barre finale), {executable} (chemin de l'exécutable lu), {hors-racine} (exécutable lisible hors de la
# racine). Une forme différente donne une nouvelle version de ce bloc, donc une nouvelle empreinte du lanceur, relue
# avant tout usage.
$FormeApiServe = @(
    [ordered]@{
        role       = 'venv'
        image      = 'python.exe'
        executable = '{racine}\.venv\Scripts\python.exe'
        parent     = ''
        ligne      = '"{executable}" "{racine}\.venv\Scripts\traderia.exe" api serve'
    },
    [ordered]@{
        role       = 'base'
        image      = 'python.exe'
        executable = '{hors-racine}'
        parent     = 'venv'
        ligne      = '"{executable}"  "{racine}\.venv\Scripts\traderia.exe" api serve'
    }
)

function Select-ApiServeNonToleres([object[]]$processus, [string]$racine) {
    # Rend la liste entière, sauf si elle suit exactement la forme (un processus par entrée, comparaisons ordinales) :
    # elle rend alors une liste vide. Tout ou rien.
    $liste = @($processus)
    if ($liste.Count -ne $FormeApiServe.Count) { return $liste }
    $racineNette = $racine.TrimEnd('\')
    $prefixe = $racineNette + '\'
    $retenus = @{}
    $pris = @{}
    foreach ($entree in $FormeApiServe) {
        $trouve = $null
        foreach ($p in $liste) {
            if ($pris.ContainsKey([int]$p.ProcessId)) { continue }
            if (-not [string]::Equals([string]$p.Name, $entree.image, [StringComparison]::Ordinal)) { continue }
            $exe = $p.ExecutablePath
            $cmd = $p.CommandLine
            if ($null -eq $exe -or $null -eq $cmd) { continue }
            if ($entree.executable -eq '{hors-racine}') {
                if ($exe.StartsWith($prefixe, [StringComparison]::OrdinalIgnoreCase)) { continue }
            } else {
                $exeAttendu = $entree.executable.Replace('{racine}', $racineNette)
                if (-not [string]::Equals([string]$exe, $exeAttendu, [StringComparison]::Ordinal)) { continue }
            }
            $attendue = $entree.ligne.Replace('{racine}', $racineNette).Replace('{executable}', [string]$exe)
            if (-not [string]::Equals([string]$cmd, $attendue, [StringComparison]::Ordinal)) { continue }
            if ($entree.parent -ne '') {
                if (-not $retenus.Contains($entree.parent)) { continue }
                if ([int]$p.ParentProcessId -ne [int]$retenus[$entree.parent].ProcessId) { continue }
            }
            $trouve = $p
            break
        }
        if ($null -eq $trouve) { return $liste }
        $retenus[$entree.role] = $trouve
        $pris[[int]$trouve.ProcessId] = $true
    }
    return @()
}
# --- H-OBS-1 : fin du bloc partagé ---

function Format-Utc($instant) {
    if ($null -eq $instant) { return $null }
    return $instant.ToString('o')
}

function Write-Refusal([string]$verification, [object[]]$processus) {
    # Refus sans rien démarrer : rien n'est lancé ni arrêté ; seuls le PID et l'image de chaque processus sont écrits.
    $liste = @(foreach ($p in $processus) { [ordered]@{ pid = [int]$p.ProcessId; image = [string]$p.Name } })
    Write-Issue ([ordered]@{
        issue                  = 'refusé'
        motif                  = 'AUTRE_PROCESSUS_PYTHON'
        verification           = $verification
        processus              = $liste
        attente_prudentielle_s = $AttentePrudentielleSecondes
        debut_attente_utc      = (Format-Utc $debutAttente)
        fin_attente_utc        = (Format-Utc $finAttente)
    })
    Write-Host ('Observation refusée (' + $verification + ') : ' + $liste.Count + `
        ' autre(s) processus Python du projet ; rien n''est lancé.')
    exit 2
}

function Get-ObservationProcesses([int]$lanceur, [datetime]$depuis) {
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

function Get-OtherReaders([object[]]$tous, [int]$soi, [int]$parent) {
    # Exclusion mutuelle des lectures : PowerShell, autre que soi, qui nomme une autre lecture (D12, HISTO-XM, boucle,
    # autre lanceur), ou dont la ligne de commande ne se lit pas (prudence, comme la boucle). Le parent n'est toléré
    # que s'il est la boucle ou une console manuelle : illisible, ou nommant une autre lecture, il est retenu.
    $coquilles = @('powershell.exe', 'pwsh.exe', 'powershell_ise.exe')
    $lectures = @('d12-launch.ps1', 'histo-launch.ps1', 'observation-loop.ps1', 'observation-launch.ps1')
    $lecturesParent = @('d12-launch.ps1', 'histo-launch.ps1', 'observation-launch.ps1')
    $trouves = New-Object System.Collections.Generic.List[object]
    foreach ($processus in @($tous)) {
        $coquille = $false
        foreach ($image in $coquilles) {
            if ([string]::Equals([string]$processus.Name, $image, [StringComparison]::OrdinalIgnoreCase)) {
                $coquille = $true
            }
        }
        if (-not $coquille) { continue }
        $id = [int]$processus.ProcessId
        if ($id -eq $soi) { continue }
        if ($null -eq $processus.CommandLine) {
            $trouves.Add($processus)
            continue
        }
        $noms = $lectures
        if ($id -eq $parent) { $noms = $lecturesParent }
        foreach ($nom in $noms) {
            if (([string]$processus.CommandLine).IndexOf($nom, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
                $trouves.Add($processus)
                break
            }
        }
    }
    return $trouves
}

function Write-ReadRefusal([string]$verification, [object[]]$processus) {
    # Refus sans rien démarrer : une autre lecture tourne ; seuls le PID et l'image de chaque processus sont écrits.
    $liste = @(foreach ($p in $processus) { [ordered]@{ pid = [int]$p.ProcessId; image = [string]$p.Name } })
    Write-Issue ([ordered]@{
        issue                  = 'refusé'
        motif                  = 'LECTURE_EN_COURS'
        verification           = $verification
        processus              = $liste
        attente_prudentielle_s = $AttentePrudentielleSecondes
        debut_attente_utc      = (Format-Utc $debutAttente)
        fin_attente_utc        = (Format-Utc $finAttente)
    })
    Write-Host ('Observation refusée (' + $verification + ') : ' + $liste.Count + `
        ' autre(s) lecture(s) en cours ou PowerShell illisible(s) ; rien n''est lancé.')
    exit 2
}

# Période prudentielle (D4-bis) : vérification, attente, nouvelle vérification ; aucun lancement avant.
$debutAttente = $null
$finAttente = $null
$parent = [int](Get-CimInstance -ClassName Win32_Process -Filter ('ProcessId = ' + $PID)).ParentProcessId
$autres = @(Get-ProjectPythonProcesses)
if ($TolererApiServe) { $autres = @(Select-ApiServeNonToleres -processus $autres -racine $Racine) }
if ($autres.Count -gt 0) { Write-Refusal -verification 'avant_attente' -processus $autres }
$tableLecteurs = @(Get-CimInstance -ClassName Win32_Process)
$lecteurs = @(Get-OtherReaders -tous $tableLecteurs -soi $PID -parent $parent)
if ($lecteurs.Count -gt 0) { Write-ReadRefusal -verification 'avant_attente' -processus $lecteurs }
$debutAttente = [DateTime]::UtcNow
Start-Sleep -Seconds $AttentePrudentielleSecondes
$finAttente = [DateTime]::UtcNow
$autres = @(Get-ProjectPythonProcesses)
if ($TolererApiServe) { $autres = @(Select-ApiServeNonToleres -processus $autres -racine $Racine) }
if ($autres.Count -gt 0) { Write-Refusal -verification 'apres_attente' -processus $autres }
$tableLecteurs = @(Get-CimInstance -ClassName Win32_Process)
$lecteurs = @(Get-OtherReaders -tous $tableLecteurs -soi $PID -parent $parent)
if ($lecteurs.Count -gt 0) { Write-ReadRefusal -verification 'apres_attente' -processus $lecteurs }

$debut = [DateTime]::UtcNow
$depuis = (Get-Date).AddSeconds(-1)
$arguments = @(
    'run', '--no-sync', 'python', '-m', 'traderia.mt5.observation_launch',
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
    Write-Host ("Observation terminée, code de sortie " + $lanceur.ExitCode + '.')
    exit 0
}

# Au-delà du délai : le processus Python de l'observation et ses enfants seulement, les plus profonds d'abord.
$cibles = @(Get-ObservationProcesses -lanceur $lanceur.Id -depuis $depuis)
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
Write-Host ("Observation interrompue après " + $DelaiSecondes + ' s ; ' + $arretes + ' processus arrêtés ; rien n''est relancé.')
exit 1
