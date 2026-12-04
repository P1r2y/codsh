param([Parameter(Mandatory)][string]$Base, [Parameter(Mandatory)][string]$Runtime)
$ErrorActionPreference = 'Stop'
$integration = Get-Content -LiteralPath (Join-Path $Base 'shortcut-integration.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$path = [IO.Path]::GetFullPath($integration.path)
if ([IO.Path]::GetExtension($path) -ne '.lnk' -or !(Test-Path -LiteralPath $path -PathType Leaf) -or
    !(Test-Path -LiteralPath $integration.backup -PathType Leaf)) { return }

$runtimes = [IO.Path]::GetFullPath((Join-Path $Base 'runtimes')) + '\'
$target = [IO.Path]::GetFullPath((Join-Path $Runtime 'ChatGPT.exe'))
if (!$target.StartsWith($runtimes, [StringComparison]::OrdinalIgnoreCase) -or
    !(Test-Path -LiteralPath $target -PathType Leaf)) { throw 'Invalid runtime target' }

$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($path)
$previous = $link.TargetPath
$script = [regex]::Escape((Join-Path $Base 'Start-CodexUsageUI.ps1'))
$fromScript = ([IO.Path]::GetFileName($previous) -eq 'powershell.exe') -and
              ($link.Arguments -match ('(?:^|\s)-File\s+(?:"' + $script + '"|' + $script + ')\s*$'))
$fromRuntime = $previous.StartsWith($runtimes, [StringComparison]::OrdinalIgnoreCase) -and
               ([IO.Path]::GetFileName($previous) -eq 'ChatGPT.exe')
if (!$fromScript -and !$fromRuntime) { return }
if ($previous -eq $target -and $link.WorkingDirectory -eq $Runtime -and $link.WindowStyle -eq 1) { return }

$temporary = Join-Path (Split-Path $path) ('.codsh-' + [guid]::NewGuid().ToString('N') + '.lnk')
try {
    [IO.File]::Copy($path, $temporary)
    $updated = $shell.CreateShortcut($temporary)
    if ($fromScript) { $updated.Arguments = '' }
    $updated.TargetPath = $target
    $updated.WorkingDirectory = $Runtime
    $updated.WindowStyle = 1
    $updated.Save()
    [IO.File]::Replace($temporary, $path, [System.Management.Automation.Language.NullString]::Value)
} finally {
    if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
}
