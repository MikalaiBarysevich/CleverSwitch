# Edge and swipe setup for scripts/windows/install.bat.
#
# Prompts for each gesture independently, then writes or appends its section to
# %USERPROFILE%\.config\cleverswitch\config.yaml. Windows needs nothing else: Raw Input is always available.
# Writes UTF-8 without a BOM (harmless either way, but keeps the file plain).

$ErrorActionPreference = "Stop"
$ConfigPath = Join-Path $env:USERPROFILE ".config\cleverswitch\config.yaml"
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

# Read-Host needs a console; when stdin is redirected (a script or a test driving the wizard) read the line.
function Read-Answer([string]$Prompt) {
    if ([Console]::IsInputRedirected) {
        Write-Host "$Prompt"
        $line = [Console]::In.ReadLine()
        if ($null -eq $line) { return "" }
        return $line
    }
    return "$(Read-Host "$Prompt")"
}

function Ask-YesNo([string]$Prompt) {
    while ($true) {
        $answer = (Read-Answer "$Prompt [y/n]").ToLower()
        switch ($answer) {
            { $_ -in @("y", "yes") } { return $true }
            { $_ -in @("n", "no", "") } { return $false }
            default { Write-Host "Please answer y or n." }
        }
    }
}

function Ask-Modifier {
    Write-Host "Modifier to hold:"
    Write-Host "  1) ctrl"
    Write-Host "  2) alt"
    Write-Host "  3) shift"
    Write-Host "  4) meta"
    while ($true) {
        $answer = (Read-Answer "Choose 1-4 [1]").Trim()
        switch ($answer) {
            { $_ -in @("", "1") } { return "ctrl" }
            "2" { return "alt" }
            "3" { return "shift" }
            "4" { return "meta" }
            default { Write-Host "Choose 1, 2, 3 or 4." }
        }
    }
}

function Ask-Host([string]$Label) {
    while ($true) {
        $value = (Read-Answer "$Label -> host 1-3 (Enter to skip)").Trim()
        if ($value -eq "") { return "" }
        if ($value -in @("1", "2", "3")) { return $value }
        Write-Host "Host must be 1, 2, 3 or empty."
    }
}

function Ask-Distance {
    while ($true) {
        $value = (Read-Answer "Swipe distance in mouse counts (1-100000, higher means farther) [200]").Trim()
        if ($value -eq "") { return 200 }
        if ($value -cmatch '^([1-9][0-9]{0,4}|100000)$') { return [int]$value }
        Write-Host "Enter a whole number from 1 to 100000."
    }
}

function Write-Gesture([string]$Key, [string]$Title, [string[]]$Lines) {
    $directory = Split-Path -Parent $ConfigPath
    [System.IO.Directory]::CreateDirectory($directory) | Out-Null
    $all = @()
    if (Test-Path -LiteralPath $ConfigPath) {
        $all = [System.IO.File]::ReadAllLines($ConfigPath, $Utf8NoBom)
    }
    $sections = @($all | Where-Object { $_.StartsWith("${Key}:") }).Count
    if ($sections -eq 0) {
        $text = ($Lines -join "`r`n") + "`r`n"
        if ($all.Count) {
            [System.IO.File]::AppendAllText($ConfigPath, "`r`n# $Title (added by the installer)`r`n$text", $Utf8NoBom)
        } else {
            [System.IO.File]::WriteAllText($ConfigPath, "# CleverSwitch configuration (created by the installer)`r`n$text", $Utf8NoBom)
        }
        Write-Host "==> $Key written to $ConfigPath"
        return
    }
    if ($sections -gt 1) {
        Write-Host "==> $ConfigPath has $sections $Key sections; replacing all of them with one."
    }
    if (-not (Ask-YesNo "$Key is already configured in $ConfigPath. Replace it?")) {
        Write-Host "==> Kept the existing $Key section."
        return
    }

    # Replace top-level sections only, keeping comments and unrelated config. A section runs until the next
    # column-zero non-comment, non-blank line (or EOF), so comments inside it do not end the skip.
    $result = New-Object System.Collections.Generic.List[string]
    $written = $false
    $skipping = $false
    $comments = New-Object System.Collections.Generic.List[string]
    foreach ($line in $all) {
        if ($line.StartsWith("${Key}:")) {
            if (-not $written) {
                foreach ($newLine in $lines) { $result.Add($newLine) }
                $written = $true
            }
            $skipping = $true
            continue
        }
        if ($skipping) {
            if ($line -match '^\s*#') {
                $comments.Add($line)
                continue
            }
            if ($line -match '^\s' -or $line -eq "") { continue }
            $skipping = $false
            $result.Add("")
            foreach ($comment in $comments) { $result.Add($comment) }
            $comments.Clear()
        }
        $result.Add($line)
    }
    if ($comments.Count) {
        $result.Add("")
        foreach ($comment in $comments) { $result.Add($comment) }
    }
    [System.IO.File]::WriteAllLines($ConfigPath, $result, $Utf8NoBom)
    Write-Host "==> $Key replaced in $ConfigPath"
}

if (Ask-YesNo "Configure edge switch (switch hosts by holding a modifier at a screen edge)?") {
    $modifier = Ask-Modifier
    $edges = @()
    foreach ($edge in @("Left", "Right", "Top", "Bottom")) {
        $target = Ask-Host "$edge edge"
        if ($target) { $edges += "    $($edge.ToLowerInvariant()): $target" }
    }
    if ($edges.Count) {
        $lines = @("edge_switch:", "  enabled: true", "  modifier: $modifier", "  edges:") + $edges
        Write-Gesture "edge_switch" "Edge switch" $lines
    } else {
        Write-Host "==> No edge was mapped; configuration unchanged."
    }
} else {
    Write-Host "==> Skipped. See docs/features/edge-switch.md to set it up later."
}

if (Ask-YesNo "Configure swipe switch (hold a modifier and move the mouse to switch hosts)?") {
    Write-Host "Edge and swipe can share a modifier. Both can trigger during one hold."
    $modifier = Ask-Modifier
    $distance = Ask-Distance
    $directions = @()
    foreach ($direction in @("left", "right", "up", "down")) {
        $target = Ask-Host "Swipe $direction"
        if ($target) { $directions += "    ${direction}: $target" }
    }
    if ($directions.Count) {
        $lines = @("swipe_switch:", "  enabled: true", "  modifier: $modifier",
                   "  distance_counts: $distance", "  directions:") + $directions
        Write-Gesture "swipe_switch" "Swipe switch" $lines
    } else {
        Write-Host "==> No swipe direction was mapped; configuration unchanged."
    }
} else {
    Write-Host "==> Skipped. See docs/features/swipe-switch.md to set it up later."
}
exit 0
