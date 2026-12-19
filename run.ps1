# run.ps1 — start the debugMonitor daemon detached and open the web UI (Windows PowerShell 5.1).
#
# Usage:  run.bat [COMx|loop://] [baud]
#         (or: powershell -NoProfile -ExecutionPolicy Bypass -File run.ps1 [COMx|loop://] [baud])
#
# Windows counterpart of run.sh, same behavior without Git Bash.
#
# Environment:
#   DBGMON_HTTP_PORT   HTTP port of the daemon (default 3333)
#   DBGMON_DB          path of the history database (optional, default %LOCALAPPDATA%)
#   DBGMON_PROJECT     project the COM port and baud rate apply to (default: default)
#   DBGMON_NO_BROWSER  =1: do not open the browser
#   DBGMON_AUTO_PORTS  =off: do not open the ports of known board chips automatically
#                      (only fixed ports of projects)
#   DBGMON_IGNORE_PORTS  comma list of ports (COM7) and VID:PID (1A86:7523) that are
#                      never opened automatically
#
# The COM port argument is optional: without it the daemon finds boards on any port of
# a known USB serial chip; with it the port is fixed for the project.
# COM port and baud rate apply to the project from DBGMON_PROJECT, otherwise to the
# project "default"; it is created if missing. Without arguments every project keeps
# its stored configuration (more projects: dbgmon project add).
# If a daemon is already running on the port, it is not restarted; a given COM port
# or baud rate is then set via PATCH /api/projects/<project>
# (if the project is missing, POST /api/projects creates it).
# Finally the script shows the state of all projects (GET /api/status).
# Logs of the started daemon: data/server.log, data/server.err.log
# (for an HTTP port other than 3333: data/server-<port>.log, data/server-<port>.err.log)
# When started by double-click (parent process explorer.exe), the window waits for a
# key press at the end.

$ErrorActionPreference = 'Stop'

$Root = $PSScriptRoot
$ScriptArgs = @($args)
$WaitS = 15

# ---------------------------------------------------------------- Ausgabe

# Ausgabe als UTF-8 (Umlaute, Gedankenstriche auch bei Umleitung in Datei/Pipe);
# die vorherige Codepage stellt Exit-Run wieder her.
$script:PrevOutputEncoding = $null
try {
    $script:PrevOutputEncoding = [Console]::OutputEncoding
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
} catch {
    $script:PrevOutputEncoding = $null
}

function Write-Out([string]$Text) { [Console]::Out.WriteLine($Text) }
function Write-ErrLine([string]$Text) { [Console]::Error.WriteLine($Text) }

# Per Doppelklick gestartet? Dann ist cmd.exe (run.bat) der Elternprozess und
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

function Exit-Run([int]$Code) {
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
    Write-ErrLine "Error: $($_.Exception.Message)"
    Exit-Run 1
}

# ---------------------------------------------------------------- Hilfsfunktionen

# Umgebungsvariablen, deren Namen sich nur in der Groß-/Kleinschreibung unterscheiden
# (aus Git Bash z. B. LANG und lang), auf eine reduzieren — die großgeschriebene, sonst
# die erste. Start-Process mit Umleitung kopiert die Umgebung in ein case-insensitives
# Wörterbuch und bricht bei solchen Doppeln ab („Das Element wurde bereits hinzugefügt“).
function Repair-EnvironmentCase {
    $all = [Environment]::GetEnvironmentVariables()
    $groups = @{}
    foreach ($name in $all.Keys) {
        $key = $name.ToLowerInvariant()
        if (-not $groups.ContainsKey($key)) { $groups[$key] = New-Object System.Collections.Generic.List[string] }
        $groups[$key].Add($name)
    }
    foreach ($names in $groups.Values) {
        if ($names.Count -lt 2) { continue }
        $sorted = @($names | Sort-Object -CaseSensitive)
        $keep = $sorted | Where-Object { $_ -ceq $_.ToUpperInvariant() } | Select-Object -First 1
        if (-not $keep) { $keep = $sorted[0] }
        $value = $all[$keep]
        # Die Windows-Umgebungsfunktionen arbeiten case-insensitiv: jeder Aufruf
        # entfernt einen Eintrag der Gruppe, danach wird der behaltene neu gesetzt.
        foreach ($name in $names) { [Environment]::SetEnvironmentVariable($name, $null) }
        [Environment]::SetEnvironmentVariable($keep, $value)
    }
}

