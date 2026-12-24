# Boucle d'observation périodique du compte A (OBS-CODE, décision K1 voie 1) : module, sans aucune action par lui-même.
#
# RIEN NE LANCE CETTE BOUCLE SANS LA DÉCISION ÉCRITE DU PROPRIÉTAIRE. Elle ne fait qu'enchaîner, au premier plan, des
# passages du lanceur à paliers observation-launch.ps1 (relu, empreinte vérifiée avant chaque passage), un à la fois,
# sur 8 heures au plus. Elle ne lance ni uv, ni l'API, ni le terminal : seulement powershell.exe sur le lanceur.
#
# Garanties (réserves OBS-CODE et conditions K1) :
# - la levée de la règle D11 pour « traderia api serve » n'existe que par un réglage local explicite, refusé s'il est
#   absent, vide ou invalide ; sans lui, l'option -TolererApiServe n'est jamais passée ;
# - un passage non prouvé, ou un doute, arrête la boucle définitivement : aucune relance, aucun fichier d'état ;
# - chaque passage est un processus distinct du lanceur, qui ferme sa connexion au terminal avant le suivant ;
# - aucun montant n'est publié : un rapport qui porte un montant reste dans en-cours ;
# - contrat d'écriture : le lanceur écrit dans <Dossier>\en-cours ; la boucle publie le rapport, puis l'issue, qui
#   marque la fin du passage ; elle ne déplace que ses propres fichiers et ne supprime jamais rien ;
# - la console ne montre que des codes, des motifs et des nombres : ni chemin, ni ligne de commande, ni contenu.

Set-StrictMode -Version Latest

Set-Variable -Name OBSERVATION_PASS_BOUND_SECONDS -Value 240 -Option Constant
Set-Variable -Name OBSERVATION_LOOP_SCRIPT -Value 'observation-loop.ps1' -Option Constant
Set-Variable -Name D12_MODULE -Value 'traderia.mt5.d12_launch' -Option Constant
Set-Variable -Name D12_WRAPPER_SCRIPT -Value 'd12-launch.ps1' -Option Constant
Set-Variable -Name HISTO_MODULE -Value 'traderia.mt5.histo_launch' -Option Constant
Set-Variable -Name HISTO_WRAPPER_SCRIPT -Value 'histo-launch.ps1' -Option Constant
Set-Variable -Name OBSERVATION_LAUNCH_SCRIPT -Value 'observation-launch.ps1' -Option Constant
Set-Variable -Name SHELL_IMAGES -Value @('powershell.exe', 'pwsh.exe', 'powershell_ise.exe') -Option Constant
Set-Variable -Name OBSERVATION_NAME_PREFIX -Value 'obs-a-' -Option Constant
Set-Variable -Name OBSERVATION_ARCHIVE_DIR -Value 'archives' -Option Constant
Set-Variable -Name OBSERVATION_DIR_MAX_ENTRIES -Value 5000 -Option Constant
Set-Variable -Name OBSERVATION_IN_PROGRESS_DIR -Value 'en-cours' -Option Constant
Set-Variable -Name OBSERVATION_MAX_JSON_BYTES -Value 65536 -Option Constant
Set-Variable -Name OBSERVATION_SESSION_MINUTES -Value 480 -Option Constant
Set-Variable -Name OBSERVATION_AMOUNT_KEYS -Value @('balance', 'equity', 'margin', 'profit') -Option Constant
Set-Variable -Name OBSERVATION_ACCOUNT_LABEL -Value 'compte de démo A' -Option Constant
Set-Variable -Name OBSERVED_CONTROLS -Value 'contrôles 1 à 6 du texte n° 2 satisfaits au rattachement' -Option Constant
Set-Variable -Name OBSERVATION_ORIGINS -Value @('XM_DEMO', 'SIMULATED') -Option Constant
Set-Variable -Name OBSERVATION_TERMINAL_IMAGE -Value 'terminal64.exe' -Option Constant
Set-Variable -Name OBSERVATION_UV_IMAGE -Value 'uv.exe' -Option Constant
Set-Variable -Name OBSERVATION_STOP_WAIT_SECONDS -Value 10 -Option Constant
# OBSERVATION_ACCOUNT_LABEL et OBSERVED_CONTROLS : phrases du producteur et de l'interface, à l'identique.
# OBSERVATION_ARCHIVE_DIR : dossier d'archivage de l'outil du chantier 5 ; la boucle n'y déplace jamais rien.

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

# --- JSON strict ----------------------------------------------------------------------------------------------------
# ConvertFrom-Json de PowerShell 5.1 accepte une clé en double (la dernière gagne), NaN, Infinity et convertit les
# nombres selon leur forme : la boucle lit ses JSON par ce lecteur strict. Objet : dictionnaire à clés ordinales ;
# tableau : liste ; entier sans fraction ni exposant : [long] ; autre nombre : [double] ; true, false, null.

$script:JsonTexte = ''
$script:JsonPos = 0
$script:JsonNombre = [regex]'\G-?(?:0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?'

function Skip-JsonSpace {
    for (; $script:JsonPos -lt $script:JsonTexte.Length; $script:JsonPos++) {
        $c = $script:JsonTexte[$script:JsonPos]
        if ($c -cne ' ' -and $c -cne "`t" -and $c -cne "`n" -and $c -cne "`r") { return }
    }
}

function Assert-JsonChar([string]$attendu) {
    if ($script:JsonPos -ge $script:JsonTexte.Length -or $script:JsonTexte[$script:JsonPos] -cne $attendu) {
        throw 'json : caractère attendu absent'
    }
    $script:JsonPos++
}

function Test-JsonWord([string]$mot) {
    if ($script:JsonPos + $mot.Length -gt $script:JsonTexte.Length) { return $false }
    return ([string]::CompareOrdinal($script:JsonTexte, $script:JsonPos, $mot, 0, $mot.Length) -eq 0)
}

