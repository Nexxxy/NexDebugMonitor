/* debugMonitor Web-UI – statisch, ohne Build-Schritt, ohne externe Ressourcen.
 *
 * Projekte: Der Daemon verwaltet mehrere Projekte (je eine serielle Verbindung, eigene
 * Zeilen und Sitzungen). Die UI zeigt immer genau ein gewähltes Projekt; alle
 * projektbezogenen Aufrufe tragen ?project=<id>. Die Auswahl liegt im URL-Hash
 * (#project=<name>, hat Vorrang) und in localStorage; fehlt sie oder ist sie unbekannt,
 * gilt das erste Projekt. Ein Wechsel baut Ansicht, Sitzungsauswahl, Cursor und
 * WebSocket komplett neu auf (S.gen verwirft Antworten, die noch zum alten Projekt
 * gehören). Die Projektliste (Zustandspunkte) wird alle 3 s über /api/status
 * aktualisiert. Gibt es kein Projekt (außer Unknown), zeigt die UI einen Leerzustand.
 *
 * Datenfluss: beim Laden /api/status (Version, Projekte), /api/sessions und
 * /api/lines?last=500 des Projekts, danach WebSocket /api/stream?project=…&after=<letzte id>.
 * Bricht der WebSocket ab, wird mit after=<letzte gesehene id> neu verbunden – so gibt
 * es weder Lücken noch Doppelte. Filter (Level, Quelle, Regex) wirken clientseitig.
 * Die WS-Nachricht {"type":"cleared"} (nach Clear, auch aus anderen Browsern) leert die
 * Ansicht; {"type":"project_deleted"} wechselt auf ein anderes Projekt – trägt sie
 * "moved_to" (Projekt hat per PATCH eine neue id bekommen), auf dasselbe Projekt unter
 * der neuen id. Die id lässt sich im Dialog nur beim Anlegen vorgeben (POST mit id ist
 * idempotent: 200 = gab es schon); beim Ändern ist sie schreibgeschützt und kopierbar.
 *
 * Projekt „Unknown“ (system: true) steht in der Liste zuerst und nimmt die Zeilen nicht
 * zugeordneter Verbindungen auf; es ist markiert und ohne Ändern/Löschen/Port-Aktionen.
 * Ohne gewähltes Projekt startet die UI mit dem ersten Nicht-System-Projekt.
 *
 * Port: Project.port ist der wirksame Port, port_pinned sagt, ob er fest ist. Dialog und
 * Port-Auswahl zeigen nur den festen Port (pinnedPort) – leer heißt „automatisch“, die
 * Checkbox „no fixed port“ entfernt die Festlegung; Kopfzeile und Projektliste zeigen den
 * wirksamen Port, ohne Festlegung mit „auto“ (portLabel). Der Leer-Eintrag der Port-Auswahl
 * (Wert '') nennt ohne Festlegung den automatisch gefundenen Port („– auto: COM4 –“,
 * autoPortText) – nur als Text, „Apply“ legt damit weiterhin nichts fest.
 *
 * Verbindungen und Geräte: Die 3-s-Abfrage holt /api/status (Projekte und connections).
 * Hat eine Verbindung needs_assignment, öffnet die UI das Popup „Running ESP32 detected“
 * (eines zur Zeit): Select = POST /api/connections/assign, Autodetect =
 * POST /api/connections/identify (bis etwa 20 s, Fetch-Timeout 35 s), Abort =
 * POST /api/connections/dismiss. 409 device_owned (assign, PUT /api/devices, release: das
 * Board ist nur für andere Projekte eingetragen) wird nur nach Rückfrage mit force bzw.
 * force_flash wiederholt – nie ohne; force trägt zusätzlich ein, kein Projekt verliert das
 * Board. Die Geräteleiste zeigt das Board des Projekts (board/board_owner) und seine Geräte
 * (GET /api/devices?project=…, mit „also in“ für weitere Projekte) mit Label ändern und
 * Austragen aus diesem Projekt (DELETE …?project=). Zustand standby (Port offen, Board einem
 * anderen Projekt zugeordnet bzw. keinem, während mehrere Projekte den Port eintragen):
 * Punkt neutral, Send/Reset gesperrt. Die UI folgt nur ``state``.
 * {"type":"lines_moved"} (nur im Strom von Unknown) nimmt die verschobenen Zeilen aus der
 * Ansicht.
 *
 * Flashen über den Daemon (spec_rest_flash): nur Fortschritt, kein Flash-Dialog. Der Balken
 * steht inline in der system-Zeile „Flash started …“ (FlashJob.start_line_id) hinter ihrem
 * Text – kein weiteres UI-Element. Quellen: WS-Nachricht {"type":"flash"}, Project.flash
 * (laufender Job) und beim Laden GET /api/flash?project=… (auch der letzte abgeschlossene
 * Job). Zustand flashing: Send, Reset, Release, Acquire und Port-/Baud-Änderung gesperrt.
 *
 * Beenden: „Daemon beenden“ sendet POST /api/shutdown. Nach der Antwort oder der
 * WebSocket-Nachricht {"type":"shutdown"} gilt der Daemon als beendet: kein
 * automatisches Neuverbinden mehr, API-Knöpfe gesperrt, bis „Erneut verbinden“
 * /api/status erfolgreich abfragt.
 *
 * Sicherheit: Log-Text und alle Serverdaten kommen nur über textContent ins DOM.
 */
