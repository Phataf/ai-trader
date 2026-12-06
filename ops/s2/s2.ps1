# Expérience S2 complète : compte Windows local dédié, tâche planifiée « exécuter même si l'utilisateur n'est pas
# connecté » (session 0), coffre keyring et DPAPI (ADR 0007, H-VAULT-01, docs/runbook/experiences-s1-s3.md).
#
# SANS -Apply, chaque étape affiche ce qu'elle ferait et ne modifie rien. Avec -Apply, elle agit ; console PowerShell
# ÉLEVÉE requise pour Setup, Run, SelfChange, AdminReset, Rights et Cleanup.
#
# Garanties :
# - aucun compte Windows existant n'est modifié : le compte « traderia-s2 » doit être absent avant Setup ;
# - mot de passe du compte aléatoire et fictif, jamais affiché ni journalisé : il n'existe qu'en mémoire et, chiffré
#   par DPAPI sous le compte du propriétaire, dans C:\TraderIA-S2\orchestrator (dossier réservé au propriétaire) ;
# - aucune valeur factice ni aucun mot de passe dans les preuves : la sonde refuse d'écrire une preuve qui en contient
#   et l'étape Scan le vérifie à nouveau ;
# - pas de redémarrage par ce script : le propriétaire redémarre lui-même, sur sa décision ;
# - Cleanup retire tout (tâche, droits d'utilisateur accordés au compte, profil, compte, dossier).
#
# Ordre (docs/runbook/experiences-s1-s3.md, section S2 complète) :
#   Setup ; OwnerPhase write ; Run write ; Run read ; Run rotate ; Run failures ; Run cross-read ;
#   OwnerPhase cross-read ; [redémarrage par le propriétaire] Run read ; SelfChange ; Run read ; AdminReset ;
#   Run read -Expect lost ; Run write ; Run read ; Rights ; Run cleanup ; OwnerPhase cleanup ; Scan ; Collect ;
#   Cleanup.

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Setup', 'Run', 'OwnerPhase', 'SelfChange', 'AdminReset', 'Rights', 'Scan', 'Collect', 'Cleanup')]
    [string]$Step,
    [ValidateSet('write', 'read', 'rotate', 'failures', 'cross-read', 'cleanup')]
    [string]$Phase,
    [ValidateSet('present', 'lost')]
    [string]$Expect = 'present',
    [string]$Label = '',
    [switch]$Apply
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$Account = 'traderia-s2'
$Root = 'C:\TraderIA-S2'
$TaskPath = '\TraderIA\'
$TaskName = 'S2-Probe'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$OwnerName = $env:USERNAME
$PasswordFile = Join-Path $Root 'orchestrator\account.dpapi'
$HistoryFile = Join-Path $Root 'orchestrator\history.dpapi'
$Python = Join-Path $Root 'venv\Scripts\python.exe'
$Probe = Join-Path $Root 'probe\s2_full_probe.py'

function Say([string]$text) { Write-Host $text }
function Plan([string]$text) { Write-Host ("  [prévu] " + $text) }

function Assert-Elevated {
    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Console PowerShell élevée requise (Exécuter en tant qu''administrateur).'
    }
}

function New-FictitiousPassword {
    $bytes = New-Object byte[] 24
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes)
    $rng.Dispose()
    # majuscule, minuscule, chiffre et symbole garantis (stratégie de complexité locale)
    return ConvertTo-SecureString ('Tia!7' + [Convert]::ToBase64String($bytes) + 'q') -AsPlainText -Force
}