function Read-JsonString {
    Assert-JsonChar '"'
    $texte = New-Object System.Text.StringBuilder
    for (;;) {
        if ($script:JsonPos -ge $script:JsonTexte.Length) { throw 'json : chaîne non fermée' }
        $c = $script:JsonTexte[$script:JsonPos]
        $script:JsonPos++
        if ($c -ceq '"') { return $texte.ToString() }
        if ([int][char]$c -lt 0x20) { throw 'json : caractère de contrôle' }
        if ($c -cne '\') {
            [void]$texte.Append($c)
            continue
        }
        if ($script:JsonPos -ge $script:JsonTexte.Length) { throw 'json : échappement incomplet' }
        $e = [string]$script:JsonTexte[$script:JsonPos]
        $script:JsonPos++
        if ($e -ceq 'u') {
            if ($script:JsonPos + 4 -gt $script:JsonTexte.Length) { throw 'json : échappement incomplet' }
            $hex = $script:JsonTexte.Substring($script:JsonPos, 4)
            if ($hex -cnotmatch '^[0-9A-Fa-f]{4}$') { throw 'json : échappement invalide' }
            [void]$texte.Append([char][Convert]::ToInt32($hex, 16))
            $script:JsonPos += 4
            continue
        }
        $index = '"\/bfnrt'.IndexOf($e, [StringComparison]::Ordinal)
        if ($index -lt 0) { throw 'json : échappement invalide' }
        [void]$texte.Append(@('"', '\', '/', [char]8, [char]12, [char]10, [char]13, [char]9)[$index])
    }
}

function Read-JsonNumber {
    $m = $script:JsonNombre.Match($script:JsonTexte, $script:JsonPos)
    if (-not $m.Success -or $m.Length -eq 0) { throw 'json : valeur invalide' }
    $script:JsonPos += $m.Length
    $culture = [Globalization.CultureInfo]::InvariantCulture
    if ($m.Groups[1].Success -or $m.Groups[2].Success) {
        $d = [double]::Parse($m.Value, $culture)
        if ([double]::IsInfinity($d) -or [double]::IsNaN($d)) { throw 'json : nombre hors bornes' }
        return $d
    }
    $n = [long]0
    if (-not [long]::TryParse($m.Value, [Globalization.NumberStyles]::AllowLeadingSign, $culture, [ref]$n)) {
        throw 'json : entier hors bornes'
    }
    return $n
}

function Read-JsonValue([int]$profondeur) {
    if ($profondeur -gt 32) { throw 'json : trop profond' }
    Skip-JsonSpace
    if ($script:JsonPos -ge $script:JsonTexte.Length) { throw 'json : valeur absente' }
    $c = $script:JsonTexte[$script:JsonPos]
    if ($c -ceq '{') {
        $objet = Read-JsonObject $profondeur
        return , $objet
    }
    if ($c -ceq '[') {
        $liste = Read-JsonArray $profondeur
        return , $liste
    }
    if ($c -ceq '"') { return (Read-JsonString) }
    if (Test-JsonWord 'true') { $script:JsonPos += 4; return $true }
    if (Test-JsonWord 'false') { $script:JsonPos += 5; return $false }
    if (Test-JsonWord 'null') { $script:JsonPos += 4; return $null }
    return (Read-JsonNumber)
}

function Read-JsonObject([int]$profondeur) {
    $objet = New-Object 'System.Collections.Generic.Dictionary[string,object]' ([StringComparer]::Ordinal)
    Assert-JsonChar '{'
    Skip-JsonSpace
    if (Test-JsonWord '}') {
        $script:JsonPos++
        return , $objet
    }
    for (;;) {
        Skip-JsonSpace
        $cle = Read-JsonString
        if ($objet.ContainsKey($cle)) { throw 'json : clé en double' }
        Skip-JsonSpace
        Assert-JsonChar ':'
        $valeur = Read-JsonValue ($profondeur + 1)
        $objet.Add($cle, $valeur)
        Skip-JsonSpace
        if (Test-JsonWord '}') {
            $script:JsonPos++
            return , $objet
        }
        Assert-JsonChar ','
    }
}

function Read-JsonArray([int]$profondeur) {
    $liste = New-Object 'System.Collections.Generic.List[object]'
    Assert-JsonChar '['
    Skip-JsonSpace
    if (Test-JsonWord ']') {
        $script:JsonPos++
        return , $liste
    }
    for (;;) {
        $valeur = Read-JsonValue ($profondeur + 1)
        $liste.Add($valeur)
        Skip-JsonSpace
        if (Test-JsonWord ']') {
            $script:JsonPos++
            return , $liste
        }
        Assert-JsonChar ','
    }
}

function ConvertFrom-StrictJson([string]$texte) {
    $script:JsonTexte = $texte
    $script:JsonPos = 0
    $valeur = Read-JsonValue 0
    Skip-JsonSpace
    if ($script:JsonPos -ne $script:JsonTexte.Length) { throw 'json : texte après la valeur' }
    return , $valeur
}

function Read-SmallJson([string]$chemin) {
    # Un seul point de lecture de fichier : 64 Kio au plus, UTF-8 strict, BOM accepté. Present : un fichier ou un
    # dossier existe à ce chemin ; Texte : le texte décodé, ou $null ; Ok : JSON strict valide.
    $resultat = [pscustomobject]@{ Present = $false; Texte = $null; Ok = $false; Valeur = $null }
    if (-not [IO.File]::Exists($chemin)) {
        $resultat.Present = [IO.Directory]::Exists($chemin)
        return $resultat
    }
    $resultat.Present = $true
    if ((New-Object IO.FileInfo($chemin)).Length -gt $OBSERVATION_MAX_JSON_BYTES) { return $resultat }
    try {
        $octets = [IO.File]::ReadAllBytes($chemin)
        if ($octets.Length -gt $OBSERVATION_MAX_JSON_BYTES) { return $resultat }
        $debut = 0
        if ($octets.Length -ge 3 -and $octets[0] -eq 0xEF -and $octets[1] -eq 0xBB -and $octets[2] -eq 0xBF) {
            $debut = 3
        }
        $strict = New-Object Text.UTF8Encoding($false, $true)
        $resultat.Texte = $strict.GetString($octets, $debut, $octets.Length - $debut)
    } catch [System.IO.IOException], [System.UnauthorizedAccessException], [System.ArgumentException] {
        return $resultat
    }
    try {
        $resultat.Valeur = ConvertFrom-StrictJson $resultat.Texte
        $resultat.Ok = $true
    } catch [System.Management.Automation.RuntimeException] {
        $resultat.Valeur = $null
    }
    return $resultat
}

function Test-JsonKeys($valeur, [string[]]$cles) {
    if (-not ($valeur -is [System.Collections.Generic.Dictionary[string, object]])) { return $false }
    if ($valeur.Count -ne $cles.Count) { return $false }
    foreach ($cle in $cles) {
        if (-not $valeur.ContainsKey($cle)) { return $false }
    }
    return $true
}

function Test-OrdinalEqual($valeur, [string]$attendu) {
    return ($valeur -is [string] -and [string]::Equals($valeur, $attendu, [StringComparison]::Ordinal))
}

function ConvertTo-UtcInstant($valeur) {
    # Heure ISO 8601 à fuseau explicite (Z ou décalage) ; $null sinon.
    if (-not ($valeur -is [string])) { return $null }
    $forme = '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,7})?(Z|[+-][0-9]{2}:[0-9]{2})$'
    if ($valeur -cnotmatch $forme) { return $null }
    $instant = [DateTimeOffset]::MinValue
    $styles = [Globalization.DateTimeStyles]::AssumeUniversal
    $culture = [Globalization.CultureInfo]::InvariantCulture
    if (-not [DateTimeOffset]::TryParse($valeur, $culture, $styles, [ref]$instant)) {
        return $null
    }
    return $instant.UtcDateTime
}

# --- constat H-OBS-1, réglage de levée ------------------------------------------------------------------------------

function Get-FormText($forme) {
    # Sérialisation canonique : une ligne par entrée, champs role, image, executable, parent, ligne séparés par une
    # tabulation, lignes jointes par \n.
    $lignes = foreach ($entree in $forme) {
        (@('role', 'image', 'executable', 'parent', 'ligne') | ForEach-Object { [string]$entree[$_] }) -join "`t"
    }
    return (@($lignes) -join "`n")
}

function Get-TextSha256([string]$texte) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $octets = $sha.ComputeHash((New-Object Text.UTF8Encoding($false)).GetBytes($texte))
    } finally {
        $sha.Dispose()
    }
    return (($octets | ForEach-Object { $_.ToString('x2') }) -join '')
}

