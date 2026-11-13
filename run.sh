#!/usr/bin/env bash
# run.sh — debugMonitor-Daemon vom Terminal gelöst starten und die Web-UI öffnen.
#
# Aufruf:  ./run.sh [COMx|loop://] [baud]
#
# Umgebung:
#   DBGMON_HTTP_PORT   HTTP-Port des Daemons (Standard 3333)
#   DBGMON_DB          Pfad der History-Datenbank (optional, sonst %LOCALAPPDATA%)
#   DBGMON_NO_BROWSER  =1: Browser nicht öffnen
#
# Läuft auf dem Port schon ein Daemon, wird er nicht neu gestartet; ein übergebener
# COM-Port (und Baudrate) wird dann per PUT /api/config gesetzt.
# Logs des gestarteten Daemons: data/server.log, data/server.err.log
# (bei anderem HTTP-Port als 3333: data/server-<port>.log, data/server-<port>.err.log)

set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
ROOT="$(pwd)"

HTTP_PORT="${DBGMON_HTTP_PORT:-3333}"
SERIAL_PORT="${1:-}"
BAUD="${2:-}"
WAIT_S=15

usage() {
    echo "Aufruf: ./run.sh [COMx|loop://] [baud]" >&2
    exit 2
}

(( $# <= 2 )) || usage
if [[ ! "$HTTP_PORT" =~ ^[1-9][0-9]{0,4}$ ]] || (( HTTP_PORT > 65535 )); then
    echo "Fehler: DBGMON_HTTP_PORT ist kein gültiger Port: $HTTP_PORT" >&2
    exit 2
fi
[[ -z "$BAUD" || "$BAUD" =~ ^[1-9][0-9]*$ ]] || { echo "Fehler: Baudrate ist keine positive Zahl: $BAUD" >&2; exit 2; }

URL="http://127.0.0.1:${HTTP_PORT}/"
STATUS_URL="${URL}api/status"
# Standard-Port: data/server.log; andere Ports eigene Dateien, damit parallel laufende
# Daemons nicht in dieselbe Logdatei schreiben.
if [[ "$HTTP_PORT" == "3333" ]]; then LOG_BASE="server"; else LOG_BASE="server-$HTTP_PORT"; fi
LOG="$ROOT/data/$LOG_BASE.log"
ERR_LOG="$ROOT/data/$LOG_BASE.err.log"

# PowerShell-Aufrufe ohne MSYS-Pfadumschreibung der Argumente
run_ps() {
    MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' powershell.exe -NoProfile -NonInteractive -Command "$1"
}

# Text als PowerShell-String in einfachen Anführungszeichen
ps_quote() {
    printf "'%s'" "${1//\'/\'\'}"
}

status_json() {
    curl -fsS --max-time 2 "$STATUS_URL" 2>/dev/null
}

# Feld aus dem Status-JSON: String-Wert ohne Anführungszeichen, sonst roh (z. B. null)
json_field() {
    sed -nE 's/.*"'"$2"'":[[:space:]]*("([^"]*)"|([^,}]*)).*/\2\3/p' <<<"$1"
}

print_status() {
    local json="$1"
    echo "Status: $(json_field "$json" state), Port: $(json_field "$json" port), Baud: $(json_field "$json" baud)"
    local err
    err="$(json_field "$json" last_error)"
    if [[ -n "$err" && "$err" != "null" ]]; then
        echo "Letzter Fehler: $err"
    fi
}

open_browser() {
    if [[ "${DBGMON_NO_BROWSER:-}" == "1" ]]; then
        echo "Web-UI: $URL (Browser nicht geöffnet)"
        return 0
    fi
    echo "Web-UI: $URL"
    run_ps "Start-Process $(ps_quote "$URL")" </dev/null >/dev/null 2>&1 \
        || cmd.exe //c start "" "$URL" </dev/null >/dev/null 2>&1 \
        || explorer.exe "$URL" </dev/null >/dev/null 2>&1 \
        || echo "Hinweis: Browser konnte nicht geöffnet werden — Adresse bitte manuell aufrufen."
}

json_escape() {
    local s="${1//\\/\\\\}"
    printf '%s' "${s//\"/\\\"}"
}

# ---------------------------------------------------------------- Daemon läuft schon?

if json="$(status_json)"; then
    echo "Daemon läuft bereits auf Port $HTTP_PORT — kein Neustart."
    if [[ -n "$SERIAL_PORT" ]]; then
        body="{\"port\":\"$(json_escape "$SERIAL_PORT")\""
        [[ -n "$BAUD" ]] && body+=",\"baud\":$BAUD"
        body+="}"
        echo "Setze Konfiguration: $body"
        response="$(curl -sS --max-time 15 -X PUT -H 'Content-Type: application/json' \
            -d "$body" -w $'\n%{http_code}' "${URL}api/config" 2>&1)" || true
        code="${response##*$'\n'}"
        if [[ "$code" != "200" ]]; then
            echo "Fehler: PUT /api/config fehlgeschlagen (HTTP $code): ${response%$'\n'*}" >&2
            exit 1
        fi
        json="${response%$'\n'*}"
    elif [[ -n "$BAUD" ]]; then
        echo "Hinweis: Baudrate ohne Port wird ignoriert."
    fi
    print_status "$json"
    open_browser
    exit 0
fi

# ---------------------------------------------------------------- Daemon starten

UV="$(command -v uv)" || { echo "Fehler: uv nicht gefunden (PATH)." >&2; exit 1; }
mkdir -p data

args=(run dbgmon serve --http-port "$HTTP_PORT")
[[ -n "$SERIAL_PORT" ]] && args+=(--port "$SERIAL_PORT")
[[ -n "$BAUD" ]] && args+=(--baud "$BAUD")

# Der Daemon liest DBGMON_DB selbst; POSIX-Pfade aus Git Bash in Windows-Pfade wandeln.
if [[ -n "${DBGMON_DB:-}" ]]; then
    DBGMON_DB="$(cygpath -w "$DBGMON_DB")"
    export DBGMON_DB
    echo "History-DB: $DBGMON_DB"
fi
export PYTHONUNBUFFERED=1

arg_list=""
for a in "${args[@]}"; do
    arg_list+="${arg_list:+,}$(ps_quote "$a")"
done

# Start-Process ohne -NoNewWindow gibt dem Daemon eine eigene (versteckte) Konsole —
# er hängt damit nicht am Git-Bash-Fenster und läuft nach dessen Schließen weiter.
# Der Daemon erbt die Standard-Handles von powershell.exe; deshalb laufen dessen
# stdin/stdout/stderr auf /dev/null (sonst hielte er Pipe/Terminal dieser Shell offen
# und eine Kommandosubstitution würde nie fertig). Die PID kommt über eine Datei zurück.
PID_FILE="$ROOT/data/.start-$HTTP_PORT.pid"
rm -f "$PID_FILE"
echo "Starte Daemon auf Port $HTTP_PORT: uv ${args[*]}"
run_ps "\$f = $(ps_quote "$(cygpath -w "$PID_FILE")")
try {
    \$p = Start-Process -FilePath $(ps_quote "$(cygpath -w "$UV")") \
        -ArgumentList $arg_list \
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
[[ "$pid" =~ ^[0-9]+$ ]] || { echo "Fehler: Start fehlgeschlagen: ${pid:-keine Rückmeldung von PowerShell}" >&2; exit 1; }
echo "Gestartet (uv-PID $pid), warte auf $STATUS_URL ..."

process_alive() {
    tasklist //FI "PID eq $1" //NH //FO CSV 2>/dev/null | grep -q "\"$1\""
}

show_logs() {
    local f
    for f in "$LOG" "$ERR_LOG"; do
        if [[ -s "$f" ]]; then
            echo "--- ${f#"$ROOT"/} (letzte Zeilen) ---" >&2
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
        echo "Fehler: Daemon hat sich beendet, bevor er antwortete." >&2
        echo "Logs: data/$LOG_BASE.log, data/$LOG_BASE.err.log" >&2
        show_logs
        exit 1
    fi
    sleep 0.5
done

if [[ -z "$json" ]]; then
    echo "Fehler: Daemon antwortet nach ${WAIT_S} s nicht auf $STATUS_URL." >&2
    echo "Logs: data/$LOG_BASE.log, data/$LOG_BASE.err.log" >&2
    show_logs
    if process_alive "$pid"; then
        echo "Prozess $pid läuft noch — beenden mit: ./kill.sh oder taskkill //PID $pid //T //F" >&2
    fi
    exit 1
fi

echo "Daemon läuft."
print_status "$json"
open_browser