# HTTP-Anfrage; Body wird als UTF-8 gesendet, die Antwort als UTF-8 gelesen
# (Invoke-RestMethod in 5.1 liest JSON ohne charset als ISO-8859-1).
# Ergebnis: @{ Code = <HTTP-Status, 0 bei Verbindungsfehler>; Body = <Text> }
function Invoke-DbgHttp([string]$Method, [string]$Url, [string]$Body = $null, [int]$TimeoutSec = 2) {
    $req = [System.Net.HttpWebRequest]::Create($Url)
    $req.Method = $Method
    $req.Proxy = $null
    $req.Timeout = $TimeoutSec * 1000
    $req.ReadWriteTimeout = $TimeoutSec * 1000
    $req.ServicePoint.Expect100Continue = $false
    $resp = $null
    try {
        if ($null -ne $Body -and $Body -ne '') {
            $bytes = [System.Text.Encoding]::UTF8.GetBytes($Body)
            $req.ContentType = 'application/json; charset=utf-8'
            $req.ContentLength = $bytes.Length
            $stream = $req.GetRequestStream()
            try { $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Close() }
        }
        $resp = $req.GetResponse()
    } catch {
        $ex = $_.Exception
        while ($ex -and -not ($ex -is [System.Net.WebException])) { $ex = $ex.InnerException }
        if ($ex -and $ex.Response) {
            $resp = $ex.Response
        } else {
            $msg = if ($ex) { $ex.Message } else { $_.Exception.Message }
            return @{ Code = 0; Body = $msg }
        }
    }
    try {
        $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
        $text = $reader.ReadToEnd()
        $reader.Close()
        return @{ Code = [int]$resp.StatusCode; Body = $text }
    } finally {
        $resp.Close()
    }
}

# GET /api/status als Objekt, $null wenn der Daemon nicht (erfolgreich) antwortet
function Get-DaemonStatus {
    $r = Invoke-DbgHttp 'GET' $StatusUrl
    if ($r.Code -ne 200) { return $null }
    try { return ($r.Body | ConvertFrom-Json) } catch { return $null }
}

function Get-Field($Obj, [string]$Name) {
    if ($null -eq $Obj) { return $null }
    $prop = $Obj.PSObject.Properties[$Name]
    if ($prop) { return $prop.Value }
    return $null
}

# JSON-Wert wie in run.sh: Strings ohne Anführungszeichen, null als „null“
function Format-Value($Value) {
    if ($null -eq $Value) { return 'null' }
    return [string]$Value
}

# Zustand aller Projekte aus GET /api/status ({"version": …, "projects": [Project, …]})
function Write-Status($Status) {
    $projects = @(Get-Field $Status 'projects' | Where-Object { $null -ne $_ })
    foreach ($p in $projects) {
        Write-Out ('Project {0}: {1}, port: {2}, baud: {3}' -f (Format-Value (Get-Field $p 'name')),
            (Format-Value (Get-Field $p 'state')), (Format-Value (Get-Field $p 'port')),
            (Format-Value (Get-Field $p 'baud')))
        $err = Get-Field $p 'last_error'
        if ($null -ne $err -and [string]$err -ne '') {
            Write-Out "  Last error: $err"
        }
    }
    if ($projects.Count -eq 0) {
        Write-Out 'No projects (create one: uv run dbgmon project add NAME).'
    }
}

function Open-Browser {
    if ($env:DBGMON_NO_BROWSER -eq '1') {
        Write-Out "Web UI: $Url (browser not opened)"
        return
    }
    Write-Out "Web UI: $Url"
    try {
        Start-Process -FilePath $Url -ErrorAction Stop
    } catch {
        Write-Out 'Note: could not open the browser — please open the address manually.'
    }
}

# Argument für eine Windows-Kommandozeile quoten (Regeln der C-Laufzeit):
# Start-Process fügt -ArgumentList-Elemente in 5.1 nur mit Leerzeichen zusammen.
function ConvertTo-WinArg([string]$Arg) {
    if ($Arg -ne '' -and $Arg -notmatch '[\s"]') { return $Arg }
    $bs = [char]'\'
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append([char]'"')
    $backslashes = 0
    foreach ($ch in $Arg.ToCharArray()) {
        if ($ch -eq $bs) {
            $backslashes++
            continue
        }
        if ($ch -eq [char]'"') {
            [void]$sb.Append($bs, 2 * $backslashes + 1)
        } elseif ($backslashes -gt 0) {
            [void]$sb.Append($bs, $backslashes)
        }
        $backslashes = 0
        [void]$sb.Append($ch)
    }
    [void]$sb.Append($bs, 2 * $backslashes)
    [void]$sb.Append([char]'"')
    return $sb.ToString()
}

