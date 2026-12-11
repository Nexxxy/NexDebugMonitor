# kill.ps1 — debugMonitor-Daemon auf dem HTTP-Port beenden (Windows PowerShell 5.1).
#
# Aufruf:  kill.bat
#          (oder: powershell -NoProfile -ExecutionPolicy Bypass -File kill.ps1)
#
# Windows-Gegenstück zu kill.sh, gleiches Verhalten ohne Git Bash.
#
# Umgebung:
#   DBGMON_HTTP_PORT   HTTP-Port des Daemons (Standard 3333)
#
# Ermittelt den Prozess, der auf 127.0.0.1:<port> lauscht (netstat), geht dessen
# Elternkette hoch (python -> dbgmon.exe -> uv.exe, wie von `uv run` erzeugt) und
# beendet den obersten Prozess samt Kindern per taskkill /T /F — alle Projekte des
# Daemons zugleich. Beendet wird nur ein dbgmon-Prozess: erkannt an der Kommandozeile
# oder daran, dass der Port auf GET /api/status mit {"version", "projects": […]} antwortet.
# Per Doppelklick gestartet (Elternprozess explorer.exe), wartet das Fenster am Ende
# auf einen Tastendruck.

$ErrorActionPreference = 'Stop'

$ScriptArgs = @($args)
$WaitS = 5

# ---------------------------------------------------------------- Ausgabe

# Ausgabe als UTF-8 (Umlaute, Gedankenstriche auch bei Umleitung in Datei/Pipe);
# die vorherige Codepage stellt Exit-Kill wieder her.
$script:PrevOutputEncoding = $null
try {
    $script:PrevOutputEncoding = [Console]::OutputEncoding
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
} catch {
    $script:PrevOutputEncoding = $null
}

function Write-Out([string]$Text) { [Console]::Out.WriteLine($Text) }
function Write-ErrLine([string]$Text) { [Console]::Error.WriteLine($Text) }

# Per Doppelklick gestartet? Dann ist cmd.exe (kill.bat) der Elternprozess und
# explorer.exe dessen Elternprozess.
function Test-StartedFromExplorer {
    if ($ScriptArgs.Count -gt 0) { return $false }
    try {
        $me = Get-CimInstance Win32_Process -Filter "ProcessId=$PID"
        $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($me.ParentProcessId)"
        if (-not $parent -or $parent.Name -ne 'cmd.exe') { return $false }
        $grand = Get-CimInstance Win32_Process -Filter "ProcessId=$($parent.ParentProcessId)"
        return [bool]($grand -and $grand.Name -eq 'explorer.exe')
    } catch {
        return $false
    }
}

function Exit-Kill([int]$Code) {
    if (Test-StartedFromExplorer) {
        Write-Out ''
        & cmd.exe /c pause
    }
    if ($script:PrevOutputEncoding) {
        try { [Console]::OutputEncoding = $script:PrevOutputEncoding } catch { }
    }
    exit $Code
}

trap {
    Write-ErrLine "Fehler: $($_.Exception.Message)"
    Exit-Kill 1
}

# ---------------------------------------------------------------- Hilfsfunktionen

$HttpPort = if ($env:DBGMON_HTTP_PORT) { $env:DBGMON_HTTP_PORT } else { '3333' }
if ($HttpPort -notmatch '^[1-9][0-9]{0,4}$' -or [int]$HttpPort -gt 65535) {
    Write-ErrLine "Fehler: DBGMON_HTTP_PORT ist kein gültiger Port: $HttpPort"
    Exit-Kill 2
}

# PIDs der Prozesse, die auf dem Port lauschen (sprachunabhängig über die leere Gegenadresse)
function Get-ListenPids {
    $found = foreach ($line in @(& netstat.exe -ano)) {
        $f = @($line.Trim() -split '\s+')
        if ($f.Count -ge 5 -and $f[0] -eq 'TCP' -and $f[1].EndsWith(":$HttpPort") -and
            ($f[2] -eq '0.0.0.0:0' -or $f[2] -eq '[::]:0')) {
            [int]$f[4]
        }
    }
    return @($found | Sort-Object -Unique)
}

function Test-ProcessAlive([int]$Id) {
    return [bool](Get-Process -Id $Id -ErrorAction SilentlyContinue)
}