function Get-Plain([Security.SecureString]$secure) {
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

function Save-Password([Security.SecureString]$secure) {
    # DPAPI du compte du propriétaire (ConvertFrom-SecureString sans clé) ; historique gardé pour l'étape Scan
    $line = $secure | ConvertFrom-SecureString
    Set-Content -Path $PasswordFile -Value $line -Encoding ASCII
    Add-Content -Path $HistoryFile -Value $line -Encoding ASCII
}

function Read-Password { return (Get-Content -Path $PasswordFile -Encoding ASCII | Select-Object -First 1) | ConvertTo-SecureString }

function Set-ProtectedAcl([string]$path, [hashtable]$rights) {
    # liste protégée (sans héritage) : uniquement les entrées données, héritées par le contenu
    $acl = if ((Get-Item $path).PSIsContainer) { New-Object Security.AccessControl.DirectorySecurity } else { New-Object Security.AccessControl.FileSecurity }
    $acl.SetAccessRuleProtection($true, $false)
    $inherit = if ((Get-Item $path).PSIsContainer) { 'ContainerInherit,ObjectInherit' } else { 'None' }
    foreach ($sid in $rights.Keys) {
        $identity = New-Object Security.Principal.SecurityIdentifier($sid)
        $rule = New-Object Security.AccessControl.FileSystemAccessRule($identity, $rights[$sid], $inherit, 'None', 'Allow')
        $acl.AddAccessRule($rule)
    }
    Set-Acl -Path $path -AclObject $acl
}

function Get-AccountSid { return (Get-LocalUser -Name $Account).SID.Value }

function Update-TaskPassword([Security.SecureString]$secure) {
    $plain = Get-Plain $secure
    try {
        Set-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -User $Account -Password $plain | Out-Null
    } finally { $plain = $null }
}

function Invoke-AccountPhase([string]$phase, [string]$expect, [string]$label) {
    $other = if ($phase -eq 'cross-read') { $OwnerName } else { $null }
    $control = [ordered]@{ phase = $phase; other = $other; expect = $expect; label = $label }
    $json = $control | ConvertTo-Json -Compress
    [IO.File]::WriteAllText((Join-Path $Root 'control\next-phase.json'), $json, (New-Object Text.UTF8Encoding $false))
    $before = (Get-ScheduledTaskInfo -TaskPath $TaskPath -TaskName $TaskName).LastRunTime
    Start-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName
    $deadline = (Get-Date).AddMinutes(5)
    do {
        Start-Sleep -Seconds 2
        $info = Get-ScheduledTaskInfo -TaskPath $TaskPath -TaskName $TaskName
        $state = (Get-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName).State
    } while (($state -eq 'Running' -or $info.LastRunTime -eq $before) -and (Get-Date) -lt $deadline)
    Say ("Phase {0} sous {1} : code de fin {2} (0 = réussite de la sonde ; 267011 = jamais lancée)" -f $phase, $Account, $info.LastTaskResult)
    $latest = Get-ChildItem (Join-Path $Root 'evidence') -Filter '*.json' | Sort-Object LastWriteTime | Select-Object -Last 1
    if ($null -ne $latest) { Say ("Preuve : " + $latest.FullName) }
}

switch ($Step) {
    'Setup' {
        Say 'Étape Setup : compte local dédié, dossier C:\TraderIA-S2, Python copié, tâche planifiée.'
        Plan "vérifier : console élevée ; compte $Account absent ; $Root absent ; tâche $TaskPath$TaskName absente"
        Plan "créer le compte local $Account : mot de passe aléatoire fictif (jamais affiché), membre du seul groupe Utilisateurs (S-1-5-32-545), non administrateur, sans expiration"
        Plan "créer $Root (liste protégée : propriétaire contrôle total, $Account lecture et exécution) ; evidence, work, exchange : $Account modification ; control : lecture ; orchestrator : propriétaire seul"
        Plan "copier l'interpréteur Python 3.13 de uv dans $Root\python, créer $Root\venv, y installer hors ligne (cache uv, versions de uv.lock) keyring, cryptography, pydantic, pyyaml, structlog ; copier src\traderia dans $Root\app et la sonde dans $Root\probe"
        Plan "enregistrer la tâche $TaskPath$TaskName : compte $Account, mot de passe enregistré (exécution sans session ouverte, droit « ouvrir une session en tant que tâche » accordé par le Planificateur), niveau limité, sans déclencheur, 5 minutes au plus"
        if (-not $Apply) { Say 'Rien n''a été modifié (ajoutez -Apply).'; break }
        Assert-Elevated
        if (Get-LocalUser -Name $Account -ErrorAction SilentlyContinue) { throw "Le compte $Account existe déjà : arrêt, aucun compte existant n'est modifié." }
        if (Test-Path $Root) { throw "$Root existe déjà : arrêt." }
        if (Get-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -ErrorAction SilentlyContinue) { throw 'La tâche existe déjà : arrêt.' }
        $ownerSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value

        $secure = New-FictitiousPassword
        New-LocalUser -Name $Account -Password $secure -FullName 'TraderIA S2 (temporaire)' -Description 'Experience S2 TraderIA, a supprimer apres validation' -PasswordNeverExpires -AccountNeverExpires | Out-Null
        Add-LocalGroupMember -SID 'S-1-5-32-545' -Member $Account
        $s2Sid = Get-AccountSid

        New-Item -ItemType Directory -Path $Root | Out-Null
        Set-ProtectedAcl $Root @{ $ownerSid = 'FullControl'; $s2Sid = 'ReadAndExecute' }
        foreach ($dir in 'python', 'venv', 'app', 'probe', 'control', 'evidence', 'work', 'exchange', 'orchestrator') { New-Item -ItemType Directory -Path (Join-Path $Root $dir) | Out-Null }
        foreach ($dir in 'evidence', 'work', 'exchange') { Set-ProtectedAcl (Join-Path $Root $dir) @{ $ownerSid = 'FullControl'; $s2Sid = 'Modify' } }
        Set-ProtectedAcl (Join-Path $Root 'orchestrator') @{ $ownerSid = 'FullControl' }
        Save-Password $secure

        $uvPython = (Get-Item (Join-Path $env:APPDATA 'uv\python\cpython-3.13-windows-x86_64-none')).Target
        if ($uvPython -is [array]) { $uvPython = $uvPython[0] }
        if (-not $uvPython) { $uvPython = Join-Path $env:APPDATA 'uv\python\cpython-3.13-windows-x86_64-none' }
        Copy-Item -Path (Join-Path $uvPython '*') -Destination (Join-Path $Root 'python') -Recurse
        & (Join-Path $Root 'python\python.exe') -m venv --without-pip (Join-Path $Root 'venv')
        $constraints = Join-Path $Root 'orchestrator\constraints.txt'
        Push-Location $Repo
        try {
            uv export --frozen --no-dev --extra mt5 --no-hashes --no-emit-project --output-file $constraints | Out-Null
            uv pip install --offline --python $Python --constraints $constraints keyring cryptography pydantic pyyaml structlog
        } finally { Pop-Location }
        Copy-Item -Path (Join-Path $Repo 'src\traderia') -Destination (Join-Path $Root 'app') -Recurse
        Copy-Item -Path (Join-Path $Repo 'scripts\s2_full_probe.py') -Destination (Join-Path $Root 'probe')
        Set-Content -Path (Join-Path $Root 'venv\Lib\site-packages\traderia-s2.pth') -Value (Join-Path $Root 'app') -Encoding ASCII

        $action = New-ScheduledTaskAction -Execute $Python -Argument ("-I `"$Probe`" from-control --root `"$Root`"") -WorkingDirectory (Join-Path $Root 'probe')
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
        $plain = Get-Plain $secure
        try {
            Register-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -Action $action -Settings $settings -User $Account -Password $plain -RunLevel Limited | Out-Null
        } finally { $plain = $null }
        Say "Prêt. Compte $Account créé, tâche enregistrée, aucun mot de passe affiché."
    }
    'Run' {
        if (-not $Phase) { throw '-Phase requis' }
        Plan "écrire $Root\control\next-phase.json (phase $Phase, attente $Expect) puis lancer la tâche $TaskPath$TaskName sous $Account (session 0)"
        if (-not $Apply) { Say 'Rien n''a été lancé (ajoutez -Apply).'; break }
        Assert-Elevated
        Invoke-AccountPhase $Phase $Expect ($(if ($Label) { $Label } else { "$Phase-$Expect" }))
    }
    'OwnerPhase' {
        if (-not $Phase) { throw '-Phase requis' }
        $arguments = @('-I', $Probe, $Phase, '--root', $Root, '--label', ($(if ($Label) { $Label } else { "owner-$Phase" })))
        if ($Phase -eq 'cross-read') { $arguments += @('--other', $Account) }
        Plan ("lancer la sonde sous le compte du propriétaire : python " + ($arguments -join ' '))
        if (-not $Apply) { Say 'Rien n''a été lancé (ajoutez -Apply).'; break }
        & $Python @arguments | Out-Null
        Say ("Code de fin : {0}" -f $LASTEXITCODE)
    }
    'SelfChange' {
        Plan "remettre à $Account, dans $Root\control\handoff.txt (droits : $Account seul), l'ancien et un nouveau mot de passe fictifs ; le compte change LUI-MÊME son mot de passe (NetUserChangePassword) et efface le fichier ; mise à jour du mot de passe enregistré de la tâche"
        if (-not $Apply) { Say 'Rien n''a été modifié (ajoutez -Apply).'; break }
        Assert-Elevated
        $old = Read-Password
        $new = New-FictitiousPassword
        $handoff = Join-Path $Root 'control\handoff.txt'
        $oldPlain = Get-Plain $old; $newPlain = Get-Plain $new
        try { [IO.File]::WriteAllText($handoff, "$oldPlain`n$newPlain", (New-Object Text.UTF8Encoding $false)) }
        finally { $oldPlain = $null; $newPlain = $null }
        Set-ProtectedAcl $handoff @{ (Get-AccountSid) = 'FullControl' }
        $control = [ordered]@{ phase = 'self-change'; other = $null; expect = 'present'; label = 'self-change' } | ConvertTo-Json -Compress
        [IO.File]::WriteAllText((Join-Path $Root 'control\next-phase.json'), $control, (New-Object Text.UTF8Encoding $false))
        $before = (Get-ScheduledTaskInfo -TaskPath $TaskPath -TaskName $TaskName).LastRunTime
        Start-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName
        do { Start-Sleep -Seconds 2; $info = Get-ScheduledTaskInfo -TaskPath $TaskPath -TaskName $TaskName } while ($info.LastRunTime -eq $before -or (Get-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName).State -eq 'Running')
        if (Test-Path $handoff) { Remove-Item $handoff -Force; throw 'Le compte n''a pas consommé le fichier de remise : mot de passe inchangé.' }
        if ($info.LastTaskResult -ne 0) { throw "Changement par le compte en échec (code $($info.LastTaskResult)) : mot de passe enregistré inchangé." }
        Save-Password $new
        Update-TaskPassword $new
        Say 'Mot de passe changé par le compte lui-même ; tâche mise à jour. Étape suivante : Run -Phase read.'
    }
    'AdminReset' {
        Plan "réinitialiser le mot de passe de $Account PAR L'ADMINISTRATEUR (Set-LocalUser), valeur fictive aléatoire ; mise à jour de la tâche ; attendu ensuite : secrets DPAPI perdus (Run -Phase read -Expect lost), puis ressaisie (Run -Phase write)"
        if (-not $Apply) { Say 'Rien n''a été modifié (ajoutez -Apply).'; break }
        Assert-Elevated
        $new = New-FictitiousPassword
        Set-LocalUser -Name $Account -Password $new
        Save-Password $new
        Update-TaskPassword $new
        Say 'Mot de passe réinitialisé par l''administrateur ; tâche mise à jour.'
    }
    'Rights' {
        Plan "lister les droits d'utilisateur (stratégie locale) détenus par $Account : attendu SeBatchLogonRight seul"
        if (-not $Apply) { Say 'Rien n''a été lu (ajoutez -Apply).'; break }
        & $Python -I (Join-Path $Repo 'scripts\s2_lsa_rights.py') list $Account
    }
    'Scan' {
        Plan "rechercher dans $Root\evidence, dans la définition de la tâche et dans docs\reports\experiences : valeurs factices (motif) et chaque mot de passe fictif utilisé ; affichage des seuls comptes de correspondances"
        if (-not $Apply) { Say 'Rien n''a été lu (ajoutez -Apply).'; break }
        $targets = @(Get-ChildItem (Join-Path $Root 'evidence') -File) + @(Get-ChildItem (Join-Path $Repo 'docs\reports\experiences') -File -Recurse)
        $taskXml = Export-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName
        $canaryHits = 0; $passwordHits = 0
        $passwords = @(Get-Content $HistoryFile -Encoding ASCII | ForEach-Object { Get-Plain ($_ | ConvertTo-SecureString) })
        try {
            foreach ($text in @($taskXml) + @($targets | ForEach-Object { Get-Content $_.FullName -Raw -Encoding UTF8 })) {
                if (-not $text) { continue }
                if ($text -match 'traderia-s2-canary-[0-9a-f]{16}') { $canaryHits++ }
                foreach ($p in $passwords) { if ($text.Contains($p)) { $passwordHits++ } }
            }
        } finally { $passwords = $null }
        Say ("Fichiers examinés : {0} ; valeurs factices trouvées : {1} ; mots de passe trouvés : {2}" -f ($targets.Count + 1), $canaryHits, $passwordHits)
    }
    'Collect' {
        $dest = Join-Path $Repo 'docs\reports\experiences\s2-complete'
        Plan "copier les preuves JSON de $Root\evidence vers $dest (aucune valeur ; machine masquée par empreinte ; SID réduit au RID)"
        if (-not $Apply) { Say 'Rien n''a été copié (ajoutez -Apply).'; break }
        New-Item -ItemType Directory -Force -Path $dest | Out-Null
        Copy-Item (Join-Path $Root 'evidence\*.json') $dest
        Say "Preuves copiées dans $dest."
    }
    'Cleanup' {
        Plan "retirer les droits d'utilisateur de $Account (scripts\s2_lsa_rights.py remove-all), supprimer la tâche $TaskPath$TaskName, le profil Windows de $Account, le compte $Account, puis $Root"
        Plan 'à lancer seulement après Run -Phase cleanup, OwnerPhase -Phase cleanup, Scan et Collect, et après validation du propriétaire'
        if (-not $Apply) { Say 'Rien n''a été supprimé (ajoutez -Apply).'; break }
        Assert-Elevated
        if (Test-Path (Join-Path $Root "work\$Account")) { throw "$Root\work\$Account subsiste : lancez d'abord Run -Phase cleanup -Apply. Rien n'a été supprimé." }
        $s2 = Get-LocalUser -Name $Account -ErrorAction SilentlyContinue
        if ($s2) {
            & $Python -I (Join-Path $Repo 'scripts\s2_lsa_rights.py') remove-all $Account
        }
        if (Get-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -Confirm:$false }
        $service = New-Object -ComObject Schedule.Service; $service.Connect()
        try { $folder = $service.GetFolder('\TraderIA'); if ($folder.GetTasks(1).Count -eq 0 -and $folder.GetFolders(0).Count -eq 0) { $service.GetFolder('\').DeleteFolder('TraderIA', 0) } } catch { Say 'Dossier de tâches \TraderIA absent ou non vide : laissé tel quel.' }
        if ($s2) {
            $sid = $s2.SID.Value
            Get-CimInstance Win32_UserProfile | Where-Object { $_.SID -eq $sid } | Remove-CimInstance
            Remove-LocalUser -Name $Account
        }
        Remove-Item -Path $Root -Recurse -Force
        Say "Nettoyage terminé : tâche, droits, profil, compte $Account et $Root supprimés."
    }
}