# Text als PowerShell-String in einfachen Anführungszeichen
function ConvertTo-PsLiteral([string]$Text) {
    return "'" + $Text.Replace("'", "''") + "'"
}

function Show-Logs {
    foreach ($f in @($Log, $ErrLog)) {
        if ((Test-Path -LiteralPath $f) -and (Get-Item -LiteralPath $f).Length -gt 0) {
            Write-ErrLine "--- data/$(Split-Path -Leaf $f) (last lines) ---"
            foreach ($line in @(Get-Content -LiteralPath $f -Tail 15)) { Write-ErrLine $line }
        }
    }
}

function Test-ProcessAlive([int]$Id) {
    return [bool](Get-Process -Id $Id -ErrorAction SilentlyContinue)
}

# ---------------------------------------------------------------- Argumente prüfen

$HttpPort = if ($env:DBGMON_HTTP_PORT) { $env:DBGMON_HTTP_PORT } else { '3333' }
$SerialPort = if ($ScriptArgs.Count -ge 1) { [string]$ScriptArgs[0] } else { '' }
$Baud = if ($ScriptArgs.Count -ge 2) { [string]$ScriptArgs[1] } else { '' }
$Project = if ($env:DBGMON_PROJECT) { $env:DBGMON_PROJECT } else { 'default' }

if ($ScriptArgs.Count -gt 2) {
    Write-ErrLine 'Usage: run.bat [COMx|loop://] [baud]'
    Exit-Run 2
}
if ($HttpPort -notmatch '^[1-9][0-9]{0,4}$' -or [int]$HttpPort -gt 65535) {
    Write-ErrLine "Error: DBGMON_HTTP_PORT is not a valid port: $HttpPort"
    Exit-Run 2
}
if ($Baud -ne '' -and $Baud -notmatch '^[1-9][0-9]*$') {
    Write-ErrLine "Error: baud rate is not a positive number: $Baud"
    Exit-Run 2
}

$Url = "http://127.0.0.1:$HttpPort/"
$StatusUrl = "${Url}api/status"
# Standard-Port: data/server.log; andere Ports eigene Dateien, damit parallel laufende
# Daemons nicht in dieselbe Logdatei schreiben.
$LogBase = if ($HttpPort -eq '3333') { 'server' } else { "server-$HttpPort" }
$DataDir = Join-Path $Root 'data'
$Log = Join-Path $DataDir "$LogBase.log"
$ErrLog = Join-Path $DataDir "$LogBase.err.log"

Set-Location -LiteralPath $Root

# ---------------------------------------------------------------- Daemon läuft schon?

$status = Get-DaemonStatus
if ($null -ne $status) {
    Write-Out "Daemon already running on port $HttpPort — not restarting."
    if ($SerialPort -ne '' -or $Baud -ne '') {
        $fields = [ordered]@{}
        if ($SerialPort -ne '') { $fields['port'] = $SerialPort }
        if ($Baud -ne '') { $fields['baud'] = [long]$Baud }
        $body = $fields | ConvertTo-Json -Compress
        Write-Out "Setting configuration of project ${Project}: $body"
        $r = Invoke-DbgHttp 'PATCH' "${Url}api/projects/$([Uri]::EscapeDataString($Project))" $body 15
        if ($r.Code -eq 404) {
            $create = [ordered]@{ name = $Project }
            foreach ($k in $fields.Keys) { $create[$k] = $fields[$k] }
            $body = $create | ConvertTo-Json -Compress
            Write-Out "Project $Project does not exist — creating it: $body"
            $r = Invoke-DbgHttp 'POST' "${Url}api/projects" $body 15
        }
        if ($r.Code -ne 200 -and $r.Code -ne 201) {
            Write-ErrLine "Error: configuring project $Project failed (HTTP $($r.Code)): $($r.Body)"
            Exit-Run 1
        }
        $status = Get-DaemonStatus
        if ($null -eq $status) {
            $one = $null
            try { $one = $r.Body | ConvertFrom-Json } catch { }
            $status = [pscustomobject]@{ projects = @($one) }
        }
    }
    Write-Status $status
    Open-Browser
    Exit-Run 0
}

# ---------------------------------------------------------------- Daemon starten

$uv = Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $uv) {
    Write-ErrLine 'Error: uv not found (PATH).'
    Exit-Run 1
}
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