(() => {
  'use strict';

  const LIVE_MAX = 20000; // höchstens so viele Zeilen im Live-Modus im DOM
  const INITIAL_LINES = 500; // so viele Zeilen beim Laden
  const SESSION_MAX = 10000; // Obergrenze von /api/lines?last=
  const SESSION_LIST = 100; // so viele Sitzungen in der Auswahl
  const FLUSH_MS = 40; // Zeilen gebündelt ins DOM schreiben
  const BACKOFF_MIN = 1000;
  const BACKOFF_MAX = 10000;
  const HISTORY_MAX = 50; // Verlauf der Sendezeile
  const SHUTDOWN_WAIT_MS = 2000; // nach POST /api/shutdown höchstens so lange auf den Live-Strom warten
  const PROJECTS_POLL_MS = 3000; // Projektliste (Zustandspunkte) so oft neu laden
  const IDENTIFY_TIMEOUT_MS = 35000; // identify dauert bis etwa 20 s (esptool)
  const RELEASE_TIMEOUT_MS = 45000; // release mit project kann vorher identifizieren (spec_rest_port)
  const DEFAULT_BAUD = 115200;
  const LABEL_MAX = 40; // Länge eines Geräte-Labels
  const FLASH_JOBS_MAX = 50; // so viele FlashJobs merkt sich die UI (Balken in den Flash-Zeilen)

  const LEVELS = ['debug', 'info', 'warn', 'error', 'raw'];
  const SOURCES = ['device', 'host', 'system'];
  const STATE_LABEL = {
    connected: 'connected',
    standby: 'standby',
    connecting: 'connecting …',
    identifying: 'identifying …',
    flashing: 'flashing …',
    released: 'released',
    no_port: 'no port',
  };
  // Zustand auch ohne Farbe lesbar; standby: Port offen, aber das Board gehört gerade einem
  // anderen Projekt bzw. keinem, während mehrere Projekte den Port eintragen (nur
  // Projekt-Sicht, nicht grün); flashing: der Daemon flasht den Port (esptool)
  const STATE_SYMBOL = {
    connected: '●',
    standby: '◎',
    connecting: '◐',
    identifying: '◌',
    flashing: '↯',
    released: '○',
    no_port: '–',
  };
  // Rangfolge eines FlashJobs: ein älterer Stand (z. B. eine GET-Antwort, die von
  // WS-Nachrichten überholt wurde) überschreibt keinen neueren
  const FLASH_STATE_RANK = { running: 0, done: 1, failed: 1 };
  const FLASH_PHASE_RANK = { preparing: 0, writing: 1, verifying: 2, finished: 3 };
  const SYSTEM_SYMBOL = '⚙'; // System-Projekt Unknown in der Auswahl
  const REASON_LABEL = {
    connect: 'port opened',
    rom_reset: 'ROM reset',
    millis_jump: 'board time jumped back',
    boot_marker: 'boot marker',
    clear: 'history cleared',
    assign: 'board assigned',
  };
  const EOL = { crlf: '\r\n', lf: '\n', none: '' };
  const MARK_TITLE = 'Write the text as a marker into the history (not sent)';
  const MARK_TITLE_OBFUSCATED = 'Disabled while "Obfuscate log data" is on – a marker is written into the log in plain text';
  const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i; // kanonische Form
  const SHUTDOWN_CONFIRM =
    'Stop the daemon? All COM ports will be released and the web UI will no longer be reachable. Restart with ./run.sh or run.bat';

  const $ = (id) => document.getElementById(id);

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = text;
    return e;
  }

  function option(value, label) {
    const o = document.createElement('option');
    o.value = value;
    o.textContent = label;
    return o;
  }

  // ---------------------------------------------------------------- Einstellungen (pro Browser)

  const PREFS_KEY = 'dbgmon.ui.prefs';

  function loadPrefs() {
    try {
      const p = JSON.parse(localStorage.getItem(PREFS_KEY) || '{}');
      return p && typeof p === 'object' ? p : {};
    } catch {
      return {};
    }
  }

  const prefs = loadPrefs();

  function savePrefs() {
    try {
      localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
    } catch {
      /* ohne Speicher geht es auch */
    }
  }

  // ---------------------------------------------------------------- Zustand

  const S = {
    projects: [], // letzte bekannte Projektliste (Project-Objekte, nach created sortiert)
    projectId: null, // gewähltes Projekt (id)
    projectName: null,
    noProject: false, // Leerzustand: es gibt kein Projekt
    gen: 0, // wird bei jedem Projektwechsel erhöht; ältere Antworten werden verworfen
    listEpoch: 0, // wird bei eigenen Änderungen der Liste erhöht; ältere Abfragen werden verworfen
    movedTo: null, // neue id des gewählten Projekts aus project_deleted.moved_to, bis die Liste sie kennt
    projectSig: null, // Signatur der gerenderten Projektauswahl
    status: null, // Project-Objekt des gewählten Projekts
    leaseDeadline: null, // performance.now()-Zeitpunkt, an dem die Freigabe endet
    live: [], // Zeilen des Live-Modus (älteste zuerst, höchstens LIVE_MAX)
    shown: [], // Zeilen der aktuellen Ansicht (live oder Archiv)
    lastSeenId: null, // höchste empfangene id (Cursor für den WebSocket)
    view: 'live', // 'live' oder Sitzungsnummer
    pending: [],
    flushTimer: null,
    autoScroll: true,
    lastScrollTop: 0,
    newCount: 0,
    visible: 0,
    lastRenderedSession: undefined,
    emptyHint: null,
    filter: { levels: new Set(LEVELS), sources: new Set(SOURCES), re: null },
    sessions: new Map(),
    ws: null,
    loaded: false,
    backoff: BACKOFF_MIN,
    reconnectTimer: null,
    reconnectAt: null,
    stopped: false, // Daemon wurde beendet: nicht automatisch neu verbinden
    stopping: false, // POST /api/shutdown beantwortet, Live-Strom läuft noch aus
    stoppingTimer: null,
    configDirty: false,
    dialogMode: 'create', // Projekt-Dialog: 'create' oder 'edit'
    connections: [], // letzte bekannte Verbindungen (Connection-Objekte aus /api/status)
    devices: [], // Geräte des gewählten Projekts (Device-Objekte aus /api/devices)
    devicesSig: null, // Signatur von status.devices, zu der S.devices geladen wurde
    released: null, // letzte eigene Freigabe: { pid, port } – acquire mit diesem Port
    detect: null, // offenes Popup „Running ESP32 detected“: { port, phase, busy }
    movedReload: null, // Timer: Ansicht nach lines_moved neu laden
    // FlashJobs nach start_line_id (Zeilen-ids sind global, daher über Projektwechsel hinweg
    // gültig); makeRow hängt den Balken an die passende Zeile, auch nach jedem Neuaufbau
    flashJobs: new Map(),
    history: [],
    historyPos: -1,
  };

  const dom = {
    top: $('top'),
    badge: $('state-badge'),
    portInfo: $('port-info'),
    sessionInfo: $('session-info'),
    lease: $('lease-info'),
    lastError: $('last-error'),
    conn: $('daemon-conn'),
    version: $('version'),
    projectSel: $('project-select'),
    projectDot: $('project-dot'),
    btnProjectAdd: $('btn-project-add'),
    btnProjectEdit: $('btn-project-edit'),
    btnProjectDelete: $('btn-project-delete'),
    portSel: $('port-select'),
    portsRefresh: $('ports-refresh'),
    baud: $('baud-input'),
    configApply: $('config-apply'),
    releaseTimeout: $('release-timeout'),
    btnRelease: $('btn-release'),
    btnAcquire: $('btn-acquire'),
    btnReset: $('btn-reset'),
    btnClear: $('btn-clear'),
    btnShutdown: $('btn-shutdown'),
    daemonDown: $('daemon-down'),
    btnReconnect: $('btn-reconnect'),
    noProject: $('no-project'),
    btnCreateFirst: $('btn-create-first'),
    search: $('search'),
    searchError: $('search-error'),
    sessionSel: $('session-select'),
    count: $('count-info'),
    banner: $('view-banner'),
    bannerText: $('view-banner-text'),
    backLive: $('back-live'),
    wrap: $('log-wrap'),
    log: $('log'),
    newLines: $('new-lines'),
    sendInput: $('send-input'),
    eol: $('eol-select'),
    obfuscate: $('obfuscate-check'),
    btnSend: $('btn-send'),
    btnMark: $('btn-mark'),
    toasts: $('toasts'),
    dialog: $('project-dialog'),
    pdForm: $('project-form'),
    pdTitle: $('pd-title'),
    pdName: $('pd-name'),
    pdPort: $('pd-port'),
    pdPortList: $('pd-port-list'),
    pdNoPortRow: $('pd-no-port-row'),
    pdNoPort: $('pd-no-port'),
    pdBaud: $('pd-baud'),
    pdIdLabel: $('pd-id-label'),
    pdId: $('pd-id'),
    pdIdCopy: $('pd-id-copy'),
    pdError: $('pd-error'),
    pdCancel: $('pd-cancel'),
    pdSubmit: $('pd-submit'),
    systemTag: $('system-tag'),
    deviceBar: $('device-bar'),
    boardInfo: $('board-info'),
    projectDevices: $('project-devices'),
    deviceList: $('device-list'),
    systemInfo: $('system-info'),
    ddDialog: $('detect-dialog'),
    ddText: $('dd-text'),
    ddIdent: $('dd-ident'),
    ddProject: $('dd-project'),
    ddWait: $('dd-wait'),
    ddError: $('dd-error'),
    ddAbort: $('dd-abort'),
    ddAutodetect: $('dd-autodetect'),
    ddSelect: $('dd-select'),
  };

  // ---------------------------------------------------------------- Hinweise (Toasts)

  function toast(message, kind = 'error') {
    const t = el('div', `toast toast-${kind}`, message);
    t.title = 'Click to close';
    t.addEventListener('click', () => t.remove());
    dom.toasts.append(t);
    while (dom.toasts.children.length > 5) dom.toasts.firstElementChild.remove();
    setTimeout(() => t.remove(), kind === 'error' ? 8000 : 4000);
  }

  // ---------------------------------------------------------------- REST

  class ApiFailure extends Error {
    /** ``details``: übrige Felder des Fehlerobjekts, z. B. ``held_by`` und ``mac`` bei device_owned. */
    constructor(message, code, details = {}) {
      super(message);
      this.code = code;
      this.details = details;
    }
  }

  /**
   * REST-Aufruf; liefert den Body. ``meta`` (optional) bekommt ``status`` (z. B. 200 vs. 201).
   * ``timeoutMs`` (optional) bricht lange Aufrufe ab (identify, release): Fehler ``timeout``.
   */
  async function api(method, path, body, meta, timeoutMs) {
    const opts = { method, headers: { Accept: 'application/json' } };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    let timer = null;
    if (timeoutMs) {
      const ctrl = new AbortController();
      opts.signal = ctrl.signal;
      timer = setTimeout(() => ctrl.abort(), timeoutMs);
    }
    let resp;
    let data = null;
    try {
      try {
        resp = await fetch(path, opts);
      } catch {
        if (opts.signal && opts.signal.aborted) {
          throw new ApiFailure(`No answer within ${Math.round(timeoutMs / 1000)} s`, 'timeout');
        }
        throw new ApiFailure('Daemon unreachable', 'network');
      }
      try {
        data = await resp.json();
      } catch {
        data = null;
      }
    } finally {
      if (timer !== null) clearTimeout(timer);
    }
    if (!resp.ok) {
      const err = data && data.error;
      if (err && err.message) throw new ApiFailure(err.message, err.code, err);
      throw new ApiFailure(`HTTP ${resp.status} on ${method} ${path}`, 'http');
    }
    if (meta) meta.status = resp.status;
    return data;
  }

  /** Pfad eines projektbezogenen Endpunkts mit ?project=<id> des gewählten Projekts. */
  function pq(path, pid = S.projectId) {
    return `${path}${path.includes('?') ? '&' : '?'}project=${encodeURIComponent(pid)}`;
  }

  /** Pfad eines Endpunkts der Projektverwaltung (/api/projects/<id>…). */
  function projectPath(pid, suffix = '') {
    return `/api/projects/${encodeURIComponent(pid)}${suffix}`;
  }

  /** Pfad von /api/devices/{mac} (MAC URL-kodiert; das Format prüft der Daemon). */
  function devicePath(mac) {
    return `/api/devices/${encodeURIComponent(mac)}`;
  }

  /**
   * Projekte und MAC aus einem 409 device_owned: ``projects`` (alle Projekte des Boards, das
   * letzte zuerst), sonst ``held_by``. ``owners`` ist der Text dazu („project A“ bzw.
   * „projects A, B“).
   */
  function ownedBy(e) {
    const d = (e && e.details) || {};
    let refs = Array.isArray(d.projects) ? d.projects : [];
    if (refs.length === 0 && d.held_by) refs = [d.held_by];
    const names = refs.map((r) => r.name || r.id).filter(Boolean);
    let owners = 'another project';
    if (names.length === 1) owners = `project ${names[0]}`;
    else if (names.length > 1) owners = `projects ${names.join(', ')}`;
    return { owners, mac: d.mac || null };
  }

  function failureText(e) {
    if (e && e.code === 'port_released') {
      const held = (e.details && e.details.held_by) || {};
      return `The port is currently released by project ${held.name || '?'} (e.g. flashing) – try again once it is acquired again.`;
    }
    if (e && e.code === 'device_owned') {
      const { owners, mac } = ownedBy(e);
      return `${mac ? `Board ${mac}` : 'The board on this port'} is registered for ${owners} (device_owned).`;
    }
    if (e && (e.code === 'port_flashing' || e.code === 'flash_running')) {
      return `The daemon is flashing this port right now – try again once the flash has finished (${e.code}).`;
    }
    const code = e && e.code && !['network', 'http', 'timeout'].includes(e.code) ? ` (${e.code})` : '';
    return `${e && e.message ? e.message : String(e)}${code}`;
  }

  /**
   * Neue Kombination Board ↔ Projekt nur nach Rückfrage: ``send(force)`` schickt die Anfrage;
   * bei 409 device_owned fragt die UI „Board <mac> is registered for project(s) X — also
   * register it for project Y?“ und schickt nur bei Ja erneut mit ``force`` = true
   * (assign/PUT: ``force``, release: ``force_flash``). force trägt zusätzlich ein, kein
   * Projekt verliert das Board. Ohne Rückfrage geht nie ein force hinaus. Liefert die Antwort
   * oder null (Rückfrage verneint).
   */
  async function withRegisterConfirm(targetName, send) {
    try {
      return await send(false);
    } catch (e) {
      if (!e || e.code !== 'device_owned') throw e;
      const { owners, mac } = ownedBy(e);
      const question =
        `Board ${mac || '?'} is registered for ${owners} — also register it for project ${targetName}? ` +
        'Only if the firmware fits this board; it stays registered for its other projects.';
      if (!window.confirm(question)) return null;
      return await send(true);
    }
  }

  function lower(value) {
    return String(value ?? '').toLowerCase();
  }

  function samePort(a, b) {
    return Boolean(a) && Boolean(b) && lower(a) === lower(b);
  }

  /** Aktion ausführen; Fehler erscheinen als Toast. Liefert das Ergebnis oder undefined. */
  async function run(fn) {
    try {
      return await fn();
    } catch (e) {
      toast(failureText(e));
      return undefined;
    }
  }

  // ---------------------------------------------------------------- Formatierung

  function fmtTime(ts) {
    const m = /T(\d{2}:\d{2}:\d{2}(?:\.\d+)?)/.exec(ts || '');
    return m ? m[1] : ts || '';
  }

  function fmtDateTime(ts) {
    const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})/.exec(ts || '');
    return m ? `${m[1]} ${m[2]}` : ts || '';
  }

  function fmtDuration(seconds) {
    const s = Math.max(0, Math.ceil(seconds));
    const m = Math.floor(s / 60);
    return `${m}:${String(s % 60).padStart(2, '0')}`;
  }

  function reasonLabel(sess) {
    let r = REASON_LABEL[sess.reason] || sess.reason || '';
    if (sess.boot_reason) r += ` (${sess.boot_reason})`;
    return r;
  }

  // ---------------------------------------------------------------- Zeilen rendern

  /** Steuerzeichen (außer Tab) als sichtbare Unicode-Symbole, z. B. ESC als U+241B. */
  function visibleControls(text) {
    return String(text ?? '').replace(/[\x00-\x08\x0a-\x1f\x7f]/g, (ch) => {
      const code = ch.charCodeAt(0);
      return String.fromCharCode(code === 0x7f ? 0x2421 : 0x2400 + code);
    });
  }

  function makeRow(line) {
    let cls = `row lvl-${line.level} src-${line.source}`;
    if (line.partial) cls += ' partial';
    const row = el('div', cls);
    const ts = el('span', 'c-ts', fmtTime(line.ts));
    ts.title = line.ts;
    const text = el('span', 'c-text');
    if (line.source === 'host') text.append(el('span', 'tag tag-host', 'PC'));
    else if (line.source === 'system') text.append(el('span', 'tag tag-system', 'System'));
    text.append(document.createTextNode(visibleControls(line.text)));
    if (line.partial) {
      const tag = el('span', 'tag tag-partial', 'partial');
      tag.title = 'completed by timeout (no line ending received)';
      text.append(tag);
    }
    row.append(
      el('span', 'c-id', String(line.id)),
      ts,
      el('span', 'c-lvl', line.level),
      el('span', 'c-ms', line.device_ms === null || line.device_ms === undefined ? '' : String(line.device_ms)),
      text,
    );
    // Zeile „Flash started …“ eines bekannten Jobs: Fortschrittsbalken inline dahinter
    if (line.source === 'system') {
      const job = S.flashJobs.get(line.id);
      if (job) renderFlashBar(text, job);
    }
    return row;
  }

  // ---------------------------------------------------------------- Flash-Fortschritt (inline)

  /** Anzeige eines FlashJobs: Klasse, Füllung (0–100, null = unbestimmt) und Text dahinter. */
  function flashView(job) {
    const pct = Math.min(100, Math.max(0, Math.round(Number(job.percent) || 0)));
    if (job.state === 'done') return { cls: 'done', percent: 100, label: '100 %' };
    if (job.state === 'failed') return { cls: 'failed', percent: pct, label: `${pct} % · failed` };
    if (job.phase === 'preparing') {
      // Verbinden/Löschen ohne Fortschritt: Balken unbestimmt (animiert)
      return pct > 0
        ? { cls: 'running', percent: pct, label: `${pct} % · connecting …` }
        : { cls: 'busy', percent: null, label: 'connecting …' };
    }
    if (job.phase === 'verifying') return { cls: 'running', percent: pct, label: `${pct} % · verifying …` };
    const n = Number(job.file_count) || 0;
    const i = Number(job.file_index) || 0;
    return { cls: 'running', percent: pct, label: n > 0 && i > 0 ? `${pct} % · file ${i}/${n}` : `${pct} %` };
  }

  /** Balken in der Textzelle einer Flash-Zeile anlegen bzw. auf den Stand von ``job`` setzen. */
  function renderFlashBar(text, job) {
    let bar = text.querySelector('.flash-bar');
    if (!bar) {
      bar = el('span', 'flash-bar');
      bar.setAttribute('role', 'progressbar');
      bar.setAttribute('aria-valuemin', '0');
      bar.setAttribute('aria-valuemax', '100');
      const track = el('span', 'flash-track');
      track.append(el('span', 'flash-fill'));
      bar.append(track, el('span', 'flash-label'));
      text.append(bar);
    }
    const v = flashView(job);
    bar.className = `flash-bar flash-${v.cls}`;
    bar.querySelector('.flash-fill').style.width = v.percent === null ? '' : `${v.percent}%`;
    bar.querySelector('.flash-label').textContent = v.label;
    if (v.percent === null) bar.removeAttribute('aria-valuenow');
    else bar.setAttribute('aria-valuenow', String(v.percent));
    let title = `Flash job ${job.id || '?'}${job.port ? ` on ${job.port}` : ''}`;
    if (job.bytes_total) title += ` · ${job.bytes_done ?? 0} of ${job.bytes_total} bytes`;
    if (job.state === 'failed' && job.error) title += ` · ${job.error}`;
    bar.title = title;
  }

  /** Ist ``job`` ein älterer Stand desselben Jobs als ``known``? */
  function staleFlash(known, job) {
    if (!known || known.id !== job.id) return false;
    const rank = (j) => [FLASH_STATE_RANK[j.state] ?? 0, FLASH_PHASE_RANK[j.phase] ?? 0, Number(j.percent) || 0];
    const a = rank(known);
    const b = rank(job);
    for (let i = 0; i < a.length; i += 1) {
      if (a[i] !== b[i]) return b[i] < a[i];
    }
    return false;
  }

  /** Geladene Zeile mit dieser id in der aktuellen Ansicht (ids aufsteigend), sonst null. */
  function shownLine(id) {
    for (let i = S.shown.length - 1; i >= 0; i -= 1) {
      const line = S.shown[i];
      if (line.id === id) return line;
      if (line.id < id) break;
    }
    return null;
  }

  /**
   * FlashJob übernehmen (WS „flash“, Project.flash, GET /api/flash): merken und nur die eine
   * Zeile „Flash started …“ aktualisieren. Ist sie noch nicht da (Ereignis vor der Zeile) oder
   * nicht geladen, setzt makeRow den Balken beim Einfügen; eine ausgefilterte Zeile trägt ihn
   * verborgen mit.
   */
  function onFlash(job) {
    if (!job || typeof job !== 'object') return;
    const key = Number(job.start_line_id);
    if (job.start_line_id === null || job.start_line_id === undefined || !Number.isFinite(key)) return;
    if (staleFlash(S.flashJobs.get(key), job)) return;
    S.flashJobs.delete(key); // Einfügereihenfolge = Alter, für das Kappen
    S.flashJobs.set(key, job);
    while (S.flashJobs.size > FLASH_JOBS_MAX) S.flashJobs.delete(S.flashJobs.keys().next().value);
    const line = shownLine(key);
    if (line && line.$row) {
      const text = line.$row.querySelector('.c-text');
      if (text) renderFlashBar(text, job);
    }
  }

  /**
   * Laufenden bzw. letzten Job des Projekts holen (GET /api/flash?project=…). Fehler – etwa 404
   * bei einem älteren Daemon ohne diesen Endpunkt – werden still ignoriert.
   */
  async function loadFlashJob(pid = S.projectId) {
    if (!pid || S.stopped) return;
    let data;
    try {
      data = await api('GET', pq('/api/flash', pid));
    } catch {
      return;
    }
    if (data && data.job) onFlash(data.job);
  }

  function makeSeparator(line) {
    let label = `Session ${line.session}`;
    const info = S.sessions.get(line.session);
    if (info) {
      label += ` · ${reasonLabel(info)} · ${fmtDateTime(info.start)}`;
      if (info.port) label += ` · ${info.port}`;
      if (info.first_id !== null && info.first_id !== undefined && line.id > info.first_id) {
        label += ' · continued (start not loaded)';
      }
    } else {
      // system-Zeile beim Sitzungsstart, z. B. „Session 3 started (connect)“; ältere
      // History enthält noch die deutsche Form „Sitzung 3 beginnt (connect)“
      const m = /^(?:Session|Sitzung) \d+ \w+ \((.*)\)$/.exec(line.text || '');
      if (line.source === 'system' && m) {
        const parts = m[1].split(', reason=');
        label += ` · ${REASON_LABEL[parts[0]] || parts[0]}${parts[1] ? ` (${parts[1]})` : ''}`;
        label += ` · ${fmtDateTime(line.ts)}`;
      }
    }
    return el('div', 'session-sep', label);
  }

  function showEmptyHint(text) {
    if (S.emptyHint) S.emptyHint.remove();
    S.emptyHint = el('div', 'empty-hint', text);
    dom.log.append(S.emptyHint);
  }

  /** Zeilen ans Ende der Ansicht hängen; liefert die Zahl der sichtbaren neuen Zeilen. */
  function appendRows(lines) {
    if (S.emptyHint && lines.length > 0) {
      S.emptyHint.remove();
      S.emptyHint = null;
    }
    const frag = document.createDocumentFragment();
    let added = 0;
    for (const line of lines) {
      if (line.session !== null && line.session !== undefined && line.session !== S.lastRenderedSession) {
        line.$sep = makeSeparator(line);
        frag.append(line.$sep);
        S.lastRenderedSession = line.session;
      }
      line.$row = makeRow(line);
      const vis = matches(line);
      line.$row.hidden = !vis;
      if (vis) {
        S.visible += 1;
        added += 1;
      }
      frag.append(line.$row);
    }
    dom.log.append(frag);
    return added;
  }

  function detachRows(lines) {
    for (const line of lines) {
      line.$row = null;
      line.$sep = null;
    }
  }

  function renderView(lines) {
    detachRows(S.shown);
    S.shown = lines;
    S.visible = 0;
    S.lastRenderedSession = undefined;
    S.emptyHint = null;
    dom.log.replaceChildren();
    appendRows(lines);
    updateCount();
  }

  // ---------------------------------------------------------------- Filter

  function matches(line) {
    if (!S.filter.levels.has(line.level)) return false;
    if (!S.filter.sources.has(line.source)) return false;
    if (S.filter.re && !S.filter.re.test(line.text)) return false;
    return true;
  }

  function applyFilter() {
    S.visible = 0;
    for (const line of S.shown) {
      if (!line.$row) continue;
      const vis = matches(line);
      line.$row.hidden = !vis;
      if (vis) S.visible += 1;
    }
    updateCount();
    if (S.view === 'live' && S.autoScroll) scrollToEnd();
  }

  function readFilterInputs() {
    S.filter.levels = new Set(
      [...document.querySelectorAll('#level-filter input[data-level]')]
        .filter((i) => i.checked)
        .map((i) => i.dataset.level),
    );
    S.filter.sources = new Set(
      [...document.querySelectorAll('#source-filter input[data-source]')]
        .filter((i) => i.checked)
        .map((i) => i.dataset.source),
    );
    prefs.levels = [...S.filter.levels];
    prefs.sources = [...S.filter.sources];
    savePrefs();
  }

  function compileSearch() {
    const value = dom.search.value;
    let re = null;
    let error = null;
    if (value) {
      let src = value;
      let flags = '';
      if (src.startsWith('(?i)')) {
        src = src.slice(4);
        flags = 'i';
      }
      try {
        re = new RegExp(src, flags);
      } catch (e) {
        error = e.message;
      }
    }
    S.filter.re = re;
    dom.search.classList.toggle('invalid', error !== null);
    dom.searchError.hidden = error === null;
    dom.searchError.textContent = error === null ? '' : `Invalid regex: ${error}`;
    dom.searchError.title = dom.searchError.textContent;
  }

  function updateCount() {
    const total = S.shown.length;
    const where = S.view === 'live' ? 'live' : `session ${S.view}`;
    dom.count.textContent =
      S.visible === total ? `${total} lines · ${where}` : `${S.visible} of ${total} lines visible · ${where}`;
  }

  // ---------------------------------------------------------------- Live-Strom

  function onLine(line) {
    if (S.lastSeenId !== null && line.id <= S.lastSeenId) return; // schon da
    S.lastSeenId = line.id;
    S.pending.push(line);
    if (S.flushTimer === null) S.flushTimer = setTimeout(flush, FLUSH_MS);
  }

  function flush() {
    S.flushTimer = null;
    let batch = S.pending;
    S.pending = [];
    if (batch.length === 0) return;
    if (batch.length > LIVE_MAX) batch = batch.slice(-LIVE_MAX);
    for (const line of batch) S.live.push(line);
    let added = 0;
    if (S.view === 'live') added = appendRows(batch); // S.shown ist S.live
    trimLive();
    if (S.view === 'live') {
      if (S.autoScroll) {
        scrollToEnd();
      } else {
        S.newCount += added;
        updateNewLines();
      }
    }
    updateCount();
  }

  function trimLive() {
    const excess = S.live.length - LIVE_MAX;
    if (excess <= 0) return;
    const removed = S.live.splice(0, excess);
    for (const line of removed) {
      if (line.$row) {
        if (!line.$row.hidden) S.visible -= 1;
        line.$row.remove();
      }
      if (line.$sep) line.$sep.remove();
      line.$row = null;
      line.$sep = null;
    }
    // Die oberste verbliebene Zeile bekommt wieder einen Sitzungs-Trenner.
    const head = S.live[0];
    if (head && head.$row && !head.$sep && head.session !== null && head.session !== undefined) {
      head.$sep = makeSeparator(head);
      head.$row.before(head.$sep);
    }
  }

  function dropPending() {
    if (S.flushTimer !== null) clearTimeout(S.flushTimer);
    S.flushTimer = null;
    S.pending = [];
  }

  function resetLive(lines) {
    dropPending();
    S.live = lines.slice(-LIVE_MAX);
    if (S.view === 'live') {
      renderView(S.live);
      S.autoScroll = true;
      S.newCount = 0;
      updateNewLines();
      scrollToEnd();
    }
  }

  /** WS-Nachricht „cleared“: Verlauf des Projekts wurde gelöscht (auch aus anderem Browser). */
  function onCleared() {
    dropPending(); // ausstehende Zeilen gehören noch zum gelöschten Verlauf
    S.live = [];
    S.sessions = new Map();
    // Der Cursor (lastSeenId) bleibt: Zeilen-ids sind global und steigen weiter, die
    // Zeilen der neuen Sitzung kommen danach über den Strom.
    if (S.view !== 'live') {
      S.view = 'live';
      dom.banner.hidden = true;
    }
    dom.sessionSel.replaceChildren(option('', 'live (running)'));
    dom.sessionSel.value = '';
    renderView(S.live);
    jumpToEnd();
    showEmptyHint('History cleared – new lines will appear here.');
    refreshSessions();
  }

  /**
   * WS-Nachricht „lines_moved“ (nur im Strom von Unknown): Die Zeilen first_id..last_id des
   * Ports sind in das Projekt ``to`` gewandert. Der Bereich kann Zeilen anderer Verbindungen
   * einschließen; die Zeilen tragen keinen Port. Liegt der ganze Bereich in der geladenen
   * Live-Liste und umfasst er genau ``count`` Zeilen, nimmt die UI genau diese heraus – sonst
   * lädt sie die Ansicht neu (gebündelt, falls mehrere Meldungen kurz nacheinander kommen).
   */
  function onLinesMoved(pid, msg) {
    if (pid !== S.projectId) return;
    const count = Number(msg.count) || 0;
    const to = (msg.to && (msg.to.name || msg.to.id)) || '?';
    toast(`${count} line${count === 1 ? '' : 's'} moved to project ${to}`, 'info');
    const first = Number(msg.first_id);
    const last = Number(msg.last_id);
    if (!Number.isFinite(first) || !Number.isFinite(last)) return;
    if (S.flushTimer !== null) {
      clearTimeout(S.flushTimer);
      flush(); // ausstehende Zeilen gehören zur Live-Liste, bevor sie gefiltert wird
    }
    const inRange = (line) => line.id >= first && line.id <= last;
    const hits = S.live.filter(inRange).length;
    if (hits === 0 && !S.shown.some(inRange)) return; // nichts davon geladen
    const whole = S.view === 'live' && S.live[0].id <= first; // ganzer Bereich geladen
    if (!whole || hits !== count) {
      scheduleMovedReload();
      return;
    }
    const keepScroll = !S.autoScroll ? dom.wrap.scrollTop : null;
    S.live = S.live.filter((line) => !inRange(line));
    renderView(S.live);
    if (keepScroll === null) scrollToEnd();
    else dom.wrap.scrollTop = Math.min(keepScroll, dom.wrap.scrollHeight);
    if (S.live.length === 0) showEmptyHint('No lines in this project – new lines will appear here.');
  }

  /** Ansicht des gewählten Projekts nach lines_moved neu laden (mehrere Meldungen bündeln). */
  function scheduleMovedReload() {
    if (S.movedReload !== null) return;
    const gen = S.gen;
    S.movedReload = setTimeout(() => {
      S.movedReload = null;
      if (gen === S.gen && S.projectId && !S.stopped) selectProject(S.projectId, true);
    }, 300);
  }

  // ---------------------------------------------------------------- Auto-Scroll

  function atBottom() {
    const w = dom.wrap;
    return w.scrollHeight - w.scrollTop - w.clientHeight < 24;
  }

  function scrollToEnd() {
    dom.wrap.scrollTop = dom.wrap.scrollHeight;
    S.lastScrollTop = dom.wrap.scrollTop;
  }

  function updateNewLines() {
    const show = S.view === 'live' && !S.autoScroll;
    dom.newLines.hidden = !show;
    if (show) {
      dom.newLines.textContent =
        S.newCount > 0
          ? `${S.newCount} new line${S.newCount === 1 ? '' : 's'} ↓`
          : 'Auto-scroll paused – jump to end ↓';
    }
  }

  function onScroll() {
    const top = dom.wrap.scrollTop;
    if (S.view === 'live') {
      if (atBottom()) {
        if (!S.autoScroll) {
          S.autoScroll = true;
          S.newCount = 0;
          updateNewLines();
        }
      } else if (S.autoScroll && top < S.lastScrollTop - 2) {
        S.autoScroll = false; // Nutzer hat nach oben gescrollt
        updateNewLines();
      }
    }
    S.lastScrollTop = top;
  }

  function jumpToEnd() {
    S.autoScroll = true;
    S.newCount = 0;
    updateNewLines();
    scrollToEnd();
  }

  // ---------------------------------------------------------------- Ansichten

  async function showSession(nr) {
    const pid = S.projectId;
    if (!pid) return;
    const data = await run(() => api('GET', pq(`/api/lines?session=${encodeURIComponent(nr)}&last=${SESSION_MAX}`)));
    if (pid !== S.projectId) return; // inzwischen anderes Projekt
    if (!data) {
      dom.sessionSel.value = S.view === 'live' ? '' : String(S.view);
      return;
    }
    S.view = nr;
    renderView(data.lines);
    if (data.lines.length === 0) showEmptyHint('This session contains no lines.');
    const info = S.sessions.get(nr);
    let text = `Archive view: session ${nr}`;
    if (info) {
      text += ` · ${reasonLabel(info)} · ${fmtDateTime(info.start)} to ${info.end ? fmtDateTime(info.end) : 'now'}`;
    }
    text += ` · ${data.lines.length} lines`;
    if (data.truncated) text += ` (only the last ${SESSION_MAX})`;
    text += ' – new lines do not appear here.';
    dom.bannerText.textContent = text;
    dom.banner.hidden = false;
    updateNewLines();
    dom.wrap.scrollTop = 0;
    S.lastScrollTop = 0;
  }

  function showLive() {
    S.view = 'live';
    dom.sessionSel.value = '';
    dom.banner.hidden = true;
    renderView(S.live);
    jumpToEnd();
  }

  // ---------------------------------------------------------------- Projekte

  function findProject(ref) {
    if (ref === null || ref === undefined || ref === '') return null;
    const key = String(ref).toLowerCase();
    return S.projects.find((p) => p.id === ref) || S.projects.find((p) => p.name.toLowerCase() === key) || null;
  }

  function currentProject() {
    return S.projects.find((p) => p.id === S.projectId) || (S.status && S.status.id === S.projectId ? S.status : null);
  }

  /** Projektangabe aus dem URL-Hash (#project=<name>), sonst null. */
  function hashProject() {
    const h = location.hash.replace(/^#/, '');
    if (!h) return null;
    try {
      return new URLSearchParams(h).get('project');
    } catch {
      return null;
    }
  }

  function setHash(name) {
    const want = name ? `#project=${encodeURIComponent(name)}` : '';
    if (location.hash === want) return;
    try {
      history.replaceState(null, '', want || `${location.pathname}${location.search}`);
    } catch {
      if (want) location.hash = want;
    }
  }

  /** Erstes Projekt außer dem System-Projekt Unknown, sonst null. */
  function firstUserProject() {
    return S.projects.find((p) => !p.system) || null;
  }

  /** Ist das gewählte Projekt das System-Projekt Unknown? */
  function isSystemSelected() {
    const cur = currentProject();
    return Boolean(cur && cur.system);
  }

  /**
   * Welches Projekt zeigen? Gewähltes, sonst Hash, sonst localStorage, sonst das erste
   * Nicht-System-Projekt (Unknown nur, wenn es ausdrücklich gewählt wurde).
   */
  function pickProject() {
    return (
      S.projects.find((p) => p.id === S.projectId) ||
      findProject(hashProject()) ||
      findProject(prefs.project) ||
      findProject(prefs.projectName) ||
      firstUserProject()
    );
  }

  /** Neue Projektliste übernehmen (Dropdown, Name des gewählten Projekts). */
  function applyProjectList(list) {
    S.projects = Array.isArray(list) ? list : [];
    const cur = S.projects.find((p) => p.id === S.projectId);
    if (cur && cur.name !== S.projectName) {
      S.projectName = cur.name; // umbenannt (auch aus anderem Browser oder per CLI)
      setHash(cur.name);
      prefs.projectName = cur.name;
      savePrefs();
    }
    renderProjectSelect();
  }

  function updateProjectEntry(p) {
    const i = S.projects.findIndex((x) => x.id === p.id);
    if (i >= 0) S.projects[i] = p;
    else S.projects.push(p);
    applyProjectList(S.projects);
  }

  function renderProjectSelect() {
    const sig = JSON.stringify([
      S.projectId, S.projects.map((p) => [p.id, p.name, p.state, p.port, p.port_pinned, p.system]),
    ]);
    if (sig !== S.projectSig) {
      // nur bei Änderungen neu aufbauen – sonst schließt sich eine offene Auswahl
      S.projectSig = sig;
      const opts = [];
      if (S.projects.length === 0) opts.push(option('', '– no project –'));
      else if (!S.projectId) opts.push(option('', '– select project –'));
      for (const p of S.projects) {
        let o;
        if (p.system) {
          // System-Projekt Unknown: eigenes Symbol, als „system“ markiert
          o = option(p.id, `${SYSTEM_SYMBOL} ${p.name} (system)`);
          o.className = 'system';
          o.title = 'System project: lines of connections that are not assigned to any project';
        } else {
          o = option(p.id, `${STATE_SYMBOL[p.state] || '○'} ${p.name}`);
          o.className = `state-${p.state}`;
          o.title = `${STATE_LABEL[p.state] || p.state} · ${p.port ? `${portLabel(p)} @ ${p.baud} baud` : portLabel(p)}`;
        }
        opts.push(o);
      }
      dom.projectSel.replaceChildren(...opts);
      dom.projectSel.value = S.projectId || '';
    }
    const cur = S.projects.find((p) => p.id === S.projectId);
    const sys = Boolean(cur && cur.system);
    dom.projectDot.className = `dot state-${cur && !sys ? cur.state : 'unknown'}`;
    dom.projectDot.title = cur ? `${cur.name}: ${sys ? 'system project' : STATE_LABEL[cur.state] || cur.state}` : 'no project selected';
    dom.projectSel.title = cur ? `${cur.name} · ${sys ? 'system project' : STATE_LABEL[cur.state] || cur.state}` : '';
    dom.systemTag.hidden = !sys;
  }

  /** Alles Projektbezogene verwerfen: Socket, Cursor, Zeilen, Sitzungen, Ansicht. */
  function resetProjectView() {
    S.gen += 1;
    if (S.reconnectTimer !== null) {
      clearTimeout(S.reconnectTimer);
      S.reconnectTimer = null;
    }
    if (S.movedReload !== null) {
      clearTimeout(S.movedReload);
      S.movedReload = null;
    }
    const ws = S.ws;
    S.ws = null; // onclose/onmessage dieses Sockets werden ignoriert, kein Neuverbinden
    if (ws) ws.close();
    S.backoff = BACKOFF_MIN;
    dropPending();
    S.loaded = false;
    S.lastSeenId = null;
    S.status = null;
    S.devices = [];
    S.devicesSig = null;
    S.released = null;
    renderDevices();
    S.leaseDeadline = null;
    tickLease();
    S.configDirty = false;
    syncEmptyPortOption(); // ohne Status kein „auto: …“ eines anderen Projekts
    S.sessions = new Map();
    S.view = 'live';
    dom.banner.hidden = true;
    dom.sessionSel.replaceChildren(option('', 'live (running)'));
    dom.sessionSel.value = '';
    S.live = [];
    renderView(S.live);
    S.autoScroll = true;
    S.newCount = 0;
    updateNewLines();
  }

  /** Projekt als gewählt merken (Hash, localStorage, Dropdown) – ohne neu zu laden. */
  function setSelected(p) {
    S.projectId = p.id;
    S.projectName = p.name;
    S.noProject = false;
    dom.noProject.hidden = true;
    prefs.project = p.id;
    prefs.projectName = p.name;
    savePrefs();
    setHash(p.name);
    renderProjectSelect();
  }

  /** Auf ein Projekt wechseln: Ansicht, Sitzungen, Cursor und WebSocket neu aufbauen. */
  function selectProject(id, force = false) {
    const p = S.projects.find((x) => x.id === id);
    if (!p || S.stopped) return;
    if (!force && id === S.projectId && !S.noProject) return;
    resetProjectView();
    setSelected(p);
    setStatus(p); // Schnappschuss aus der Liste, bis der Strom den aktuellen Stand liefert
    connect();
  }

  /** Leerzustand: Es gibt kein Projekt. */
  function enterNoProject() {
    resetProjectView();
    S.noProject = true;
    S.projectId = null;
    S.projectName = null;
    setHash(null);
    renderProjectSelect();
    dom.noProject.hidden = false;
    dom.badge.className = 'badge state-unknown';
    dom.badge.textContent = 'no project';
    dom.badge.title = 'There is no project yet';
    dom.portInfo.textContent = '';
    dom.sessionInfo.textContent = '';
    dom.lastError.hidden = true;
    dom.lastError.textContent = '';
    showEmptyHint('There is no project yet – "Create project" creates one.');
    setConn('open');
    applyControls();
  }

  /** Das gewählte Projekt gibt es nicht mehr: auf ein anderes wechseln bzw. Leerzustand. */
  function projectGone(pid, name, own = false) {
    if (pid !== S.projectId) return;
    if (!own) toast(`Project ${name || ''} was deleted.`, 'info');
    S.listEpoch += 1;
    S.projects = S.projects.filter((p) => p.id !== pid);
    S.projectId = null;
    const next = firstUserProject();
    if (next) selectProject(next.id, true);
    else enterNoProject();
    refreshProjects();
  }

  /** Das gewählte Projekt hat eine neue id (WS project_deleted mit moved_to): dorthin wechseln. */
  function projectMoved(pid, newId) {
    if (pid !== S.projectId) return;
    S.movedTo = newId;
    const p = S.projects.find((x) => x.id === newId);
    if (p) {
      followMove(p);
      return;
    }
    resetProjectView(); // Socket der alten id schließen, kein Neuverbinden dorthin
    refreshProjects(); // die Liste kennt die neue id noch nicht: laden, dann followMove
  }

  function followMove(p) {
    S.movedTo = null;
    toast(`Project ${p.name} now has the ID ${p.id}.`, 'info');
    S.listEpoch += 1;
    S.projects = S.projects.filter((x) => x.id !== S.projectId);
    selectProject(p.id, true);
  }

  /** Nachfolger des verschwundenen gewählten Projekts: neue id aus moved_to, sonst gleicher Name. */
  function movedProject() {
    const byId = S.movedTo ? S.projects.find((p) => p.id === S.movedTo) : null;
    if (byId) return byId;
    const key = (S.projectName || '').toLowerCase();
    return key ? S.projects.find((p) => p.name.toLowerCase() === key) || null : null;
  }

  // ---------------------------------------------------------------- Popup „Running ESP32 detected“

  function connectionOf(port) {
    return S.connections.find((c) => samePort(c.port, port)) || null;
  }

  /** Verbindungen (aus /api/status) übernehmen: Board-Anzeige und Popup. */
  function applyConnections(list) {
    S.connections = Array.isArray(list) ? list : [];
    renderDevices();
    checkDetect();
  }

  /**
   * Popup öffnen, sobald eine Verbindung needs_assignment hat – eines zur Zeit, das nächste
   * nach dem Schließen. Läuft eine Anfrage des Popups, bleibt es, wie es ist. Ein ruhendes
   * Popup schließt, wenn seine Verbindung nicht mehr fragt (z. B. in einem anderen Browser
   * zugeordnet oder abgesteckt).
   */
  function checkDetect() {
    if (S.stopped || S.stopping) return;
    const d = S.detect;
    if (d) {
      if (d.busy) return;
      const conn = connectionOf(d.port);
      if (conn && conn.needs_assignment) {
        renderDetect(); // Zustand der Verbindung (z. B. flashing) sperrt Select/Autodetect
        return;
      }
      closeDetect();
    }
    if (dom.dialog.open) return; // Projekt-Dialog offen: beim nächsten Abfragen
    const conn = S.connections.find((c) => c.needs_assignment);
    if (conn) openDetect(conn);
  }

  function openDetect(conn) {
    // Eine schon bekannte Identität (z. B. per CLI identifiziert) zeigt gleich den passenden Stand.
    let phase = 'ask';
    if (conn.identity === 'known') phase = 'unknown_mac';
    else if (conn.identity === 'failed') phase = 'no_id';
    S.detect = { port: conn.port, phase, busy: false, mac: conn.mac, chip: conn.chip, message: null };
    dom.ddText.textContent =
      `A board on ${conn.port} is sending output, but it is not assigned to any project – ` +
      'its lines go to Unknown. Which project does it belong to?';
    fillDetectProjects(conn);
    dom.ddWait.textContent = '';
    setDetectError('');
    renderDetect();
    if (!dom.ddDialog.open) dom.ddDialog.showModal();
    (dom.ddProject.value ? dom.ddSelect : dom.ddProject).focus();
  }

  /** Dropdown: alle Projekte außer Unknown; vorgewählt ist ein Projekt, das den Port einträgt. */
  function fillDetectProjects(conn) {
    const users = S.projects.filter((p) => !p.system);
    const opts = [option('', users.length ? '– select project –' : '– no project – create one first')];
    for (const p of users) opts.push(option(p.id, p.port ? `${p.name} (${p.port})` : p.name));
    dom.ddProject.replaceChildren(...opts);
    const onPort = (conn.projects || []).find((ref) => users.some((p) => p.id === ref.id));
    dom.ddProject.value = onPort ? onPort.id : '';
  }

  function renderDetect() {
    const d = S.detect;
    if (!d) return;
    if (d.phase === 'unknown_mac') {
      dom.ddIdent.textContent =
        `ESP32 identified: ${d.mac || '?'}${d.chip ? ` (${d.chip})` : ''} – this board is not in any project yet. ` +
        'Select the project it belongs to; Select stores the board there.';
    } else if (d.phase === 'no_id') {
      dom.ddIdent.textContent =
        `No ESP32 ID${d.message ? `: ${d.message}` : ''}. Select a project for this connection or abort.`;
    } else {
      dom.ddIdent.textContent = '';
    }
    dom.ddIdent.hidden = d.phase === 'ask';
    dom.ddIdent.className = `dialog-text detect-ident detect-${d.phase}`;
    dom.ddAutodetect.hidden = d.phase !== 'ask'; // O1/O2: nur noch Select und Abort
    dom.ddWait.hidden = !d.busy || !dom.ddWait.textContent;
    dom.ddProject.disabled = d.busy;
    dom.ddAbort.disabled = d.busy;
    // flashing: der Daemon flasht diesen Port – identify/assign wären 409 port_flashing
    const conn = connectionOf(d.port);
    const flashing = Boolean(conn && conn.state === 'flashing');
    dom.ddAutodetect.disabled = d.busy || flashing;
    dom.ddSelect.disabled = d.busy || flashing || !dom.ddProject.value;
    for (const b of [dom.ddAutodetect, dom.ddSelect]) {
      if (b.dataset.title === undefined) b.dataset.title = b.title; // Tooltip aus index.html
      b.title = flashing ? 'The daemon is flashing this port right now – try again once it is done' : b.dataset.title;
    }
  }

  function setDetectBusy(busy, text = '') {
    const d = S.detect;
    if (!d) return;
    d.busy = busy;
    dom.ddWait.textContent = busy ? text : '';
    if (busy) setDetectError('');
    renderDetect();
  }

  function setDetectError(text) {
    dom.ddError.hidden = !text;
    dom.ddError.textContent = text || '';
  }

  function closeDetect() {
    S.detect = null;
    if (dom.ddDialog.open) dom.ddDialog.close();
  }

  /**
   * Popup nach einer Aktion schließen. Abfragen, die noch während der Anfrage gestartet
   * wurden, kennen den neuen Stand nicht (listEpoch verwirft sie) – sonst öffnete ein altes
   * needs_assignment das Popup für denselben Port erneut. Danach gleich neu abfragen (das
   * nächste Popup, Zustandspunkte).
   */
  function finishDetect() {
    S.listEpoch += 1;
    closeDetect();
    refreshProjects();
  }

  /** Nach einer Zuordnung das Projekt laden, dem die Verbindung jetzt gehört. */
  function showAssigned(ref) {
    const p = ref && ref.id ? S.projects.find((x) => x.id === ref.id) : null;
    if (p && p.id !== S.projectId) selectProject(p.id);
  }

  /** Select: Verbindung dem gewählten Projekt zuordnen (bei bekannter MAC wird sie dort eingetragen). */
  async function detectSelect() {
    const d = S.detect;
    if (!d || d.busy) return;
    const p = S.projects.find((x) => x.id === dom.ddProject.value && !x.system);
    if (!p) {
      setDetectError('Please select a project.');
      return;
    }
    setDetectBusy(true, `Assigning ${d.port} to project ${p.name} …`);
    let conn;
    try {
      conn = await withRegisterConfirm(p.name, (force) => {
        const body = { port: d.port, project: p.id };
        if (force) body.force = true;
        return api('POST', '/api/connections/assign', body);
      });
    } catch (e) {
      S.listEpoch += 1;
      setDetectBusy(false);
      setDetectError(failureText(e));
      return;
    }
    S.listEpoch += 1;
    if (S.detect !== d) return; // inzwischen geschlossen (z. B. Daemon beendet)
    setDetectBusy(false);
    if (conn === null) return; // Eintragen verneint: Popup bleibt offen
    finishDetect();
    const mac = conn.mac || d.mac;
    toast(mac ? `Board ${mac} on ${d.port} assigned to project ${p.name}` : `${d.port} assigned to project ${p.name}`, 'ok');
    showAssigned(conn.project || p);
  }

  /** Autodetect (ESP32 reset): MAC per esptool lesen; bekanntes Board → Projekt laden. */
  async function detectAutodetect() {
    const d = S.detect;
    if (!d || d.busy) return;
    setDetectBusy(true, `Reading the ESP32 ID on ${d.port} – the board restarts, this can take up to 20 s …`);
    let r;
    try {
      r = await api('POST', '/api/connections/identify', { port: d.port }, undefined, IDENTIFY_TIMEOUT_MS);
    } catch (e) {
      S.listEpoch += 1;
      setDetectBusy(false);
      setDetectError(failureText(e));
      return;
    }
    S.listEpoch += 1;
    if (S.detect !== d) return;
    setDetectBusy(false);
    const conn = r.connection || {};
    if (r.identified && conn.project) {
      finishDetect();
      toast(`Board ${conn.mac} is assigned to project ${conn.project.name} – its lines go there now`, 'ok');
      showAssigned(conn.project);
      return;
    }
    // O2: unbekannte MAC – Select trägt sie beim gewählten Projekt ein; O1: keine ESP32-ID
    d.phase = r.identified ? 'unknown_mac' : 'no_id';
    d.mac = conn.mac || null;
    d.chip = conn.chip || null;
    d.message = r.message || null;
    renderDetect();
    (dom.ddProject.value ? dom.ddSelect : dom.ddProject).focus();
    refreshProjects();
  }

  /** Abort: Popup verwerfen (bis zum Umstecken), die Zeilen bleiben in Unknown. */
  async function detectAbort() {
    const d = S.detect;
    if (!d || d.busy) return;
    setDetectBusy(true);
    try {
      await api('POST', '/api/connections/dismiss', { port: d.port });
    } catch (e) {
      if (!e || e.code !== 'not_found') toast(failureText(e)); // not_found: Port ist schon weg
    }
    if (S.detect !== d) return;
    finishDetect();
  }

  // ---------------------------------------------------------------- Board und Geräte des Projekts

  function devicesSig(list) {
    return JSON.stringify((list || []).map((d) => [d.mac, d.label, d.port]));
  }

  /** Board am eingetragenen Port aus Sicht des Projekts (board, board_owner; MAC der Verbindung). */
  function boardView(st) {
    const conn = st.port ? connectionOf(st.port) : null;
    const dev = (st.devices || []).find((d) => samePort(d.port, st.port)) || null;
    const mac = (conn && conn.mac) || (dev && dev.mac) || null;
    const label = dev && dev.label ? ` “${dev.label}”` : '';
    switch (st.board) {
      case 'own':
        return {
          cls: 'own',
          text: mac ? `own board ${mac}${label}` : 'own board (not identified)',
          title: 'The connection on this port is assigned to this project',
        };
      case 'other': {
        const owner = (st.board_owner && st.board_owner.name) || '?';
        return {
          cls: 'other',
          text: `board of project ${owner}${mac ? ` (${mac})` : ''}`,
          title:
            `The board on ${st.port} is assigned to project ${owner}: its lines go there, this project is in standby. ` +
            'Release (flashing) takes it over; if it is not registered for this project yet, the UI asks first.',
        };
      }
      case 'unknown': {
        let text = 'unknown board (not identified)';
        if (mac) text = `unknown board ${mac} (not in any project)`;
        else if (conn && conn.identity === 'failed') text = 'unknown board (no ESP32 ID)';
        else if (conn && conn.identity === 'identifying') text = 'identifying …';
        return {
          cls: 'unknown',
          text,
          title:
            'The connection on this port is not assigned to any project. If this is the only project with this port, ' +
            'it is connected; if several projects use the port, all of them are in standby until the board is assigned.',
        };
      }
      default:
        return { cls: 'none', text: 'none (no port)', title: 'The project has no port' };
    }
  }

  /** Geräteleiste: Board-Stand und Geräteliste des gewählten Projekts; bei Unknown ein Hinweis. */
  function renderDevices() {
    const st = S.status;
    if (!st || S.noProject || st.id !== S.projectId) {
      dom.deviceBar.hidden = true;
      return;
    }
    dom.deviceBar.hidden = false;
    const sys = Boolean(st.system);
    dom.systemInfo.hidden = !sys;
    dom.projectDevices.hidden = sys;
    if (sys) return;

    const b = boardView(st);
    dom.boardInfo.className = `board board-${b.cls}`;
    dom.boardInfo.textContent = b.text;
    dom.boardInfo.title = b.title;

    const list = S.devicesSig === devicesSig(st.devices) ? S.devices : st.devices || [];
    const items = [];
    if (list.length === 0) items.push(el('span', 'muted', 'none'));
    for (const d of list) {
      const item = el('span', 'device');
      item.append(el('code', 'dev-mac', d.mac));
      item.append(el('span', d.label ? 'dev-label' : 'dev-label muted', d.label || 'no label'));
      if (d.port) item.append(el('span', 'dev-port', `@ ${d.port}`));
      if (d.chip) item.append(el('span', 'dev-chip muted', d.chip));
      const others = otherProjects(d, st.id);
      if (others.length) {
        const also = el('span', 'dev-also muted', `also in: ${others.join(', ')}`);
        also.title = 'The board is also registered for these projects (same board, other compatible firmware)';
        item.append(also);
      }
      if (d.last_seen) item.title = `first seen ${fmtDateTime(d.first_seen)} · last seen ${fmtDateTime(d.last_seen)}`;
      const edit = el('button', 'icon dev-btn', '✎');
      edit.type = 'button';
      edit.title = `Edit the label of ${d.mac}`;
      edit.setAttribute('aria-label', edit.title);
      edit.addEventListener('click', () => editDeviceLabel(d));
      const del = el('button', 'icon dev-btn danger', '✕');
      del.type = 'button';
      del.title = `Remove board ${d.mac} from this project`;
      del.setAttribute('aria-label', del.title);
      del.addEventListener('click', () => removeDevice(d));
      edit.disabled = S.stopped;
      del.disabled = S.stopped;
      item.append(edit, del);
      items.push(item);
    }
    dom.deviceList.replaceChildren(...items);
  }

  /** Namen der übrigen Projekte, für die ein Gerät eingetragen ist (Device.projects, ohne ``pid``). */
  function otherProjects(d, pid) {
    return (Array.isArray(d.projects) ? d.projects : []).filter((p) => p.id !== pid).map((p) => p.name || p.id);
  }

  /** Geräte des gewählten Projekts mit Chip und Zeitstempeln laden (GET /api/devices?project=…). */
  async function loadDevices() {
    const st = S.status;
    const pid = S.projectId;
    if (!st || !pid || st.system || S.stopped) return;
    const sig = devicesSig(st.devices);
    let data;
    try {
      data = await api('GET', pq('/api/devices', pid));
    } catch {
      return; // die Liste aus dem Status reicht zur Not
    }
    if (pid !== S.projectId) return;
    S.devices = Array.isArray(data.devices) ? data.devices : [];
    S.devicesSig = sig;
    renderDevices();
  }

  /** Label eines Geräts ändern (PUT /api/devices/{mac}); leer löscht es. */
  async function editDeviceLabel(d) {
    const pid = S.projectId;
    const name = S.projectName;
    if (!pid || S.stopped) return;
    const input = window.prompt(
      `Label for board ${d.mac} (up to ${LABEL_MAX} characters, empty = no label):`,
      d.label || '',
    );
    if (input === null) return;
    const label = input.trim();
    if (label.length > LABEL_MAX) {
      toast(`The label may have at most ${LABEL_MAX} characters.`);
      return;
    }
    const dev = await run(() =>
      withRegisterConfirm(name, (force) => {
        const body = { project: pid, label: label || null };
        if (force) body.force = true;
        return api('PUT', devicePath(d.mac), body);
      }),
    );
    if (!dev) return;
    toast(label ? `Label of ${d.mac} set to “${label}”` : `Label of ${d.mac} removed`, 'ok');
    if (pid === S.projectId) {
      S.devicesSig = null;
      loadDevices();
    }
  }

  /**
   * Gerät nach Rückfrage aus diesem Projekt austragen (DELETE /api/devices/{mac}?project=…);
   * seine übrigen Projekte behalten es.
   */
  async function removeDevice(d) {
    const pid = S.projectId;
    const name = S.projectName;
    if (!pid || S.stopped) return;
    const others = otherProjects(d, pid);
    const after = others.length
      ? `It stays registered for ${others.join(', ')}.`
      : 'It is not registered for any other project; until it is assigned again, its lines go to Unknown.';
    if (!window.confirm(`Remove board ${d.mac} from project ${name}? ${after}`)) {
      return;
    }
    const r = await run(() => api('DELETE', pq(devicePath(d.mac), pid)));
    if (!r) return;
    toast(`Board ${d.mac} removed from project ${name}`, 'ok');
    if (pid === S.projectId) {
      S.devicesSig = null;
      loadDevices();
    }
  }

  /**
   * Projektliste und Verbindungen neu laden (alle 3 s, /api/status): Zustandspunkte,
   * Umbenennen, Löschen, neue Projekte, Board-Anzeige und Popup „Running ESP32 detected“.
   */
  async function refreshProjects() {
    if (S.stopped || S.stopping) return;
    const epoch = S.listEpoch;
    let data;
    try {
      data = await api('GET', '/api/status');
    } catch {
      // ohne Live-Strom (Leerzustand) zeigt nur diese Abfrage, ob der Daemon da ist
      if (S.noProject && !S.stopped) setConn('unreachable');
      return;
    }
    if (epoch !== S.listEpoch || S.stopped) return; // inzwischen selbst geändert
    applyProjectList(data.projects);
    applyConnections(data.connections);
    if (S.noProject) {
      setConn('open');
      if (firstUserProject()) {
        const p = pickProject();
        if (p) selectProject(p.id, true);
      }
    } else if (S.projectId && !S.projects.some((p) => p.id === S.projectId)) {
      const moved = movedProject(); // umgeschlüsselt (auch per CLI, ohne offenen Live-Strom)
      if (moved) followMove(moved);
      else projectGone(S.projectId, S.projectName);
    }
  }

  // ---------------------------------------------------------------- Projekt-Dialog (anlegen/ändern)

  function setDialogError(text) {
    dom.pdError.hidden = !text;
    dom.pdError.textContent = text || '';
  }

  async function loadDialogPorts() {
    let data;
    try {
      data = await api('GET', '/api/ports');
    } catch {
      return; // freie Eingabe geht trotzdem
    }
    const opts = [];
    for (const p of data.ports) {
      let label = p.description && p.description !== 'n/a' && p.description !== p.port ? p.description : '';
      const extra = portExtra(p);
      if (extra) label += `${label ? ' ' : ''}${extra}`;
      opts.push(option(p.port, label || p.port));
    }
    dom.pdPortList.replaceChildren(...opts);
  }

  /** Fester Port eines Projekts ('' ohne Festlegung – dann ist port der automatisch gefundene). */
  function pinnedPort(p) {
    return p && p.port_pinned && p.port ? p.port : '';
  }

  /** Wirksamer Port eines Projekts für Anzeigen: ohne Festlegung mit „auto“. */
  function portLabel(p) {
    if (!p.port) return p.port_pinned === false ? 'auto – no board connected' : 'no port configured';
    return p.port_pinned === false ? `${p.port} (auto)` : p.port;
  }

  /** Zusatz zu einem Port aus /api/ports: automatisch, Board (MAC) und Projekt der Verbindung. */
  function portExtra(p) {
    const parts = [];
    if (p.auto) parts.push('auto');
    if (p.mac) parts.push(`board ${p.mac}`);
    if (p.used_by) parts.push(`project ${p.used_by}`);
    else if (p.in_use) parts.push('open, not assigned');
    return parts.length ? `(${parts.join(', ')})` : '';
  }

  function openProjectDialog(mode) {
    if (S.stopped) return;
    const cur = mode === 'edit' ? currentProject() : null;
    if (mode === 'edit' && (!cur || cur.system)) return; // Unknown lässt sich nicht ändern
    S.dialogMode = mode;
    dom.pdTitle.textContent = cur ? `Edit project ${cur.name}` : 'Create project';
    dom.pdSubmit.textContent = cur ? 'Save' : 'Create';
    dom.pdName.value = cur ? cur.name : '';
    // nur der feste Port steht im Feld; ein automatisch gefundener Port ist keine Festlegung
    const pinned = cur ? pinnedPort(cur) : '';
    dom.pdPort.value = pinned;
    dom.pdPort.placeholder = pinned ? 'empty = unchanged' : 'e.g. COM3 – empty = find the board automatically';
    // „no fixed port“ (Festlegung entfernen) nur beim Ändern eines Projekts mit festem Port
    dom.pdNoPortRow.hidden = !pinned;
    dom.pdNoPort.checked = false;
    dom.pdPort.disabled = false;
    dom.pdBaud.value = String(cur ? cur.baud : DEFAULT_BAUD);
    // ID: beim Anlegen optional vorgebbar, beim Ändern nur anzeigen und kopieren
    dom.pdIdLabel.textContent = cur ? 'ID' : 'ID (optional, UUID)';
    dom.pdId.value = cur ? cur.id : '';
    dom.pdId.readOnly = Boolean(cur);
    dom.pdId.placeholder = cur ? '' : 'empty = generate a new UUID';
    dom.pdIdCopy.hidden = !cur;
    dom.pdSubmit.disabled = false;
    setDialogError('');
    loadDialogPorts();
    if (!dom.dialog.open) dom.dialog.showModal();
    dom.pdName.focus();
    dom.pdName.select();
  }

  async function submitProjectDialog(ev) {
    ev.preventDefault();
    const create = S.dialogMode !== 'edit';
    const name = dom.pdName.value.trim();
    const port = dom.pdPort.value.trim();
    const baudText = dom.pdBaud.value.trim();
    const idText = create ? dom.pdId.value.trim() : '';
    let baud = null;
    if (!name) {
      setDialogError('Please enter a name.');
      return;
    }
    if (idText && !UUID_RE.test(idText)) {
      setDialogError('The ID must be a UUID (8-4-4-4-12 hex digits, e.g. from .dbgmon.json) – or stay empty.');
      return;
    }
    if (baudText) {
      baud = Number(baudText);
      if (!Number.isInteger(baud) || baud <= 0) {
        setDialogError('The baud rate must be a positive integer.');
        return;
      }
    }
    let request;
    const meta = {}; // HTTP-Status: POST mit id liefert 200, wenn es das Projekt schon gab
    // Felder werden nur geschickt, wenn sie sich ändern; "port": null nur bei „no port“.
    // Mehrere Projekte dürfen denselben Port eintragen – es gibt keine Port-Übernahme.
    if (create) {
      const body = { name };
      if (port) body.port = port;
      if (baud !== null) body.baud = baud;
      if (idText) body.id = idText.toLowerCase();
      request = () => api('POST', '/api/projects', body, meta);
    } else {
      const cur = currentProject();
      if (!cur) {
        dom.dialog.close();
        return;
      }
      const body = {};
      if (name !== cur.name) body.name = name;
      if (dom.pdNoPort.checked && cur.port_pinned) body.port = null; // Festlegung entfernen
      else if (port && port !== pinnedPort(cur)) body.port = port;
      if (baud !== null && baud !== cur.baud) body.baud = baud;
      if (Object.keys(body).length === 0) {
        dom.dialog.close(); // nichts geändert
        return;
      }
      request = () => api('PATCH', projectPath(cur.id), body);
    }
    dom.pdSubmit.disabled = true;
    let p;
    try {
      p = await request();
    } catch (e) {
      const msg = failureText(e); // z. B. name_taken, port_released
      setDialogError(msg);
      toast(msg);
      dom.pdSubmit.disabled = false;
      return;
    }
    dom.pdSubmit.disabled = false;
    dom.dialog.close();
    S.listEpoch += 1; // laufende Listen-Abfragen kennen die Änderung noch nicht
    if (create) {
      if (meta.status === 200) toast(`Project ${p.name} with this ID already exists – unchanged`, 'info');
      else toast(`Project ${p.name} created`, 'ok');
      updateProjectEntry(p);
      selectProject(p.id, true);
    } else {
      toast(`Project ${p.name} saved`, 'ok');
      if (p.id === S.projectId) {
        S.configDirty = false;
        setStatus(p);
        loadPorts();
      } else {
        updateProjectEntry(p);
      }
    }
    refreshProjects();
  }

  /** ID aus dem Bearbeiten-Dialog in die Zwischenablage (Fallback: Auswahl + execCommand). */
  async function copyProjectId() {
    const id = dom.pdId.value;
    if (!id) return;
    try {
      await navigator.clipboard.writeText(id);
    } catch {
      dom.pdId.focus();
      dom.pdId.select();
      let ok = false;
      try {
        ok = document.execCommand('copy');
      } catch {
        ok = false;
      }
      if (!ok) {
        toast('Copying not possible – the ID is selected (Ctrl+C).', 'info');
        return;
      }
    }
    toast('ID copied', 'ok');
  }

  async function deleteProject() {
    const pid = S.projectId;
    const name = S.projectName;
    if (!pid || isSystemSelected()) return; // Unknown lässt sich nicht löschen
    if (!window.confirm(`Permanently delete project ${name} with all its lines and sessions?`)) return;
    dom.btnProjectDelete.disabled = true;
    const r = await run(() => api('DELETE', projectPath(pid)));
    applyControls();
    if (!r) return;
    toast(`Project ${name} deleted`, 'ok');
    projectGone(pid, name, true);
  }

  async function clearProject() {
    const pid = S.projectId;
    const name = S.projectName;
    if (!pid) return;
    if (!window.confirm(`Delete all lines and sessions of ${name}?`)) return;
    dom.btnClear.disabled = true;
    const r = await run(() => api('POST', projectPath(pid, '/clear')));
    applyControls();
    if (!r) return;
    toast(`History of ${name} cleared (${r.cleared.lines} lines, ${r.cleared.sessions} sessions)`, 'ok');
    if (pid !== S.projectId) return;
    setStatus(r.project);
    // Die Ansicht leert die WS-Nachricht „cleared“ (danach kommen die Zeilen der neuen
    // Sitzung). Ohne offenen Live-Strom käme sie nicht an: dann neu laden.
    if (!S.ws || S.ws.readyState !== WebSocket.OPEN) selectProject(pid, true);
  }

  // ---------------------------------------------------------------- Status

  /** Status (Project-Objekt) des gewählten Projekts anzeigen; andere Projekte ignorieren. */
  function setStatus(st) {
    if (!st || st.id !== S.projectId) return;
    const prev = S.status;
    S.status = st;
    updateProjectEntry(st);

    if (st.system) {
      // Unknown hat nie einen Port: statt „no port“ als System-Projekt kennzeichnen
      dom.badge.className = 'badge state-system';
      dom.badge.textContent = 'system';
      dom.badge.title = 'System project: lines of connections that are not assigned to any project';
      dom.portInfo.textContent = 'unassigned connections';
    } else {
      dom.badge.className = `badge state-${st.state}`;
      dom.badge.textContent = STATE_LABEL[st.state] || st.state;
      dom.badge.title = `State since ${fmtDateTime(st.state_since)}`;
      // wirksamer Port; ohne Festlegung mit „auto“ (der Daemon findet das Board an jedem Port)
      dom.portInfo.textContent = st.port ? `${portLabel(st)} @ ${st.baud} baud` : portLabel(st);
    }
    if (st.state !== 'released') S.released = null;
    dom.sessionInfo.textContent = st.session !== null && st.session !== undefined ? `Session ${st.session}` : 'no session';
    dom.lastError.hidden = !st.last_error;
    dom.lastError.textContent = st.last_error ? `Error: ${st.last_error}` : '';
    dom.lastError.title = st.last_error || '';

    if (st.state === 'released' && st.lease_remaining_s !== null && st.lease_remaining_s !== undefined) {
      S.leaseDeadline = performance.now() + st.lease_remaining_s * 1000;
    } else {
      S.leaseDeadline = null;
    }
    tickLease();

    if (st.flash) onFlash(st.flash); // laufender Job: Balken auch nach einem Neuladen
    // Flash zu Ende, während der Strom das Ende nicht lieferte (z. B. Neuverbinden): Endstand holen
    if (prev && prev.id === st.id && prev.state === 'flashing' && st.state !== 'flashing') loadFlashJob(st.id);

    if (st.state === 'standby') {
      dom.btnReset.title = dom.btnSend.title =
        'Standby: the board on this port is assigned to another project, or to none while several projects use the port – no send/reset';
    } else if (st.state === 'flashing') {
      dom.btnReset.title = dom.btnSend.title = 'Flashing: the daemon is flashing this port – no send/reset until it is done';
    } else {
      dom.btnReset.title = st.state === 'connected' ? 'Reset the board via RTS' : 'only with a connected port';
      dom.btnSend.title = '';
    }
    applyControls();

    syncConfigInputs();
    if (prev && prev.session !== st.session) refreshSessions();
    renderDevices();
    if (!st.system && devicesSig(st.devices) !== S.devicesSig) loadDevices(); // Chip, Zeitstempel
  }

  /**
   * Knöpfe/Eingaben, die die API brauchen: gesperrt bei beendetem Daemon bzw. ohne Projekt.
   * Beim System-Projekt Unknown zusätzlich alles zu Ändern, Löschen, Port und Senden.
   */
  function applyControls() {
    const st = S.status;
    const stopped = S.stopped;
    const off = stopped || !S.projectId;
    const sys = isSystemSelected();
    // Obfuscate wirkt auch auf den Marker: auch beim System-Projekt abschaltbar, sonst bliebe
    // der Marker dort gesperrt
    for (const c of [dom.sessionSel, dom.btnMark, dom.btnClear, dom.obfuscate]) {
      c.disabled = off;
    }
    for (const c of [
      dom.portSel,
      dom.portsRefresh,
      dom.baud,
      dom.configApply,
      dom.releaseTimeout,
      dom.sendInput,
      dom.btnSend,
      dom.btnProjectEdit,
      dom.btnProjectDelete,
    ]) {
      c.disabled = off || sys;
    }
    dom.projectSel.disabled = stopped || S.projects.length === 0;
    dom.btnProjectAdd.disabled = stopped;
    dom.btnCreateFirst.disabled = stopped;
    dom.btnShutdown.disabled = stopped;
    dom.btnRelease.disabled = off || sys || !(st && st.port);
    dom.btnAcquire.disabled = off || sys || !st || st.state !== 'released';
    dom.btnReset.disabled = off || sys || !st || st.state !== 'connected';
    // standby: Port offen, aber das Board ist einem anderen Projekt zugeordnet bzw. keinem,
    // während mehrere Projekte den Port eintragen (send/reset wären 409)
    if (st && st.state === 'standby') dom.btnSend.disabled = true;
    // flashing: der Daemon flasht den Port (esptool) – Send/Reset wären 409 port_not_connected,
    // Release, Acquire und Port-/Baud-Änderung 409 port_flashing
    if (st && st.state === 'flashing') {
      for (const c of [dom.btnSend, dom.btnReset, dom.btnRelease, dom.btnAcquire, dom.portSel, dom.baud, dom.configApply]) {
        c.disabled = true;
      }
    }
    // Obfuscate: ein Marker stünde im Klartext im Verlauf – Geheimnis nie versehentlich markieren
    if (dom.obfuscate.checked) dom.btnMark.disabled = true;
    dom.btnMark.title = dom.obfuscate.checked ? MARK_TITLE_OBFUSCATED : MARK_TITLE;
    for (const b of dom.deviceList.querySelectorAll('button')) b.disabled = stopped;
  }

  function tickLease() {
    if (S.leaseDeadline === null) {
      dom.lease.hidden = true;
      return;
    }
    const remaining = (S.leaseDeadline - performance.now()) / 1000;
    dom.lease.hidden = false;
    dom.lease.textContent = remaining > 0 ? `Release ends in ${fmtDuration(remaining)}` : 'Release expiring …';
  }

  function setConn(state, retryMs) {
    dom.conn.className = `conn conn-${state === 'unreachable' ? 'down' : state}`;
    S.reconnectAt = state === 'down' ? performance.now() + retryMs : null;
    if (state === 'open') dom.conn.textContent = 'Daemon: connected';
    else if (state === 'connecting') dom.conn.textContent = 'Daemon: connecting …';
    else if (state === 'stopped') dom.conn.textContent = 'Daemon: stopped';
    else if (state === 'unreachable') dom.conn.textContent = 'Daemon unreachable';
    else tickConn();
    dom.top.classList.toggle('stale', state !== 'open');
  }

  function tickConn() {
    if (S.reconnectAt === null) return;
    const s = Math.max(0, Math.ceil((S.reconnectAt - performance.now()) / 1000));
    dom.conn.textContent = `Daemon unreachable – retrying in ${s} s`;
  }

  // ---------------------------------------------------------------- Port-Konfiguration

  function ensurePortOption(port) {
    if (!port) return;
    if (![...dom.portSel.options].some((o) => o.value === port)) {
      dom.portSel.append(option(port, `${port} (configured)`));
    }
  }

  /**
   * Text des Leer-Eintrags der Port-Auswahl: ohne Festlegung der automatisch gefundene Port
   * (bzw. „no board connected“), sonst „select port“ – auch beim System-Projekt und bei
   * einem Daemon ohne port_pinned.
   */
  function autoPortText(st) {
    if (!st || st.system || st.port_pinned !== false) return '– select port –';
    return st.port ? `– auto: ${st.port} –` : '– auto: no board connected –';
  }

  /** Leer-Eintrag (Wert '') anlegen bzw. seinen Text auffrischen – die Auswahl bleibt, wie sie ist. */
  function syncEmptyPortOption() {
    let o = [...dom.portSel.options].find((x) => x.value === '');
    if (!o) {
      o = option('', '');
      dom.portSel.prepend(o);
    }
    o.textContent = autoPortText(S.status);
  }

  function syncConfigInputs() {
    const st = S.status;
    syncEmptyPortOption(); // auch bei configDirty: nur der Text, nie der gewählte Wert
    if (!st || S.configDirty) return;
    // nur ein fester Port steht in der Auswahl: „Apply“ legt sonst nichts versehentlich fest
    const pinned = pinnedPort(st);
    ensurePortOption(pinned);
    dom.portSel.value = pinned;
    dom.baud.value = st.baud ?? '';
  }

  async function loadPorts() {
    const data = await run(() => api('GET', '/api/ports'));
    if (!data) return;
    const keep = S.configDirty ? dom.portSel.value : pinnedPort(S.status);
    dom.portSel.replaceChildren(option('', autoPortText(S.status)));
    for (const p of data.ports) {
      let label = p.port;
      if (p.description && p.description !== 'n/a' && p.description !== p.port) label += ` – ${p.description}`;
      const extra = portExtra(p);
      if (extra) label += ` ${extra}`;
      const o = option(p.port, label);
      o.title = p.hwid || '';
      dom.portSel.append(o);
    }
    ensurePortOption(keep);
    dom.portSel.value = keep;
  }

  /** „Übernehmen“: Port und Baudrate des gewählten Projekts setzen (PATCH /api/projects/<id>). */
  async function applyConfig() {
    const pid = S.projectId;
    if (!pid) return;
    const body = {};
    if (dom.portSel.value) body.port = dom.portSel.value;
    const baudText = dom.baud.value.trim();
    if (baudText) {
      const baud = Number(baudText);
      if (!Number.isInteger(baud) || baud <= 0) {
        toast('The baud rate must be a positive integer.');
        return;
      }
      body.baud = baud;
    }
    if (!body.port && !body.baud) {
      toast('Please select a port or enter a baud rate.');
      return;
    }
    dom.configApply.disabled = true;
    const st = await run(() => api('PATCH', projectPath(pid), body));
    applyControls();
    if (st && st.id === S.projectId) {
      S.configDirty = false;
      setStatus(st);
      toast(`Configuration set: ${st.port} @ ${st.baud} baud`, 'ok');
      loadPorts();
    }
  }

  // ---------------------------------------------------------------- Port-Aktionen

  /**
   * Release (z. B. zum Flashen) mit Flash-Schutz: Der Daemon identifiziert das Board ggf.
   * zuerst (bis etwa 20 s). Ist es nur für andere Projekte eingetragen (409 device_owned),
   * trägt die UI es nur nach Rückfrage per force_flash zusätzlich für dieses Projekt ein (die
   * anderen behalten es). Den Port der Antwort merkt sie sich für acquire.
   */
  async function release() {
    const pid = S.projectId;
    const name = S.projectName;
    if (!pid) return;
    const timeout = Number(dom.releaseTimeout.value);
    if (!Number.isFinite(timeout) || timeout < 1 || timeout > 3600) {
      toast('The timeout must be between 1 and 3600 seconds.');
      return;
    }
    prefs.releaseTimeout = timeout;
    savePrefs();
    dom.btnRelease.disabled = true;
    const r = await run(() =>
      withRegisterConfirm(name, (force) => {
        const body = { timeout_s: timeout };
        if (force) body.force_flash = true;
        return api('POST', pq('/api/port/release', pid), body, undefined, RELEASE_TIMEOUT_MS);
      }),
    );
    applyControls();
    if (r === null) {
      toast('Port not released – the board is not registered for this project.', 'info');
      return;
    }
    if (!r) return;
    if (r.released) S.released = { pid, port: r.port };
    if (pid === S.projectId) setStatus(r.status);
    if (!r.released) {
      toast('Port was not released.', 'info');
      return;
    }
    toast(`Port ${r.port} released for ${timeout} s`, 'ok');
    if (r.forced) toast(`Board ${r.mac} also registered for project ${name}`, 'info');
  }

  /** Acquire: mit dem Port der eigenen Freigabe (Body {port}), sonst der eingetragene Port. */
  async function acquire() {
    const pid = S.projectId;
    if (!pid) return;
    const rel = S.released && S.released.pid === pid && S.released.port ? S.released : null;
    const st = await run(() => api('POST', pq('/api/port/acquire', pid), rel ? { port: rel.port } : undefined));
    if (!st) return;
    S.released = null;
    setStatus(st);
  }

  async function reset() {
    if (!S.projectId) return;
    if (!window.confirm(`Really reset the board of ${S.projectName} (RTS pulse)?`)) return;
    const st = await run(() => api('POST', pq('/api/reset')));
    if (st) {
      setStatus(st);
      toast('Reset triggered', 'ok');
    }
  }

  // ---------------------------------------------------------------- Daemon beenden

  async function shutdownDaemon() {
    if (!window.confirm(SHUTDOWN_CONFIRM)) return;
    dom.btnShutdown.disabled = true;
    const r = await run(() => api('POST', '/api/shutdown', { reason: 'web UI' }));
    if (!r) {
      dom.btnShutdown.disabled = S.stopped;
      return;
    }
    // Ab jetzt kein Neuverbinden mehr. Der Live-Strom liefert noch die Zeile
    // „Daemon wird beendet …“ und dann {"type":"shutdown"}; kommt das nicht (oder
    // gibt es gar keinen Strom, z. B. ohne Projekt), gilt der Daemon nach
    // SHUTDOWN_WAIT_MS trotzdem als beendet.
    S.stopping = true;
    dom.conn.textContent = 'Daemon: stopping …';
    S.stoppingTimer = setTimeout(enterStopped, SHUTDOWN_WAIT_MS);
  }

  /** Daemon ist beendet: Live-Strom zu, kein Neuverbinden, API-Knöpfe sperren. */
  function enterStopped() {
    if (S.stoppingTimer !== null) clearTimeout(S.stoppingTimer);
    S.stoppingTimer = null;
    S.stopping = false;
    if (S.stopped) return;
    S.stopped = true;
    if (S.reconnectTimer !== null) {
      clearTimeout(S.reconnectTimer);
      S.reconnectTimer = null;
    }
    const ws = S.ws;
    S.ws = null; // onclose dieses Sockets löst kein Neuverbinden mehr aus
    if (ws) ws.close();
    if (S.flushTimer !== null) {
      clearTimeout(S.flushTimer);
      flush(); // letzte Zeilen (z. B. „Daemon wird beendet …“) noch anzeigen
    }
    if (dom.dialog.open) dom.dialog.close();
    closeDetect();
    S.leaseDeadline = null;
    tickLease();
    dom.badge.className = 'badge state-unknown';
    dom.badge.textContent = 'stopped';
    dom.badge.title = 'The daemon has been stopped';
    setConn('stopped');
    dom.daemonDown.hidden = false;
    applyControls();
    dom.btnReconnect.focus();
  }

  /** „Erneut verbinden“: nur wenn /api/status antwortet, zurück in die Live-Ansicht. */
  async function reconnectDaemon() {
    dom.btnReconnect.disabled = true;
    let st;
    try {
      st = await api('GET', '/api/status');
    } catch {
      toast('Daemon unreachable – start it first with ./run.sh or run.bat.');
      return;
    } finally {
      dom.btnReconnect.disabled = false;
    }
    if (!S.stopped) return; // inzwischen schon verbunden
    S.stopped = false;
    S.backoff = BACKOFF_MIN;
    dom.daemonDown.hidden = true;
    showVersion(st.version);
    applyProjectList(st.projects);
    applyConnections(st.connections);
    const p = pickProject();
    if (!p) {
      enterNoProject();
    } else if (p.id === S.projectId && S.loaded) {
      // dasselbe Projekt: Ansicht behalten, mit after=<letzte id> weiterlesen
      setStatus(p);
      refreshSessions();
      loadPorts();
      connect();
    } else {
      selectProject(p.id, true); // Projekt gibt es nicht mehr (z. B. andere History)
    }
  }

  // ---------------------------------------------------------------- Sitzungen

  async function refreshSessions() {
    const pid = S.projectId;
    if (!pid) return;
    let data;
    try {
      data = await api('GET', pq(`/api/sessions?last=${SESSION_LIST}`, pid));
    } catch {
      return;
    }
    if (pid !== S.projectId) return; // inzwischen anderes Projekt
    applySessions(data);
  }

  /** Sitzungsliste (Antwort von /api/sessions) übernehmen: Trenner-Infos und Auswahl. */
  function applySessions(data) {
    S.sessions = new Map(data.sessions.map((s) => [s.session, s]));
    const keep = dom.sessionSel.value;
    dom.sessionSel.replaceChildren(option('', 'live (running)'));
    for (const s of data.sessions) {
      let label = `Session ${s.session} · ${fmtDateTime(s.start)} · ${reasonLabel(s)}`;
      if (s.end === null || s.end === undefined) label += ' · running';
      dom.sessionSel.append(option(String(s.session), label));
    }
    if (keep && ![...dom.sessionSel.options].some((o) => o.value === keep)) {
      dom.sessionSel.append(option(keep, `Session ${keep}`));
    }
    dom.sessionSel.value = keep;
  }

  // ---------------------------------------------------------------- Senden und Marker

  function pushHistory(text) {
    if (!text) return;
    if (S.history[S.history.length - 1] !== text) S.history.push(text);
    if (S.history.length > HISTORY_MAX) S.history.shift();
    S.historyPos = -1;
  }

  async function send() {
    if (!S.projectId) return;
    if (S.status && S.status.state === 'standby') {
      toast('Standby: the board on this port is not assigned to this project – nothing sent. Assign it first.', 'info');
      return;
    }
    if (S.status && S.status.state === 'flashing') {
      toast('The daemon is flashing this port – nothing sent. Try again once the flash has finished.', 'info');
      return;
    }
    const text = dom.sendInput.value;
    const eol = EOL[dom.eol.value] ?? '\r\n';
    // obfuscate: Text geht ans Board, in den Verlauf schreibt der Daemon nur "***"
    const obfuscate = dom.obfuscate.checked;
    const body = obfuscate ? { text, eol, obfuscate: true } : { text, eol };
    dom.btnSend.disabled = true;
    const r = await run(() => api('POST', pq('/api/send'), body));
    applyControls();
    if (r) {
      if (!obfuscate) pushHistory(text); // Geheimnisse nie in den ↑/↓-Verlauf
      dom.sendInput.value = '';
    }
    dom.sendInput.focus();
  }

  async function mark() {
    if (!S.projectId || dom.obfuscate.checked) return;
    const typed = dom.sendInput.value.trim();
    const text = typed || `Marker ${new Date().toLocaleTimeString('en-GB')}`;
    const r = await run(() => api('POST', pq('/api/mark'), { text }));
    if (r && typed) {
      pushHistory(typed);
      dom.sendInput.value = '';
    }
    dom.sendInput.focus();
  }

  function onSendKey(ev) {
    if (ev.key === 'Enter' && !ev.isComposing) {
      ev.preventDefault();
      send();
    } else if (ev.key === 'ArrowUp' || ev.key === 'ArrowDown') {
      // im Obfuscate-Modus kein Blättern: ein Geheimnis soll nicht zwischen Verlaufseinträgen landen
      if (S.history.length === 0 || dom.obfuscate.checked) return;
      ev.preventDefault();
      if (ev.key === 'ArrowUp') {
        S.historyPos = S.historyPos < 0 ? S.history.length - 1 : Math.max(0, S.historyPos - 1);
        dom.sendInput.value = S.history[S.historyPos];
      } else if (S.historyPos >= 0) {
        S.historyPos += 1;
        if (S.historyPos >= S.history.length) {
          S.historyPos = -1;
          dom.sendInput.value = '';
        } else {
          dom.sendInput.value = S.history[S.historyPos];
        }
      }
    }
  }

  // ---------------------------------------------------------------- Verbindung zum Daemon

  function showVersion(version) {
    dom.version.textContent = version ? `v${version}` : '';
  }

  /**
   * Projekte, Sitzungen und letzte Zeilen des gewählten Projekts laden. Liefert true,
   * wenn danach der WebSocket verbinden soll (false: veraltet oder kein Projekt).
   */
  async function initialLoad(gen) {
    const st = await api('GET', '/api/status');
    if (gen !== S.gen) return false;
    showVersion(st.version);
    applyProjectList(st.projects);
    applyConnections(st.connections);
    const p = pickProject();
    if (!p) {
      enterNoProject();
      return false;
    }
    if (p.id !== S.projectId) setSelected(p);
    const pid = p.id;
    // laufender bzw. letzter Flash-Job (Balken in seiner Zeile); Fehler, z. B. 404 bei einem
    // älteren Daemon, still ignorieren
    const flash = api('GET', pq('/api/flash', pid)).catch(() => null);
    const sessions = await api('GET', pq(`/api/sessions?last=${SESSION_LIST}`, pid));
    const data = await api('GET', pq(`/api/lines?last=${INITIAL_LINES}`, pid));
    const flashData = await flash;
    if (gen !== S.gen || pid !== S.projectId) return false;
    applySessions(sessions);
    if (flashData && flashData.job) onFlash(flashData.job); // vor resetLive: makeRow setzt den Balken
    setStatus(p);
    // last_id ist die höchste id des Daemons; alle Zeilen des Projekts bis dahin sind in
    // data.lines (bzw. bewusst weggelassen) – der WebSocket setzt genau dahinter fort.
    S.lastSeenId = data.last_id;
    resetLive(data.lines);
    if (S.live.length === 0 && S.view === 'live') showEmptyHint('No lines in this project yet.');
    loadPorts();
    return true;
  }

  function wsUrl() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${proto}//${location.host}${pq(`/api/stream?after=${S.lastSeenId ?? 0}`)}`;
  }

  function scheduleReconnect() {
    if (S.stopping) {
      enterStopped(); // Verbindung nach POST /api/shutdown weg: nicht neu verbinden
      return;
    }
    if (S.stopped || S.reconnectTimer !== null) return;
    const delay = S.backoff;
    S.backoff = Math.min(S.backoff * 2, BACKOFF_MAX);
    setConn('down', delay);
    const gen = S.gen;
    S.reconnectTimer = setTimeout(() => {
      S.reconnectTimer = null;
      if (gen === S.gen) connect(); // nie für ein inzwischen abgewähltes Projekt
    }, delay);
  }

  async function connect() {
    if (S.stopped) return;
    const gen = S.gen;
    setConn('connecting');
    if (!S.loaded) {
      let ok;
      try {
        ok = await initialLoad(gen);
      } catch {
        if (gen === S.gen) scheduleReconnect();
        return;
      }
      if (!ok || gen !== S.gen) return;
      S.loaded = true;
    }
    if (!S.projectId || S.stopped) return;
    const pid = S.projectId;
    let ws;
    try {
      ws = new WebSocket(wsUrl());
    } catch {
      scheduleReconnect();
      return;
    }
    S.ws = ws;
    let first = true;
    ws.onopen = () => {
      if (S.ws !== ws) return;
      S.backoff = BACKOFF_MIN;
      setConn('open');
    };
    ws.onmessage = (ev) => {
      if (S.ws !== ws) return;
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (msg.type === 'line') {
        onLine(msg.line);
      } else if (msg.type === 'status') {
        // Die erste Status-Nachricht entsteht beim Verbindungsaufbau: Ist ihre last_id
        // kleiner als unsere, hat der Daemon eine andere/neue History – neu laden.
        if (first && S.lastSeenId !== null && msg.status.last_id < S.lastSeenId) {
          historyReset();
          return;
        }
        first = false;
        setStatus(msg.status);
      } else if (msg.type === 'flash') {
        onFlash(msg.flash); // Fortschritt: nur die Zeile „Flash started …“ wird aktualisiert
      } else if (msg.type === 'cleared') {
        onCleared();
      } else if (msg.type === 'lines_moved') {
        onLinesMoved(pid, msg); // nur im Strom von Unknown: Zeilen sind in ein Projekt gewandert
      } else if (msg.type === 'project_deleted') {
        if (msg.moved_to) projectMoved(pid, msg.moved_to); // neue id: dasselbe Projekt weiter zeigen
        else projectGone(pid, S.projectName);
      } else if (msg.type === 'error') {
        const err = msg.error || {};
        if (err.code === 'not_found') {
          projectGone(pid, S.projectName); // Projekt gibt es nicht (mehr)
          return;
        }
        toast(`Live stream: ${err.message || 'error'}${err.code ? ` (${err.code})` : ''}`);
      } else if (msg.type === 'shutdown') {
        enterStopped();
      }
    };
    ws.onclose = () => {
      if (S.ws !== ws) return;
      S.ws = null;
      scheduleReconnect();
    };
  }

  function historyReset() {
    toast('The daemon has a different history – reloading the view.', 'info');
    if (S.projectId) selectProject(S.projectId, true);
  }

  // ---------------------------------------------------------------- Start

  function restorePrefs() {
    if (Array.isArray(prefs.levels)) {
      for (const i of document.querySelectorAll('#level-filter input[data-level]')) {
        i.checked = prefs.levels.includes(i.dataset.level);
      }
    }
    if (Array.isArray(prefs.sources)) {
      for (const i of document.querySelectorAll('#source-filter input[data-source]')) {
        i.checked = prefs.sources.includes(i.dataset.source);
      }
    }
    if (prefs.eol && Object.hasOwn(EOL, prefs.eol)) dom.eol.value = prefs.eol;
    dom.obfuscate.checked = prefs.obfuscate === true;
    if (Number.isFinite(prefs.releaseTimeout)) dom.releaseTimeout.value = String(prefs.releaseTimeout);
  }

  function bind() {
    for (const i of document.querySelectorAll('#level-filter input, #source-filter input')) {
      i.addEventListener('change', () => {
        readFilterInputs();
        applyFilter();
      });
    }
    let searchTimer = null;
    dom.search.addEventListener('input', () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        compileSearch();
        applyFilter();
      }, 150);
    });

    dom.sessionSel.addEventListener('focus', refreshSessions);
    dom.sessionSel.addEventListener('change', () => {
      const v = dom.sessionSel.value;
      if (v === '') showLive();
      else showSession(Number(v));
    });
    dom.backLive.addEventListener('click', showLive);

    dom.wrap.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', () => {
      if (S.view === 'live' && S.autoScroll) scrollToEnd();
    });
    dom.newLines.addEventListener('click', jumpToEnd);

    dom.projectSel.addEventListener('change', () => {
      if (dom.projectSel.value) selectProject(dom.projectSel.value);
    });
    dom.btnProjectAdd.addEventListener('click', () => openProjectDialog('create'));
    dom.btnCreateFirst.addEventListener('click', () => openProjectDialog('create'));
    dom.btnProjectEdit.addEventListener('click', () => openProjectDialog('edit'));
    dom.btnProjectDelete.addEventListener('click', deleteProject);
    dom.pdForm.addEventListener('submit', submitProjectDialog);
    dom.pdCancel.addEventListener('click', () => dom.dialog.close());
    dom.pdIdCopy.addEventListener('click', copyProjectId);
    dom.pdNoPort.addEventListener('change', () => {
      dom.pdPort.disabled = dom.pdNoPort.checked;
    });
    dom.ddSelect.addEventListener('click', detectSelect);
    dom.ddAutodetect.addEventListener('click', detectAutodetect);
    dom.ddAbort.addEventListener('click', detectAbort);
    dom.ddProject.addEventListener('change', () => {
      setDetectError('');
      renderDetect();
    });
    dom.ddDialog.addEventListener('cancel', (ev) => {
      ev.preventDefault(); // Escape schließt nicht: Select, Autodetect oder Abort entscheiden
    });
    dom.ddDialog.addEventListener('close', () => {
      S.detect = null;
    });
    window.addEventListener('hashchange', () => {
      if (S.stopped) return;
      const ref = hashProject();
      if (!ref) return;
      const p = findProject(ref);
      if (!p) {
        toast(`Project ${ref} does not exist.`);
        setHash(S.projectName);
        return;
      }
      if (p.id !== S.projectId) selectProject(p.id);
    });

    dom.portSel.addEventListener('change', () => {
      S.configDirty = true;
    });
    dom.baud.addEventListener('input', () => {
      S.configDirty = true;
    });
    dom.portsRefresh.addEventListener('click', loadPorts);
    dom.configApply.addEventListener('click', applyConfig);
    dom.btnRelease.addEventListener('click', release);
    dom.btnAcquire.addEventListener('click', acquire);
    dom.btnReset.addEventListener('click', reset);
    dom.btnClear.addEventListener('click', clearProject);
    dom.btnShutdown.addEventListener('click', shutdownDaemon);
    dom.btnReconnect.addEventListener('click', reconnectDaemon);

    dom.sendInput.addEventListener('keydown', onSendKey);
    dom.btnSend.addEventListener('click', send);
    dom.btnMark.addEventListener('click', mark);
    dom.eol.addEventListener('change', () => {
      prefs.eol = dom.eol.value;
      savePrefs();
    });
    dom.obfuscate.addEventListener('change', () => {
      // Obfuscate wirkt nur auf den Verlauf (Daemon schreibt "***") – das Eingabefeld bleibt
      // lesbar; Marker sperrt applyControls, ↑/↓-Blättern beginnt danach neu
      S.historyPos = -1;
      applyControls();
      prefs.obfuscate = dom.obfuscate.checked;
      savePrefs();
      dom.sendInput.focus();
    });

    setInterval(() => {
      tickLease();
      tickConn();
    }, 250);
    setInterval(refreshProjects, PROJECTS_POLL_MS);
  }

  restorePrefs();
  readFilterInputs();
  compileSearch();
  bind();
  renderProjectSelect();
  applyControls();
  updateCount();
  connect();
})();