function Get-RecordMotive([string]$chemin) {
    $lu = Read-SmallJson $chemin
    if (-not $lu.Present) { return 'H_OBS_1_ABSENT' }
    if (-not $lu.Ok) { return 'H_OBS_1_ILLISIBLE' }
    $constat = $lu.Valeur
    if (-not (Test-JsonKeys $constat @('hypothese', 'statut', 'forme', 'forme_sha256'))) { return 'H_OBS_1_ILLISIBLE' }
    if (-not (Test-OrdinalEqual $constat['hypothese'] 'H-OBS-1')) { return 'H_OBS_1_ILLISIBLE' }
    if (-not ($constat['statut'] -is [string]) -or -not ($constat['forme_sha256'] -is [string])) {
        return 'H_OBS_1_ILLISIBLE'
    }
    $forme = $constat['forme']
    if (-not ($forme -is [System.Collections.Generic.List[object]])) { return 'H_OBS_1_ILLISIBLE' }
    foreach ($entree in $forme) {
        $champs = @('role', 'image', 'executable', 'parent', 'ligne')
        if (-not (Test-JsonKeys $entree $champs)) { return 'H_OBS_1_ILLISIBLE' }
        foreach ($champ in $entree.Values) {
            if (-not ($champ -is [string])) { return 'H_OBS_1_ILLISIBLE' }
        }
    }
    if (-not (Test-OrdinalEqual $constat['statut'] 'vérifiée')) { return 'H_OBS_1_NON_VERIFIEE' }
    $attendue = Get-FormText $FormeApiServe
    if (-not [string]::Equals((Get-FormText $forme), $attendue, [StringComparison]::Ordinal)) { return 'H_OBS_1_FORME' }
    if (-not (Test-OrdinalEqual $constat['forme_sha256'] (Get-TextSha256 $attendue))) { return 'H_OBS_1_EMPREINTE' }
    return $null
}

function Get-SettingState([string]$chemin) {
    # 'absent' : aucune levée ; 'leve' : levée explicite et valide ; 'invalide' : refus de démarrer.
    $lu = Read-SmallJson $chemin
    if (-not $lu.Present) { return 'absent' }
    if (-not $lu.Ok) { return 'invalide' }
    $cle = 'lever_regle_d11_pour_api'
    if (-not (Test-JsonKeys $lu.Valeur @($cle))) { return 'invalide' }
    $valeur = $lu.Valeur[$cle]
    if ($valeur -is [bool] -and $valeur) { return 'leve' }
    return 'invalide'
}

# --- lancement conforme (C40) ---------------------------------------------------------------------------------------

function Split-CommandLine([string]$texte) {
    # Jetons séparés par des espaces ; un jeton entre guillemets ne contient aucun guillemet et se termine par un
    # espace ou la fin. Tout autre guillemet rend la ligne non conforme ($null).
    $jetons = New-Object 'System.Collections.Generic.List[string]'
    for ($i = 0; $i -lt $texte.Length; ) {
        if ($texte[$i] -ceq ' ') {
            $i++
            continue
        }
        if ($texte[$i] -ceq '"') {
            $fin = $texte.IndexOf('"', $i + 1)
            if ($fin -lt 0) { return $null }
            if ($fin + 1 -lt $texte.Length -and $texte[$fin + 1] -cne ' ') { return $null }
            $jetons.Add($texte.Substring($i + 1, $fin - $i - 1))
            $i = $fin + 1
            continue
        }
        $fin = $texte.IndexOf(' ', $i)
        if ($fin -lt 0) { $fin = $texte.Length }
        $jeton = $texte.Substring($i, $fin - $i)
        if ($jeton.Contains('"')) { return $null }
        $jetons.Add($jeton)
        $i = $fin
    }
    return , $jetons
}

function Test-ConformingLaunch($ligne, [string]$scriptPath) {
    # Forme du runbook : powershell.exe -NoProfile -File <chemin du script> -Dossier … -Accounts … -Compliance …,
    # plus -PeriodeMinutes n en option ; chaque paramètre une fois, aucun autre jeton.
    if (-not ($ligne -is [string])) { return $false }
    $jetons = Split-CommandLine $ligne
    if ($null -eq $jetons -or $jetons.Count -lt 4) { return $false }
    $ignorer = [StringComparison]::OrdinalIgnoreCase
    if (-not [string]::Equals([IO.Path]::GetFileName($jetons[0]), 'powershell.exe', $ignorer)) { return $false }
    if (-not [string]::Equals($jetons[1], '-NoProfile', $ignorer)) { return $false }
    if (-not [string]::Equals($jetons[2], '-File', $ignorer)) { return $false }
    if (-not [string]::Equals([IO.Path]::GetFileName($jetons[3]), $OBSERVATION_LOOP_SCRIPT, $ignorer)) { return $false }
    $complet = [IO.Path]::GetFullPath([IO.Path]::Combine((Get-Location).ProviderPath, $jetons[3]))
    if (-not [string]::Equals($complet, [IO.Path]::GetFullPath($scriptPath), $ignorer)) { return $false }
    $vus = @{}
    for ($i = 4; $i -lt $jetons.Count; $i += 2) {
        $nom = $jetons[$i]
        $connu = @('-Dossier', '-Accounts', '-Compliance', '-PeriodeMinutes') |
            Where-Object { [string]::Equals($_, $nom, $ignorer) }
        if ($null -eq $connu -or $vus.ContainsKey($connu)) { return $false }
        if ($i + 1 -ge $jetons.Count -or $jetons[$i + 1].Length -eq 0 -or $jetons[$i + 1].StartsWith('-')) {
            return $false
        }
        $vus[$connu] = $true
    }
    return ($vus.ContainsKey('-Dossier') -and $vus.ContainsKey('-Accounts') -and $vus.ContainsKey('-Compliance'))
}

