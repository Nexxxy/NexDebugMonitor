#!/usr/bin/env bash
# run.sh — start the debugMonitor daemon detached from the terminal and open the web UI.
#
# Usage:  ./run.sh [COMx|loop://] [baud]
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

set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
ROOT="$(pwd)"

HTTP_PORT="${DBGMON_HTTP_PORT:-3333}"
SERIAL_PORT="${1:-}"
BAUD="${2:-}"
PROJECT="${DBGMON_PROJECT:-default}"
WAIT_S=15

usage() {
    echo "Usage: ./run.sh [COMx|loop://] [baud]" >&2
    exit 2
}

(( $# <= 2 )) || usage
if [[ ! "$HTTP_PORT" =~ ^[1-9][0-9]{0,4}$ ]] || (( HTTP_PORT > 65535 )); then
    echo "Error: DBGMON_HTTP_PORT is not a valid port: $HTTP_PORT" >&2
    exit 2
fi
[[ -z "$BAUD" || "$BAUD" =~ ^[1-9][0-9]*$ ]] || { echo "Error: baud rate is not a positive number: $BAUD" >&2; exit 2; }

URL="http://127.0.0.1:${HTTP_PORT}/"
STATUS_URL="${URL}api/status"
# Standard-Port: data/server.log; andere Ports eigene Dateien, damit parallel laufende
# Daemons nicht in dieselbe Logdatei schreiben.
if [[ "$HTTP_PORT" == "3333" ]]; then LOG_BASE="server"; else LOG_BASE="server-$HTTP_PORT"; fi
LOG="$ROOT/data/$LOG_BASE.log"
ERR_LOG="$ROOT/data/$LOG_BASE.err.log"

# Umgebungsvariablen, deren Namen sich nur in der Groß-/Kleinschreibung unterscheiden
# (Git Bash kann z. B. LANG und lang zugleich führen), als `env -u NAME`-Argumente —
# je Gruppe bleibt eine erhalten: die großgeschriebene, sonst die erste. Windows
# PowerShell 5.1 kopiert die Umgebung für Start-Process mit Umleitung in ein
# case-insensitives Wörterbuch und bricht bei solchen Doppeln ab („Das Element wurde
# bereits hinzugefügt. Schlüssel im Wörterbuch: …“).
env_dup_unset_args() {
    local entry name key
    local -a names=()
    local -A keep=()
    while IFS= read -r -d '' entry; do
        name="${entry%%=*}"
        [[ -n "$name" ]] || continue
        names+=("$name")
        key="${name,,}"
        if [[ -z "${keep[$key]:-}" ]] || { [[ "$name" == "${name^^}" ]] && [[ "${keep[$key]}" != "${keep[$key]^^}" ]]; }; then
            keep[$key]="$name"
        fi
    done < <(env -0)
    for name in "${names[@]}"; do
        [[ "${keep[${name,,}]}" == "$name" ]] || printf '%s\0' -u "$name"
    done
}

# PowerShell-Aufrufe ohne MSYS-Pfadumschreibung der Argumente und ohne doppelte
# Umgebungsvariablen (siehe env_dup_unset_args)
run_ps() {
    local -a unset_args=()
    mapfile -d '' -t unset_args < <(env_dup_unset_args)
    MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' env "${unset_args[@]}" \
        powershell.exe -NoProfile -NonInteractive -Command "$1"
}

# Text als PowerShell-String in einfachen Anführungszeichen
ps_quote() {
    printf "'%s'" "${1//\'/\'\'}"
}

# Argument für eine Windows-Kommandozeile quoten (Regeln der C-Laufzeit): Start-Process
# fügt -ArgumentList-Elemente in Windows PowerShell 5.1 nur mit Leerzeichen zusammen,
# ein Projektname mit Leerzeichen zerfiele sonst in mehrere Argumente.
win_arg() {
    local a="$1" out='"' bs=0 i ch re='[[:space:]"]'
    if [[ -n "$a" && ! "$a" =~ $re ]]; then
        printf '%s' "$a"
        return
    fi
    for (( i = 0; i < ${#a}; i++ )); do
        ch="${a:i:1}"
        if [[ "$ch" == "\\" ]]; then
            bs=$((bs + 1))
            continue
        fi
        [[ "$ch" == '"' ]] && bs=$((2 * bs + 1))
        while (( bs > 0 )); do out+="\\"; bs=$((bs - 1)); done
        out+="$ch"
    done
    bs=$((2 * bs))
    while (( bs > 0 )); do out+="\\"; bs=$((bs - 1)); done
    printf '%s"' "$out"
}

status_json() {
    curl -fsS --max-time 2 "$STATUS_URL" 2>/dev/null
}

# Feld aus einem JSON-Objekt ohne verschachtelte Objekte: String-Wert ohne
# Anführungszeichen, sonst roh (z. B. null)
json_field() {
    sed -nE 's/.*"'"$2"'":[[:space:]]*("([^"]*)"|([^,}]*)).*/\2\3/p' <<<"$1"
}

# Zustand aller Projekte aus GET /api/status ({"version": …, "projects": [Project, …]}).
# Ein Project-Objekt enthält keine verschachtelten Objekte; grep -o liefert sie einzeln.
print_status() {
    local json="$1" obj err n=0
    while IFS= read -r obj; do
        [[ -n "$obj" ]] || continue
        n=$((n + 1))
        echo "Project $(json_field "$obj" name): $(json_field "$obj" state)," \
            "port: $(json_field "$obj" port), baud: $(json_field "$obj" baud)"
        err="$(json_field "$obj" last_error)"
        if [[ -n "$err" && "$err" != "null" ]]; then
            echo "  Last error: $err"
        fi
    done < <(grep -oE '\{[^{}]*\}' <<<"$json" || true)
    if (( n == 0 )); then
        echo "No projects (create one: uv run dbgmon project add NAME)."
    fi
}

# Text für einen URL-Pfadabschnitt: jedes Byte als %XX (auch Umlaute, Leerzeichen, /)
urlencode() {
    local hex out="" i
    hex="$(printf '%s' "$1" | od -An -v -tx1 | tr -d ' \n\r')"
    for (( i = 0; i < ${#hex}; i += 2 )); do
        out+="%${hex:i:2}"
    done
    printf '%s' "$out"
}

# HTTP-Anfrage mit JSON-Body; setzt http_code und http_body. Der Body geht über stdin,
# damit er UTF-8 bleibt (Argumente wandelt das Windows-curl in die ANSI-Codepage).
http_json() {
    local method="$1" url="$2" body="$3" response
    response="$(printf '%s' "$body" | curl -sS --max-time 15 -X "$method" \
        -H 'Content-Type: application/json; charset=utf-8' \
        --data-binary @- -w $'\n%{http_code}' "$url" 2>&1)" || true
    http_code="${response##*$'\n'}"
    http_body="${response%$'\n'*}"
}

open_browser() {
    if [[ "${DBGMON_NO_BROWSER:-}" == "1" ]]; then
        echo "Web UI: $URL (browser not opened)"
        return 0
    fi
    echo "Web UI: $URL"
    run_ps "Start-Process $(ps_quote "$URL")" </dev/null >/dev/null 2>&1 \
        || cmd.exe //c start "" "$URL" </dev/null >/dev/null 2>&1 \
        || explorer.exe "$URL" </dev/null >/dev/null 2>&1 \
        || echo "Note: could not open the browser — please open the address manually."
}

json_escape() {
    local s="${1//\\/\\\\}"
    printf '%s' "${s//\"/\\\"}"
}

# ---------------------------------------------------------------- Daemon läuft schon?

if json="$(status_json)"; then
    echo "Daemon already running on port $HTTP_PORT — not restarting."
    if [[ -n "$SERIAL_PORT" || -n "$BAUD" ]]; then
        fields=""
        [[ -n "$SERIAL_PORT" ]] && fields+=",\"port\":\"$(json_escape "$SERIAL_PORT")\""
        [[ -n "$BAUD" ]] && fields+=",\"baud\":$BAUD"
        body="{${fields#,}}"
        echo "Setting configuration of project $PROJECT: $body"
        http_json PATCH "${URL}api/projects/$(urlencode "$PROJECT")" "$body"
        if [[ "$http_code" == "404" ]]; then
            body="{\"name\":\"$(json_escape "$PROJECT")\"$fields}"
            echo "Project $PROJECT does not exist — creating it: $body"
            http_json POST "${URL}api/projects" "$body"
        fi
        if [[ "$http_code" != "200" && "$http_code" != "201" ]]; then
            echo "Error: configuring project $PROJECT failed (HTTP $http_code): $http_body" >&2
            exit 1
        fi
        json="$(status_json)" || json="{\"projects\":[$http_body]}"
    fi
    print_status "$json"
    open_browser
    exit 0
fi

# ---------------------------------------------------------------- Daemon starten

UV="$(command -v uv)" || { echo "Error: uv not found (PATH)." >&2; exit 1; }
mkdir -p data

args=(run dbgmon serve --http-port "$HTTP_PORT")
# --port/--baud gelten für das Projekt (serve legt es an, falls es fehlt); ohne sie
# entscheidet serve selbst (ein Projekt: dieses, keins: default anlegen)
if [[ -n "$SERIAL_PORT" || -n "$BAUD" ]]; then
    args+=(--project "$PROJECT")
fi
[[ -n "$SERIAL_PORT" ]] && args+=(--port "$SERIAL_PORT")
[[ -n "$BAUD" ]] && args+=(--baud "$BAUD")

# Der Daemon liest DBGMON_DB selbst; POSIX-Pfade aus Git Bash in Windows-Pfade wandeln.
if [[ -n "${DBGMON_DB:-}" ]]; then
    DBGMON_DB="$(cygpath -w "$DBGMON_DB")"
    export DBGMON_DB
    echo "History-DB: $DBGMON_DB"
fi
export PYTHONUNBUFFERED=1

arg_line=""
for a in "${args[@]}"; do
    arg_line+="${arg_line:+ }$(win_arg "$a")"
done

# Start-Process ohne -NoNewWindow gibt dem Daemon eine eigene (versteckte) Konsole —
# er hängt damit nicht am Git-Bash-Fenster und läuft nach dessen Schließen weiter.
# Der Daemon erbt die Standard-Handles von powershell.exe; deshalb laufen dessen
# stdin/stdout/stderr auf /dev/null (sonst hielte er Pipe/Terminal dieser Shell offen
# und eine Kommandosubstitution würde nie fertig). Die PID kommt über eine Datei zurück.
PID_FILE="$ROOT/data/.start-$HTTP_PORT.pid"
rm -f "$PID_FILE"
echo "Starting daemon on port $HTTP_PORT: uv ${args[*]}"
run_ps "\$f = $(ps_quote "$(cygpath -w "$PID_FILE")")
try {
    \$p = Start-Process -FilePath $(ps_quote "$(cygpath -w "$UV")") \
        -ArgumentList $(ps_quote "$arg_line") \
        -WorkingDirectory $(ps_quote "$(cygpath -w "$ROOT")") \
        -WindowStyle Hidden \
        -RedirectStandardOutput $(ps_quote "$(cygpath -w "$LOG")") \
        -RedirectStandardError $(ps_quote "$(cygpath -w "$ERR_LOG")") \
        -PassThru -ErrorAction Stop
    [IO.File]::WriteAllText(\$f, [string]\$p.Id)
} catch {
    [IO.File]::WriteAllText(\$f, \$_.Exception.Message)
}" </dev/null >/dev/null 2>&1 || true

pid="$(tr -d '\r\n' <"$PID_FILE" 2>/dev/null || true)"
rm -f "$PID_FILE"
[[ "$pid" =~ ^[0-9]+$ ]] || { echo "Error: start failed: ${pid:-no response from PowerShell}" >&2; exit 1; }
echo "Started (uv PID $pid), waiting for $STATUS_URL ..."

process_alive() {
    tasklist //FI "PID eq $1" //NH //FO CSV 2>/dev/null | grep -q "\"$1\""
}

show_logs() {
    local f
    for f in "$LOG" "$ERR_LOG"; do
        if [[ -s "$f" ]]; then
            echo "--- ${f#"$ROOT"/} (last lines) ---" >&2
            tail -n 15 "$f" >&2
        fi
    done
}

deadline=$((SECONDS + WAIT_S))
json=""
while (( SECONDS < deadline )); do
    if json="$(status_json)"; then
        break
    fi
    json=""
    if ! process_alive "$pid"; then
        echo "Error: daemon exited before it responded." >&2
        echo "Logs: data/$LOG_BASE.log, data/$LOG_BASE.err.log" >&2
        show_logs
        exit 1
    fi
    sleep 0.5
done

if [[ -z "$json" ]]; then
    echo "Error: daemon not responding on $STATUS_URL after ${WAIT_S} s." >&2
    echo "Logs: data/$LOG_BASE.log, data/$LOG_BASE.err.log" >&2
    show_logs
    if process_alive "$pid"; then
        echo "Process $pid is still running — stop it with: ./kill.sh or taskkill //PID $pid //T //F" >&2
    fi
    exit 1
fi

echo "Daemon running."
print_status "$json"
open_browser