$uvArgs = @('run', 'dbgmon', 'serve', '--http-port', $HttpPort)
# --port/--baud gelten für das Projekt (serve legt es an, falls es fehlt); ohne sie
# entscheidet serve selbst (ein Projekt: dieses, keins: default anlegen)
if ($SerialPort -ne '' -or $Baud -ne '') { $uvArgs += @('--project', $Project) }
if ($SerialPort -ne '') { $uvArgs += @('--port', $SerialPort) }
if ($Baud -ne '') { $uvArgs += @('--baud', $Baud) }

# Der Daemon liest DBGMON_DB selbst (relativ: zur Projektwurzel).
if ($env:DBGMON_DB) { Write-Out "History-DB: $env:DBGMON_DB" }
$env:PYTHONUNBUFFERED = '1'
Repair-EnvironmentCase

$argLine = ($uvArgs | ForEach-Object { ConvertTo-WinArg $_ }) -join ' '

# Der Daemon bekommt per Start-Process eine eigene, versteckte Konsole und hängt damit
# nicht an diesem Fenster. Start-Process mit Umleitung vererbt aber alle vererbbaren
# Handles — auch die Standard-Handles dieses Skripts (Pipe/Datei, wenn seine Ausgabe
# umgeleitet ist), die der Daemon dann offen hielte. Deshalb startet ihn eine
# Zwischen-PowerShell, die selbst ohne Handle-Vererbung (ShellExecute) und versteckt
# läuft; die PID kommt über eine Datei zurück.
$PidFile = Join-Path $DataDir ".start-$HttpPort.pid"
Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
Write-Out "Starting daemon on port ${HttpPort}: uv $($uvArgs -join ' ')"
$inner = @"
`$f = $(ConvertTo-PsLiteral $PidFile)
try {
    `$p = Start-Process -FilePath $(ConvertTo-PsLiteral $uv.Source) ``
        -ArgumentList $(ConvertTo-PsLiteral $argLine) ``
        -WorkingDirectory $(ConvertTo-PsLiteral $Root) ``
        -WindowStyle Hidden ``
        -RedirectStandardOutput $(ConvertTo-PsLiteral $Log) ``
        -RedirectStandardError $(ConvertTo-PsLiteral $ErrLog) ``
        -PassThru -ErrorAction Stop
    [IO.File]::WriteAllText(`$f, [string]`$p.Id)
} catch {
    [IO.File]::WriteAllText(`$f, `$_.Exception.Message)
}
"@
$encoded = [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($inner))
$psExe = Join-Path $PSHOME 'powershell.exe'
$helperMsg = ''
try {
    $helper = Start-Process -FilePath $psExe -WindowStyle Hidden -PassThru -ErrorAction Stop `
        -ArgumentList "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand $encoded"
    if (-not $helper.WaitForExit(30000)) { $helperMsg = 'helper PowerShell not responding' }
} catch {
    $helperMsg = $_.Exception.Message
}

$daemonPid = ''
if (Test-Path -LiteralPath $PidFile) {
    $daemonPid = ([IO.File]::ReadAllText($PidFile)).Trim()
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
}
if ($daemonPid -notmatch '^[0-9]+$') {
    $reason = if ($daemonPid) { $daemonPid } elseif ($helperMsg) { $helperMsg } else { 'no response from PowerShell' }
    Write-ErrLine "Error: start failed: $reason"
    Exit-Run 1
}
$daemonPid = [int]$daemonPid
Write-Out "Started (uv PID $daemonPid), waiting for $StatusUrl ..."

$watch = [System.Diagnostics.Stopwatch]::StartNew()
$status = $null
while ($watch.Elapsed.TotalSeconds -lt $WaitS) {
    $status = Get-DaemonStatus
    if ($null -ne $status) { break }
    if (-not (Test-ProcessAlive $daemonPid)) {
        Write-ErrLine 'Error: daemon exited before it responded.'
        Write-ErrLine "Logs: data/$LogBase.log, data/$LogBase.err.log"
        Show-Logs
        Exit-Run 1
    }
    Start-Sleep -Milliseconds 500
}

if ($null -eq $status) {
    Write-ErrLine "Error: daemon not responding on $StatusUrl after $WaitS s."
    Write-ErrLine "Logs: data/$LogBase.log, data/$LogBase.err.log"
    Show-Logs
    if (Test-ProcessAlive $daemonPid) {
        Write-ErrLine "Process $daemonPid is still running — stop it with: kill.bat or taskkill /PID $daemonPid /T /F"
    }
    Exit-Run 1
}

Write-Out 'Daemon running.'
Write-Status $status
Open-Browser
Exit-Run 0
