# Captures of the screens actually implemented, for the owner's review (milestone 4.1).
# Uses the Edge already installed on the machine in headless mode (no browser download) against the local dev or
# preview server. Output: docs/ui/captures/<name>-<theme>-<width>.png
param(
  [string]$BaseUrl = "http://127.0.0.1:5173",
  [string]$OutDir = (Join-Path $PSScriptRoot "..\..\docs\ui\captures")
)
$ErrorActionPreference = "Stop"
$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") |
  Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $edge) { throw "Microsoft Edge not found" }
New-Item -ItemType Directory -Force $OutDir | Out-Null
$profile = Join-Path $env:TEMP "traderia-capture-profile"

$screens = @(
  @{ name = "01-vue-ensemble"; path = "/" },
  @{ name = "02-comparaison-abc"; path = "/traders" },
  @{ name = "03-positions"; path = "/trading" },
  @{ name = "03b-performances"; path = "/trading?tab=performance" },
  @{ name = "04-decisions"; path = "/decisions?id=d-1042" },
  @{ name = "05-conversation"; path = "/conversation" },
  @{ name = "06-research-lab"; path = "/lab" },
  @{ name = "07-intelligence"; path = "/intelligence" },
  @{ name = "08-modeles"; path = "/models" },
  @{ name = "09-couts"; path = "/costs" },
  @{ name = "10-risques"; path = "/risk" },
  @{ name = "11-mandats"; path = "/mandates" },
  @{ name = "12-audit"; path = "/audit" },
  @{ name = "13-systeme"; path = "/system" },
  @{ name = "14-preferences"; path = "/settings" },
  @{ name = "15-design-system"; path = "/design-system" }
)
$variants = @(
  @{ theme = "sombre"; width = 1440; height = 1000; dark = $true },
  @{ theme = "clair"; width = 1440; height = 1000; dark = $false }
)
# No phone width here: headless Edge enforces a minimum window width of about 500 px, so a "390 px" capture is
# cropped rather than laid out at 390 px. Phone captures (*-375.jpg) are taken in a viewport emulated at 375 px.

foreach ($v in $variants) {
  foreach ($s in $screens) {
    $file = Join-Path $OutDir ("{0}-{1}-{2}.png" -f $s.name, $v.theme, $v.width)
    $edgeArgs = @("--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run", "--user-data-dir=$profile",
      "--window-size=$($v.width),$($v.height)", "--virtual-time-budget=4000", "--screenshot=$file")
    if ($v.dark) { $edgeArgs += "--force-dark-mode" }
    $edgeArgs += "$BaseUrl$($s.path)"
    # Start-Process: Edge logs harmless diagnostics on stderr, which Windows PowerShell would turn into errors.
    Start-Process -FilePath $edge -ArgumentList $edgeArgs -Wait -WindowStyle Hidden
    Write-Output ("{0} ({1:N0} kB)" -f (Split-Path $file -Leaf), ((Get-Item $file).Length / 1KB))
  }
}