# Antwortet der Port als dbgmon? (Fallback, falls die Kommandozeile kein „dbgmon“ enthält)
function Test-DbgmonStatus {
    try {
        $req = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:$HttpPort/api/status")
        $req.Proxy = $null
        $req.Timeout = 2000
        $req.ReadWriteTimeout = 2000
        $resp = $req.GetResponse()
        try {
            $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
            $json = $reader.ReadToEnd() | ConvertFrom-Json
        } finally {
            $resp.Close()
        }
        return [bool]($json -and $json.PSObject.Properties['projects'])
    } catch {
        return $false
    }
}

# ---------------------------------------------------------------- Prozesse ermitteln

$pids = Get-ListenPids
if ($pids.Count -eq 0) {
    Write-Out "Kein Daemon auf Port $HttpPort — nichts zu tun."
    Exit-Kill 0
}

# Je lauschendem Prozess: Name, oberster Prozess der Kette uv/dbgmon/python, Kette,
# ob irgendwo in der Kette „dbgmon“ in der Kommandozeile steht
$tree = @()
foreach ($id in $pids) {
    $cur = Get-CimInstance Win32_Process -Filter "ProcessId=$id"
    if (-not $cur) { continue }
    $leaf = $cur.Name
    $chain = @([int]$cur.ProcessId)
    $isDbg = [bool]($cur.CommandLine -match 'dbgmon')
    while ($true) {
        $par = Get-CimInstance Win32_Process -Filter "ProcessId=$($cur.ParentProcessId)"
        if ($par -and $par.Name -match '^(uv|dbgmon|python[0-9.]*w?)\.exe$' -and $par.CreationDate -le $cur.CreationDate) {
            $cur = $par
            $chain += [int]$cur.ProcessId
            if ($cur.CommandLine -match 'dbgmon') { $isDbg = $true }
        } else {
            break
        }
    }
    $tree += [pscustomobject]@{
        Pid = [int]$id; Leaf = $leaf; Root = [int]$cur.ProcessId; RootName = $cur.Name
        IsDbg = $isDbg; Chain = $chain
    }
}

if ($tree.Count -eq 0) {
    Write-Out "Prozess auf Port $HttpPort nicht mehr gefunden."
}

$statusOk = Test-DbgmonStatus

# ---------------------------------------------------------------- Beenden

$rc = 0
$killed = @()
foreach ($t in $tree) {
    if ($t.Leaf -notmatch '^python[0-9.]*w?\.exe$' -or (-not $t.IsDbg -and -not $statusOk)) {
        Write-ErrLine "Warnung: Auf Port $HttpPort lauscht $($t.Leaf) (PID $($t.Pid)) — kein dbgmon-Daemon, nicht beendet."
        $rc = 1
        continue
    }
    Write-Out "Beende $($t.RootName) (PID $($t.Root)) mit Kindern — lauschend: $($t.Leaf) (PID $($t.Pid)), Kette: $($t.Chain -join ' <- ')"
    $out = & taskkill.exe /PID $t.Root /T /F 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-ErrLine "Fehler: taskkill PID $($t.Root) fehlgeschlagen: $(($out | ForEach-Object { [string]$_ }) -join ' ')"
        $rc = 1
    }
    $killed += $t.Chain
}

# Warten, bis der Port frei ist (nur wenn etwas beendet wurde)
$watch = [System.Diagnostics.Stopwatch]::StartNew()
while ($killed.Count -gt 0 -and (Get-ListenPids).Count -gt 0 -and $watch.Elapsed.TotalSeconds -lt $WaitS) {
    Start-Sleep -Milliseconds 500
}

$left = @($killed | Where-Object { Test-ProcessAlive $_ })
if ($left.Count -gt 0) {
    Write-ErrLine "Fehler: Prozesse laufen noch: $($left -join ' ')"
    $rc = 1
}

$still = Get-ListenPids
if ($still.Count -gt 0) {
    Write-ErrLine "Fehler: Port $HttpPort ist weiterhin belegt (PID $($still -join ' '))."
    Exit-Kill 1
}
Write-Out "Port $HttpPort ist frei."
Exit-Kill $rc
