#!/usr/bin/env bash
# kill.sh — debugMonitor-Daemon auf dem HTTP-Port beenden.
#
# Aufruf:  ./kill.sh
#
# Umgebung:
#   DBGMON_HTTP_PORT   HTTP-Port des Daemons (Standard 3333)
#
# Ermittelt den Prozess, der auf 127.0.0.1:<port> lauscht (netstat), geht dessen
# Elternkette hoch (python -> dbgmon.exe -> uv.exe, wie von `uv run` erzeugt) und
# beendet den obersten Prozess samt Kindern per taskkill //T //F — alle Projekte des
# Daemons zugleich. Beendet wird nur ein dbgmon-Prozess: erkannt an der Kommandozeile
# oder daran, dass der Port auf GET /api/status mit {"version", "projects": […]} antwortet.

set -euo pipefail

HTTP_PORT="${DBGMON_HTTP_PORT:-3333}"
if [[ ! "$HTTP_PORT" =~ ^[1-9][0-9]{0,4}$ ]] || (( HTTP_PORT > 65535 )); then
    echo "Fehler: DBGMON_HTTP_PORT ist kein gültiger Port: $HTTP_PORT" >&2
    exit 2
fi
WAIT_S=5

run_ps() {
    MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' powershell.exe -NoProfile -NonInteractive -Command "$1"
}

# PIDs der Prozesse, die auf dem Port lauschen (sprachunabhängig über die leere Gegenadresse)
listen_pids() {
    netstat -ano | tr -d '\r' | awk -v port="$HTTP_PORT" '
        $1 == "TCP" && $2 ~ (":" port "$") && ($3 == "0.0.0.0:0" || $3 == "[::]:0") { print $5 }
    ' | sort -u
}

process_alive() {
    tasklist //FI "PID eq $1" //NH //FO CSV 2>/dev/null | grep -q "\"$1\""
}

pids="$(listen_pids)"
if [[ -z "$pids" ]]; then
    echo "Kein Daemon auf Port $HTTP_PORT — nichts zu tun."
    exit 0
fi

# Je lauschendem Prozess: "pid name wurzel-pid wurzel-name dbgmon(0/1) kette(pid;pid;...)"
ps_ids="$(tr '\n' ',' <<<"$pids")"
ps_ids="${ps_ids%,}"
tree="$(run_ps "
foreach (\$id in @($ps_ids)) {
    \$cur = Get-CimInstance Win32_Process -Filter \"ProcessId=\$id\"
    if (-not \$cur) { continue }
    \$leaf = \$cur.Name
    \$chain = @(\$cur.ProcessId)
    \$isDbg = [int](\$cur.CommandLine -match 'dbgmon')
    while (\$true) {
        \$par = Get-CimInstance Win32_Process -Filter \"ProcessId=\$(\$cur.ParentProcessId)\"
        if (\$par -and \$par.Name -match '^(uv|dbgmon|python[0-9.]*w?)\.exe\$' -and \$par.CreationDate -le \$cur.CreationDate) {
            \$cur = \$par
            \$chain += \$cur.ProcessId
            if (\$cur.CommandLine -match 'dbgmon') { \$isDbg = 1 }
        } else { break }
    }
    \"\$id \$leaf \$(\$cur.ProcessId) \$(\$cur.Name) \$isDbg \$(\$chain -join ';')\"
}
" | tr -d '\r')"

if [[ -z "$tree" ]]; then
    echo "Prozess auf Port $HTTP_PORT nicht mehr gefunden."
fi

# Antwortet der Port als dbgmon? (Fallback, falls die Kommandozeile kein „dbgmon“ enthält)
status_ok=0
if curl -fsS --max-time 2 "http://127.0.0.1:${HTTP_PORT}/api/status" 2>/dev/null | grep -q '"projects"'; then
    status_ok=1
fi

rc=0
all_chain=""
while read -r pid leaf root root_name is_dbg chain; do
    [[ -n "${pid:-}" ]] || continue
    if [[ ! "$leaf" =~ ^python[0-9.]*w?\.exe$ ]] || [[ "$is_dbg" != "1" && "$status_ok" != "1" ]]; then
        echo "Warnung: Auf Port $HTTP_PORT lauscht $leaf (PID $pid) — kein dbgmon-Daemon, nicht beendet." >&2
        rc=1
        continue
    fi
    echo "Beende $root_name (PID $root) mit Kindern — lauschend: $leaf (PID $pid), Kette: ${chain//;/ <- }"
    if ! out="$(taskkill //PID "$root" //T //F 2>&1)"; then
        echo "Fehler: taskkill PID $root fehlgeschlagen: $out" >&2
        rc=1
    fi
    all_chain+="${chain//;/ } "
done <<<"$tree"

# Warten, bis der Port frei ist (nur wenn etwas beendet wurde)
deadline=$((SECONDS + WAIT_S))
while [[ -n "$all_chain" && -n "$(listen_pids)" ]] && (( SECONDS < deadline )); do
    sleep 0.5
done

left=""
for p in $all_chain; do
    if process_alive "$p"; then left+="$p "; fi
done
if [[ -n "$left" ]]; then
    echo "Fehler: Prozesse laufen noch: $left" >&2
    rc=1
fi

if [[ -n "$(listen_pids)" ]]; then
    echo "Fehler: Port $HTTP_PORT ist weiterhin belegt (PID $(listen_pids | tr '\n' ' '))." >&2
    exit 1
fi
echo "Port $HTTP_PORT ist frei."
exit "$rc"
