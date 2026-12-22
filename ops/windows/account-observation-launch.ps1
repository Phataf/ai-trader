# Première lecture unique de l'observation du compte de démo B ou C (module traderia.mt5.observation_launch, option
# --account-ref), sur le modèle exact de observation-launch.ps1, qui reste réservé au compte A et à la boucle.
#
# NE PAS RENOMMER. Le nom de ce fichier contient « observation-launch.ps1 » : c'est la chaîne que cherchent le lanceur
# de A, la boucle et D12 dans les lignes de commande des PowerShell. Sous un autre nom, ils ne verraient pas cette
# lecture pendant son attente de 60 s, avant tout processus Python. Un test le vérifie. Pour la même raison, le lancer
# toujours par « powershell.exe -NoProfile -File », comme ci-dessous : tapé seul dans une console, il ne figure pas dans
# la ligne de commande de son PowerShell.
#
# RIEN NE LANCE CE SCRIPT SANS L'ACCORD ÉCRIT DU PROPRIÉTAIRE : une confirmation par compte, une seule lecture, par lui,
# sur le SHA relu. Il ne lit ni mot de passe, ni coffre ; les fichiers de comptes et de débits sont passés au lanceur,
# qui seul les lit.
#
# Ce qu'il fait, une seule fois :
# 1. il refuse d'écraser quoi que ce soit : le rapport JSON, son issue et sa sortie d'erreur doivent être absents ;
# 2. période prudentielle : si un autre processus Python du projet tourne (API comprise : aucune tolérance ici), ou si
#    un PowerShell autre que lui-même nomme une autre lecture (D12, HISTO-XM, boucle, lanceur de A, autre exemplaire de
#    ce script) ou ne se lit pas, il refuse sans rien démarrer ; sinon il attend 60 s, vérifie de nouveau, et refuse
#    de même. Un refus écrit l'issue « refusé » (PID et image seulement) et sort avec le code 2 : rien n'est lancé, la
#    lecture n'est pas consommée, mais un nouvel essai demande un nouvel accord écrit ;
# 3. il lance l'observation par « uv run --no-sync », depuis la racine du dépôt, la sortie standard (le rapport JSON)
#    dans -Rapport et la sortie d'erreur (journaux filtrés) à côté ;
# 4. il attend 120 s au plus ; au-delà, il arrête SEULEMENT le processus Python de l'observation et ses enfants, jamais
#    terminal64.exe ni ce qui en descend, jamais le lanceur uv lui-même ;
# 5. il écrit l'issue à côté du JSON (<rapport>.issue.json) : « terminé » avec le code de sortie, ou « interrompu » ;
# 6. il ne relance rien. Code de sortie du script : 0 terminé, 1 interrompu, 2 refusé.
#
# La commande se tape dans une console PowerShell ordinaire, non élevée, déjà ouverte. Une console dont la propre
# ligne de commande nomme ce script est retenue comme une autre lecture : refus, code 2, rien de lancé.
#
# Commande, depuis la racine du dépôt (B ; pour C, remplacer les deux noms) :
#   powershell.exe -NoProfile -File .\ops\windows\account-observation-launch.ps1 -Compte 'xm-demo-b' `
#       -Accounts 'config\demo\accounts.yaml' -Compliance 'config\compliance.yaml' `
#       -Rapport 'C:\TraderIA-Observation\observation-b.json'

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('xm-demo-b', 'xm-demo-c', IgnoreCase = $false)]
    [string]$Compte,
    [Parameter(Mandatory = $true)]
    [string]$Accounts,
    [Parameter(Mandatory = $true)]
    [string]$Compliance,
    [Parameter(Mandatory = $true)]
    [string]$Rapport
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
if ($autres.Count -gt 0) { Write-Refusal -verification 'avant_attente' -processus $autres }
$tableLecteurs = @(Get-CimInstance -ClassName Win32_Process)
$lecteurs = @(Get-OtherReaders -tous $tableLecteurs -soi $PID -parent $parent)
if ($lecteurs.Count -gt 0) { Write-ReadRefusal -verification 'avant_attente' -processus $lecteurs }
$debutAttente = [DateTime]::UtcNow
Start-Sleep -Seconds $AttentePrudentielleSecondes
$finAttente = [DateTime]::UtcNow
$autres = @(Get-ProjectPythonProcesses)
if ($autres.Count -gt 0) { Write-Refusal -verification 'apres_attente' -processus $autres }
$tableLecteurs = @(Get-CimInstance -ClassName Win32_Process)
$lecteurs = @(Get-OtherReaders -tous $tableLecteurs -soi $PID -parent $parent)
if ($lecteurs.Count -gt 0) { Write-ReadRefusal -verification 'apres_attente' -processus $lecteurs }

$debut = [DateTime]::UtcNow
$depuis = (Get-Date).AddSeconds(-1)
$arguments = @(
    'run', '--no-sync', 'python', '-m', 'traderia.mt5.observation_launch',
    '--account-ref', $Compte, '--accounts', ('"' + $Accounts + '"'), '--compliance', ('"' + $Compliance + '"')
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