# --- table des processus (C34, C39, C41, D4-bis) --------------------------------------------------------------------

function Get-ProcessTableMotive([object[]]$Table, [string]$Racine, [int]$Soi, [bool]$Leve) {
    # Motif nommé, ou $null si la table permet un passage. Aucune ligne de commande n'est rendue ni écrite.
    $ignorer = [StringComparison]::OrdinalIgnoreCase
    $liste = @($Table)
    foreach ($p in $liste) {
        if ($null -ne $p.CommandLine -and ([string]$p.CommandLine).IndexOf($D12_MODULE, $ignorer) -ge 0) {
            return 'D12_EN_COURS'
        }
        if ($null -ne $p.CommandLine -and ([string]$p.CommandLine).IndexOf($HISTO_MODULE, $ignorer) -ge 0) {
            return 'HISTO_EN_COURS'
        }
    }
    foreach ($p in $liste) {
        $nom = [string]$p.Name
        $coquille = $false
        foreach ($image in $SHELL_IMAGES) {
            if ([string]::Equals($nom, $image, $ignorer)) { $coquille = $true }
        }
        if (-not $coquille) { continue }
        if ([int]$p.ProcessId -eq $Soi) { continue }
        $enfant = ([int]$p.ParentProcessId -eq $Soi)
        if ($null -eq $p.CommandLine) {
            if ($enfant) { return 'LANCEUR_ENFANT_ILLISIBLE' }
            return 'POWERSHELL_ILLISIBLE'
        }
        if (-not $enfant -and ([string]$p.CommandLine).IndexOf($D12_WRAPPER_SCRIPT, $ignorer) -ge 0) {
            return 'D12_EN_COURS'
        }
        if (-not $enfant -and ([string]$p.CommandLine).IndexOf($HISTO_WRAPPER_SCRIPT, $ignorer) -ge 0) {
            return 'HISTO_EN_COURS'
        }
        # Une autre observation : lanceur seul (attente prudentielle, avant tout Python) ou seconde boucle.
        $ligne = [string]$p.CommandLine
        $observe = ($ligne.IndexOf($OBSERVATION_LAUNCH_SCRIPT, $ignorer) -ge 0 -or
            $ligne.IndexOf($OBSERVATION_LOOP_SCRIPT, $ignorer) -ge 0)
        if (-not $enfant -and $observe) { return 'OBSERVATION_EN_COURS' }
    }
    # Même règle que Get-ProjectPythonProcesses du lanceur (D4-bis).
    $prefixe = $Racine.TrimEnd('\') + '\'
    $trouves = New-Object 'System.Collections.Generic.List[object]'
    foreach ($p in $liste) {
        $nom = [string]$p.Name
        if (-not ($nom -like 'python*.exe' -or $nom -like 'pythonw*.exe')) { continue }
        if ([int]$p.ProcessId -eq $Soi) { continue }
        $illisible = ($null -eq $p.CommandLine -and $null -eq $p.ExecutablePath)
        $nomme = ($null -ne $p.CommandLine -and ([string]$p.CommandLine) -like '*traderia*')
        $sousRacine = ($null -ne $p.ExecutablePath -and ([string]$p.ExecutablePath).StartsWith($prefixe, $ignorer))
        if ($illisible -or $nomme -or $sousRacine) { $trouves.Add($p) }
    }
    if ($trouves.Count -eq 0) { return $null }
    foreach ($p in $trouves) {
        if ($null -eq $p.CommandLine) { return 'PROCESSUS_ILLISIBLE' }
    }
    $restants = @(Select-ApiServeNonToleres -processus $trouves.ToArray() -racine $Racine)
    if (-not $Leve) {
        if ($restants.Count -eq 0) { return 'LEVEE_ABSENTE' }
        return 'AUTRE_PROCESSUS_PYTHON'
    }
    if ($restants.Count -eq 0) { return $null }
    foreach ($p in $trouves) {
        if (([string]$p.CommandLine).IndexOf('api serve', $ignorer) -lt 0) { return 'AUTRE_PROCESSUS_PYTHON' }
    }
    if ($trouves.Count -gt $FormeApiServe.Count) { return 'API_EN_SURNOMBRE' }
    return 'API_NON_CONFORME'
}

# --- issue et rapport d'un passage ----------------------------------------------------------------------------------

function Get-IssueVerdict($valeur) {
    # Issue du lanceur, clés et types exacts par genre ; $null si elle n'est pas lisible ainsi.
    if (-not ($valeur -is [System.Collections.Generic.Dictionary[string, object]])) { return $null }
    if (-not $valeur.ContainsKey('issue') -or -not ($valeur['issue'] -is [string])) { return $null }
    $genre = [string]$valeur['issue']
    $communes = @('issue', 'attente_prudentielle_s', 'debut_attente_utc', 'fin_attente_utc')
    if ([string]::Equals($genre, 'refusé', [StringComparison]::Ordinal)) {
        if (-not (Test-JsonKeys $valeur ($communes + @('motif', 'verification', 'processus')))) { return $null }
        if (-not ($valeur['motif'] -is [string]) -or -not ($valeur['verification'] -is [string])) { return $null }
        if (-not ($valeur['attente_prudentielle_s'] -is [long])) { return $null }
        foreach ($cle in @('debut_attente_utc', 'fin_attente_utc')) {
            if ($null -ne $valeur[$cle] -and $null -eq (ConvertTo-UtcInstant $valeur[$cle])) { return $null }
        }
        if (-not ($valeur['processus'] -is [System.Collections.Generic.List[object]])) { return $null }
        foreach ($p in $valeur['processus']) {
            if (-not (Test-JsonKeys $p @('pid', 'image'))) { return $null }
            if (-not ($p['pid'] -is [long]) -or -not ($p['image'] -is [string])) { return $null }
        }
        return [pscustomobject]@{ Genre = 'refusé'; Code = 2; Debut = $null; Fin = $null }
    }
    if ([string]::Equals($genre, 'terminé', [StringComparison]::Ordinal)) {
        $cles = $communes + @('code_sortie', 'debut_utc', 'fin_utc', 'delai_s')
        if (-not (Test-JsonKeys $valeur $cles)) { return $null }
        if (-not ($valeur['code_sortie'] -is [long])) { return $null }
        $code = 0
    } elseif ([string]::Equals($genre, 'interrompu', [StringComparison]::Ordinal)) {
        $cles = $communes + @('code_sortie', 'debut_utc', 'fin_utc', 'delai_s', 'processus_arretes', 'non_arretes',
            'lanceur_termine')
        if (-not (Test-JsonKeys $valeur $cles)) { return $null }
        if ($null -ne $valeur['code_sortie']) { return $null }
        foreach ($cle in @('processus_arretes', 'non_arretes')) {
            if (-not ($valeur[$cle] -is [long])) { return $null }
        }
        if (-not ($valeur['lanceur_termine'] -is [bool])) { return $null }
        $code = 1
    } else {
        return $null
    }
    if (-not ($valeur['delai_s'] -is [long]) -or -not ($valeur['attente_prudentielle_s'] -is [long])) { return $null }
    foreach ($cle in @('debut_attente_utc', 'fin_attente_utc')) {
        if ($null -eq (ConvertTo-UtcInstant $valeur[$cle])) { return $null }
    }
    $debut = ConvertTo-UtcInstant $valeur['debut_utc']
    $fin = ConvertTo-UtcInstant $valeur['fin_utc']
    if ($null -eq $debut -or $null -eq $fin -or $fin -lt $debut) { return $null }
    $codeSortie = $null
    if ($code -eq 0) { $codeSortie = [long]$valeur['code_sortie'] }
    return [pscustomobject]@{ Genre = $genre; Code = $code; Debut = $debut; Fin = $fin; CodeSortie = $codeSortie }
}

function Test-AmountKey($valeur, [int]$profondeur) {
    if ($profondeur -gt 40) { return $true }
    if ($valeur -is [System.Collections.Generic.Dictionary[string, object]]) {
        foreach ($cle in $valeur.Keys) {
            if ($OBSERVATION_AMOUNT_KEYS -contains $cle) { return $true }
            if (Test-AmountKey $valeur[$cle] ($profondeur + 1)) { return $true }
        }
        return $false
    }
    if ($valeur -is [System.Collections.Generic.List[object]]) {
        foreach ($element in $valeur) {
            if (Test-AmountKey $element ($profondeur + 1)) { return $true }
        }
    }
    return $false
}

function Test-ReportAmount($lu) {
    # Clé de montant n'importe où dans le rapport lu, ou dans son texte s'il n'est pas un JSON valide.
    if ($lu.Ok -and (Test-AmountKey $lu.Valeur 0)) { return $true }
    $cles = ($OBSERVATION_AMOUNT_KEYS -join '|')
    return ($lu.Texte -match ('"(' + $cles + ')"\s*:'))
}

function Test-ReportObserved($lu, [string]$provenance) {
    # Prouvé : résultat observé, provenance attendue, compte de démo A et contrôles du rattachement, à l'octet près.
    if (-not $lu.Present -or -not $lu.Ok) { return $false }
    $rapport = $lu.Valeur
    if (-not ($rapport -is [System.Collections.Generic.Dictionary[string, object]])) { return $false }
    $attendu = @{ result = 'observé'; data_origin = $provenance; account = $OBSERVATION_ACCOUNT_LABEL
        controls = $OBSERVED_CONTROLS }
    foreach ($cle in $attendu.Keys) {
        if (-not $rapport.ContainsKey($cle)) { return $false }
        if (-not (Test-OrdinalEqual $rapport[$cle] $attendu[$cle])) { return $false }
    }
    return $true
}

function Format-ExpectedOrigin([string]$provenance) {
    # En mots pour la console, jamais l'étiquette du rapport : un passage simulé ne se lit pas comme une mesure XM.
    if ([string]::Equals($provenance, 'XM_DEMO', [StringComparison]::Ordinal)) { return 'démo XM' }
    if ([string]::Equals($provenance, 'SIMULATED', [StringComparison]::Ordinal)) { return 'simulée' }
    return 'refusée'
}

# --- lanceur expiré (point d) ----------------------------------------------------------------------------------------

function Get-ProcessCreationUtc($p) {
    # Date de création en UTC : DateTime de Win32_Process (heure locale) ou texte ISO à fuseau explicite ; $null sinon.
    if (-not ($p.PSObject.Properties.Name -contains 'CreationDate')) { return $null }
    $valeur = $p.CreationDate
    if ($valeur -is [DateTime]) { return $valeur.ToUniversalTime() }
    return (ConvertTo-UtcInstant $valeur)
}

function Get-ExpiredLauncherTree([object[]]$Table, [int]$Lanceur, [int]$Parent, [DateTime]$Depuis) {
    # Le lanceur du passage, enfant de cette console et né après le départ (aucun PID réutilisé), puis ses
    # descendants nés après ce départ, avec leur profondeur. terminal64.exe et ce qui en descend ne sont jamais retenus.
    $liste = @($Table)
    $retenus = New-Object 'System.Collections.Generic.List[object]'
    foreach ($p in $liste) {
        $ne = Get-ProcessCreationUtc $p
        $sien = [int]$p.ProcessId -eq $Lanceur -and [int]$p.ParentProcessId -eq $Parent
        if ($sien -and $null -ne $ne -and $ne -ge $Depuis) {
            $retenus.Add([pscustomobject]@{ Id = $Lanceur; Nom = [string]$p.Name; Ne = $ne; Profondeur = 0 })
            break
        }
    }
    for ($i = 0; $i -lt $retenus.Count; $i++) {
        $ancetre = $retenus[$i]
        foreach ($p in $liste) {
            if ([int]$p.ParentProcessId -ne $ancetre.Id -or [int]$p.ProcessId -eq $Lanceur) { continue }
            $nom = [string]$p.Name
            if ([string]::Equals($nom, $OBSERVATION_TERMINAL_IMAGE, [StringComparison]::OrdinalIgnoreCase)) { continue }
            $ne = Get-ProcessCreationUtc $p
            if ($null -eq $ne -or $ne -lt $Depuis) { continue }
            $deja = $false
            foreach ($r in $retenus) { if ($r.Id -eq [int]$p.ProcessId) { $deja = $true } }
            if ($deja) { continue }
            $retenus.Add([pscustomobject]@{
                    Id = [int]$p.ProcessId; Nom = [string]$p.Name; Ne = $ne; Profondeur = $ancetre.Profondeur + 1 })
        }
    }
    return $retenus
}

function Stop-ExpiredLauncher([object[]]$Table, [int]$Lanceur, [int]$Parent, [DateTime]$Depuis,
    [scriptblock]$Arreter, [scriptblock]$Attendre, [scriptblock]$LireProcessus) {
    # Les plus profonds d'abord, le lanceur en dernier ; jamais uv lui-même (il sort quand son enfant est arrêté, et
    # l'arrêter laisserait cet enfant orphelin). Puis 10 s d'attente et une table relue : motif nommé, aucune relance.
    $retenus = @(Get-ExpiredLauncherTree -Table $Table -Lanceur $Lanceur -Parent $Parent -Depuis $Depuis)
    $ordre = New-Object 'System.Collections.Generic.List[object]'
    $profondeurMax = 0
    foreach ($r in $retenus) { if ($r.Profondeur -gt $profondeurMax) { $profondeurMax = $r.Profondeur } }
    for ($niveau = $profondeurMax; $niveau -ge 0; $niveau--) {
        foreach ($r in $retenus) { if ($r.Profondeur -eq $niveau) { $ordre.Add($r) } }
    }
    $refus = $false
    foreach ($r in $ordre) {
        if ([string]::Equals($r.Nom, $OBSERVATION_UV_IMAGE, [StringComparison]::OrdinalIgnoreCase)) { continue }
        try { & $Arreter $r.Id } catch { $refus = $true }
    }
    if ($retenus.Count -eq 0) { return 'LANCEUR_VIVANT' }
    & $Attendre $OBSERVATION_STOP_WAIT_SECONDS
    $relue = @(& $LireProcessus)
    foreach ($r in $retenus) {
        foreach ($p in $relue) {
            if ([int]$p.ProcessId -eq $r.Id -and (Get-ProcessCreationUtc $p) -eq $r.Ne) { return 'LANCEUR_NON_ARRETE' }
        }
    }
    if ($refus) { return 'LANCEUR_NON_ARRETE' }
    return 'LANCEUR_VIVANT'
}

# --- lancement d'un passage -----------------------------------------------------------------------------------------

function ConvertTo-QuotedArgument([string]$valeur) {
    if ($valeur.StartsWith('-')) { return $valeur }
    if ($valeur.Length -eq 0 -or $valeur.Contains('"') -or $valeur.EndsWith('\')) { throw 'argument refusé' }
    return '"' + $valeur + '"'
}

function Start-LauncherProcess([string]$lanceur, [string[]]$arguments) {
    # Le seul processus que la boucle démarre : powershell.exe sur le lanceur relu, avec les arguments de D11.
    $liste = @('-NoProfile', '-NonInteractive', '-File', (ConvertTo-QuotedArgument $lanceur))
    foreach ($argument in $arguments) { $liste += (ConvertTo-QuotedArgument $argument) }
    $processus = Start-Process -FilePath 'powershell.exe' -ArgumentList $liste -NoNewWindow -PassThru
    $null = $processus.Handle  # garde le descripteur : le code de sortie reste lisible après la fin
    return $processus
}

function Get-LauncherFingerprint([string]$chemin) {
    # SHA-256 par .NET, sans Get-FileHash : sous 5.1, cette fonction de script vient du module Utility chargé à la
    # demande, introuvable quand un dossier de modules de PowerShell 7 précède celui de Windows dans PSModulePath.
    # Lecture en flux, hachée sans être conservée : la seule lecture complète d'un fichier reste celle des JSON bornés.
    # Absent, verrouillé ou retiré entre-temps : aucune empreinte, donc le refus nommé EMPREINTE_LANCEUR.
    if (-not [IO.File]::Exists($chemin)) { return $null }
    $algorithme = [Security.Cryptography.SHA256]::Create()
    try {
        try {
            $flux = [IO.File]::OpenRead($chemin)
        } catch [IO.IOException], [UnauthorizedAccessException] {
            return $null
        }
        try {
            return [BitConverter]::ToString($algorithme.ComputeHash($flux)).Replace('-', '').ToLowerInvariant()
        } finally {
            $flux.Dispose()
        }
    } finally {
        $algorithme.Dispose()
    }
}

function Get-LoopTime([scriptblock]$Horloge, [ref]$Derniere) {
    # Heure UTC injectée ; $null si elle recule par rapport à la lecture précédente.
    $instant = ([DateTime](& $Horloge)).ToUniversalTime()
    if ($null -ne $Derniere.Value -and $instant -lt $Derniere.Value) { return $null }
    $Derniere.Value = $instant
    return $instant
}

function Format-PassName([DateTime]$instant) {
    $culture = [Globalization.CultureInfo]::InvariantCulture
    return $OBSERVATION_NAME_PREFIX + $instant.ToString("yyyyMMdd'T'HHmmss'Z'", $culture)
}

function Test-PathTaken([string]$chemin) {
    return ([IO.File]::Exists($chemin) -or [IO.Directory]::Exists($chemin))
}

function Get-FolderMotive([string]$dossier, [string]$racine) {
    if ([string]::IsNullOrWhiteSpace($dossier)) { return 'DOSSIER_INVALIDE' }
    $prefixe = $racine.TrimEnd('\') + '\'
    if ($dossier.TrimEnd('\').StartsWith($prefixe, [StringComparison]::OrdinalIgnoreCase)) { return 'DOSSIER_INVALIDE' }
    foreach ($chemin in @($dossier, [IO.Path]::Combine($dossier, $OBSERVATION_IN_PROGRESS_DIR))) {
        if (-not [IO.Directory]::Exists($chemin)) { return 'DOSSIER_INVALIDE' }
        if (([IO.File]::GetAttributes($chemin) -band [IO.FileAttributes]::ReparsePoint) -ne 0) { return 'DOSSIER_LIEN' }
    }
    return $null
}

function New-LoopResult([int]$code, [string]$motif, [int]$passages, [int]$prouves) {
    return [pscustomobject]@{ Code = $code; Motif = $motif; Passages = $passages; Prouves = $prouves }
}

function Format-LoopEnd($resultat, [string]$mots) {
    if ($resultat.Code -eq 0) {
        return ('Boucle d''observation : fin normale après ' + $resultat.Prouves + ' passage(s) prouvé(s) ; ' +
            'provenance attendue : ' + $mots + '.')
    }
    if ($resultat.Code -eq 2) {
        return ('Boucle d''observation : refus de démarrer, motif ' + $resultat.Motif + ' ; rien n''est lancé ; ' +
            'provenance attendue : ' + $mots + '.')
    }
    return ('Boucle d''observation : arrêt définitif, motif ' + $resultat.Motif + ', après ' + $resultat.Passages +
        ' passage(s), dont ' + $resultat.Prouves + ' prouvé(s) ; rien n''est relancé ; provenance attendue : ' +
        $mots + '.')
}

# --- la boucle ------------------------------------------------------------------------------------------------------

function Invoke-ObservationLoop {
    [CmdletBinding()]
    param(
        [string]$Dossier,
        [string]$Accounts,
        [string]$Compliance,
        [string]$PeriodeMinutes,
        [string]$ScriptPath,
        [string]$InvocationName,
        [string]$Racine,
        [string]$Lanceur,
        [string]$EmpreinteLanceur,
        [string]$Reglage,
        [string]$Constat,
        [int]$ProcessusPropre,
        [string]$ProvenanceAttendue,
        [scriptblock]$LireLigneDeCommande = {
            (Get-CimInstance -ClassName Win32_Process -Filter ('ProcessId = ' + $ProcessusPropre)).CommandLine
        },
        [scriptblock]$LireProcessus = { @(Get-CimInstance -ClassName Win32_Process) },
        [scriptblock]$Horloge = { [DateTime]::UtcNow },
        [scriptblock]$Attendre = { param([double]$secondes) Start-Sleep -Seconds ([int]$secondes) },
        [scriptblock]$Lancer = ${function:Start-LauncherProcess},
        [scriptblock]$Deplacer = { param([string]$source, [string]$cible) [IO.File]::Move($source, $cible) },
        [scriptblock]$Ecrire = { param([string]$texte) Write-Host $texte },
        [scriptblock]$Arreter = { param([int]$id) Stop-Process -Id ([int]$id) -Force -ErrorAction Stop }
    )
    $passages = 0
    $prouves = 0
    $resultat = $null
    $leve = $false
    $mots = Format-ExpectedOrigin $ProvenanceAttendue
    $derniere = $null
    try {
        # Démarrage, dans l'ordre du plan : C40, empreinte, constat, réglage, période, dossiers, table.
        # Provenance attendue des rapports : obligatoire, XM_DEMO ou SIMULATED à l'octet près, avant toute lecture.
        if (-not ($OBSERVATION_ORIGINS -ccontains $ProvenanceAttendue)) {
            $resultat = New-LoopResult 2 'PARAMETRE_INVALIDE' 0 0
            return $resultat
        }
        $ligne = & $LireLigneDeCommande
        if ($InvocationName -eq '.' -or -not (Test-ConformingLaunch $ligne $ScriptPath)) {
            $resultat = New-LoopResult 2 'LANCEMENT_NON_CONFORME' 0 0
            return $resultat
        }
        $empreinte = Get-LauncherFingerprint $Lanceur
        if ($EmpreinteLanceur -cnotmatch '^[0-9a-f]{64}$' -or $empreinte -cne $EmpreinteLanceur) {
            $resultat = New-LoopResult 2 'EMPREINTE_LANCEUR' 0 0
            return $resultat
        }
        $motif = Get-RecordMotive $Constat
        if ($null -ne $motif) {
            $resultat = New-LoopResult 2 $motif 0 0
            return $resultat
        }
        $etat = Get-SettingState $Reglage
        if ($etat -eq 'invalide') {
            $resultat = New-LoopResult 2 'REGLAGE_INVALIDE' 0 0
            return $resultat
        }
        $leve = ($etat -eq 'leve')
        $periodeValide = ($PeriodeMinutes -cmatch '^[0-9]{1,3}$' -and [int]$PeriodeMinutes -ge 15 -and
            [int]$PeriodeMinutes -le 240)
        $cheminsValides = ($Accounts.Length -gt 0 -and $Compliance.Length -gt 0 -and -not $Accounts.Contains('"') -and
            -not $Compliance.Contains('"'))
        if (-not $periodeValide -or -not $cheminsValides) {
            $resultat = New-LoopResult 2 'PARAMETRE_INVALIDE' 0 0
            return $resultat
        }
        $periode = [int]$PeriodeMinutes
        $passagesMax = [int][Math]::Floor($OBSERVATION_SESSION_MINUTES / $periode)
        $dossierPlein = $null
        if (-not [string]::IsNullOrWhiteSpace($Dossier)) {
            $dossierPlein = [IO.Path]::GetFullPath([IO.Path]::Combine((Get-Location).ProviderPath, $Dossier))
        }
        $motif = Get-FolderMotive $dossierPlein $Racine
        if ($null -ne $motif) {
            $resultat = New-LoopResult 2 $motif 0 0
            return $resultat
        }
        $enCours = [IO.Path]::Combine($dossierPlein, $OBSERVATION_IN_PROGRESS_DIR)
        # P-ARCH : le dossier final reste sous la limite du lecteur jusqu'à la fin de la session (deux fichiers publiés
        # par passage) ; l'archivage est l'outil du chantier 5, jamais la boucle.
        $entrees = @([IO.Directory]::GetFileSystemEntries($dossierPlein)).Count
        if ($entrees + 2 * $passagesMax -gt $OBSERVATION_DIR_MAX_ENTRIES) {
            $resultat = New-LoopResult 2 'DOSSIER_PLEIN' 0 0
            return $resultat
        }
        $motif = Get-ProcessTableMotive -Table @(& $LireProcessus) -Racine $Racine -Soi $ProcessusPropre -Leve $leve
        if ($null -ne $motif) {
            $resultat = New-LoopResult 2 $motif 0 0
            return $resultat
        }
        $levee = 'non'
        if ($leve) { $levee = 'oui' }
        & $Ecrire ('Boucle d''observation : ' + $passagesMax + ' passage(s) au plus, période ' + $periode +
            ' min ; levée de la règle D11 pour l''API : ' + $levee + ' ; provenance attendue : ' + $mots + '.')

        $debutSession = $null
        $finPrecedente = $null
        for ($rang = 0; $rang -lt $passagesMax; $rang++) {
            if ($rang -gt 0) {
                # Attente au premier plan jusqu'au début prévu, puis contrôles avant le passage.
                $maintenant = Get-LoopTime $Horloge ([ref]$derniere)
                $cible = $debutSession.AddMinutes($periode * $rang)
                if ($null -ne $maintenant) {
                    $secondes = [Math]::Ceiling(($cible - $maintenant).TotalSeconds)
                    if ($secondes -gt 0) { & $Attendre $secondes }
                    $maintenant = Get-LoopTime $Horloge ([ref]$derniere)
                }
                if ($null -eq $maintenant -or $maintenant -lt $cible.AddSeconds(-1)) {
                    $resultat = New-LoopResult 3 'HORLOGE_RECULE' $passages $prouves
                    return $resultat
                }
                $table = @(& $LireProcessus)
                $motif = Get-ProcessTableMotive -Table $table -Racine $Racine -Soi $ProcessusPropre -Leve $leve
                if ($null -ne $motif) {
                    $resultat = New-LoopResult 3 $motif $passages $prouves
                    return $resultat
                }
                if ((Get-LauncherFingerprint $Lanceur) -cne $EmpreinteLanceur) {
                    $resultat = New-LoopResult 3 'EMPREINTE_LANCEUR' $passages $prouves
                    return $resultat
                }
            }
            $debutPassage = Get-LoopTime $Horloge ([ref]$derniere)
            if ($null -eq $debutPassage) {
                $resultat = New-LoopResult 3 'HORLOGE_RECULE' $passages $prouves
                return $resultat
            }
            if ($rang -eq 0) { $debutSession = $debutPassage }
            # Borne de la session : aucun passage ne commence s'il ne peut pas finir dans les 480 minutes (fin normale).
            $finAuPlusTard = $debutPassage.AddSeconds($OBSERVATION_PASS_BOUND_SECONDS)
            if ($finAuPlusTard -gt $debutSession.AddMinutes($OBSERVATION_SESSION_MINUTES)) {
                $resultat = New-LoopResult 0 'BORNE_DE_DUREE' $passages $prouves
                return $resultat
            }
            $nom = Format-PassName $debutPassage
            $rapport = [IO.Path]::Combine($enCours, $nom + '.json')
            $issue = [IO.Path]::Combine($enCours, $nom + '.issue.json')
            $erreurs = [IO.Path]::Combine($enCours, $nom + '.stderr.txt')
            if ((Test-PathTaken $rapport) -or (Test-PathTaken $issue) -or (Test-PathTaken $erreurs)) {
                $resultat = New-LoopResult 3 'NOM_PROVISOIRE_PRIS' $passages $prouves
                return $resultat
            }

            # Un passage : le lanceur, attendu jusqu'à sa sortie (borne de 240 s), jamais deux à la fois.
            $arguments = @('-Accounts', $Accounts, '-Compliance', $Compliance, '-Rapport', $rapport)
            if ($leve) { $arguments += '-TolererApiServe' }
            $passages++
            $processus = & $Lancer $Lanceur $arguments
            if (-not $processus.WaitForExit($OBSERVATION_PASS_BOUND_SECONDS * 1000)) {
                # Au-delà de 240 s : le lanceur et ses descendants nés après le départ du passage, arrêt définitif.
                $table = @(& $LireProcessus)
                $motif = Stop-ExpiredLauncher -Table $table -Lanceur ([int]$processus.Id) -Parent $ProcessusPropre `
                    -Depuis $debutPassage -Arreter $Arreter -Attendre $Attendre -LireProcessus $LireProcessus
                $resultat = New-LoopResult 3 $motif $passages $prouves
                return $resultat
            }
            $codeLanceur = [int]$processus.ExitCode
            if ($null -eq (Get-LoopTime $Horloge ([ref]$derniere))) {
                $resultat = New-LoopResult 3 'HORLOGE_RECULE' $passages $prouves
                return $resultat
            }

            # Lecture de l'issue et du rapport, avant toute publication.
            $luIssue = Read-SmallJson $issue
            if (-not $luIssue.Present) {
                $resultat = New-LoopResult 3 'ISSUE_ABSENTE' $passages $prouves
                return $resultat
            }
            $luRapport = Read-SmallJson $rapport
            if ($luRapport.Present -and $null -eq $luRapport.Texte) {
                $resultat = New-LoopResult 3 'RAPPORT_ILLISIBLE' $passages $prouves
                return $resultat
            }
            if ($luRapport.Present -and (Test-ReportAmount $luRapport)) {
                $resultat = New-LoopResult 3 'MONTANT_DANS_LE_RAPPORT' $passages $prouves
                return $resultat
            }
            $verdict = $null
            if ($luIssue.Ok) { $verdict = Get-IssueVerdict $luIssue.Valeur }
            $motif = $null
            $nomFinal = $nom
            if ($null -eq $verdict) {
                $motif = 'ISSUE_ILLISIBLE'
            } elseif ($codeLanceur -ne $verdict.Code) {
                $motif = 'CODE_INCOHERENT'
            } elseif ($verdict.Code -eq 2) {
                $motif = 'PASSAGE_REFUSE'
            } elseif ($null -ne $finPrecedente -and $verdict.Debut -lt $finPrecedente) {
                $motif = 'FIN_RECULE'
            } else {
                $nomFinal = Format-PassName $verdict.Debut
                if ($verdict.Code -eq 1) {
                    $motif = 'PASSAGE_INTERROMPU'
                } elseif ($verdict.CodeSortie -ne 0 -or -not (Test-ReportObserved $luRapport $ProvenanceAttendue)) {
                    $motif = 'PASSAGE_NON_PROUVE'
                }
            }

            # Publication : le rapport d'abord, puis l'issue, qui marque la fin du passage ; jamais d'écrasement.
            $rapportFinal = [IO.Path]::Combine($dossierPlein, $nomFinal + '.json')
            $issueFinale = [IO.Path]::Combine($dossierPlein, $nomFinal + '.issue.json')
            if ((Test-PathTaken $rapportFinal) -or (Test-PathTaken $issueFinale)) {
                $resultat = New-LoopResult 3 'NOM_FINAL_PRIS' $passages $prouves
                return $resultat
            }
            try {
                if ($luRapport.Present) { & $Deplacer $rapport $rapportFinal }
                & $Deplacer $issue $issueFinale
            } catch {
                $resultat = New-LoopResult 3 'DEPLACEMENT_ECHOUE' $passages $prouves
                return $resultat
            }
            if ($null -ne $motif) {
                $resultat = New-LoopResult 3 $motif $passages $prouves
                return $resultat
            }
            $prouves++
            $finPrecedente = $verdict.Fin
            & $Ecrire ('Passage ' + $passages + ' : prouvé.')
        }
        $resultat = New-LoopResult 0 'BORNE_DE_DUREE' $passages $prouves
        return $resultat
    } catch {
        # Un doute : arrêt définitif, motif nommé ; ni le message ni la pile ne sont montrés (chemins possibles).
        $code = 2
        if ($passages -gt 0) { $code = 3 }
        $resultat = New-LoopResult $code 'EXCEPTION_BOUCLE' $passages $prouves
        return $resultat
    } finally {
        if ($null -ne $resultat) { & $Ecrire (Format-LoopEnd $resultat $mots) }
    }
}

Export-ModuleMember -Function Invoke-ObservationLoop
