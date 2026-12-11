/* debugMonitor Web-UI – statisch, ohne Build-Schritt, ohne externe Ressourcen.
 *
 * Projekte: Der Daemon verwaltet mehrere Projekte (je eine serielle Verbindung, eigene
 * Zeilen und Sitzungen). Die UI zeigt immer genau ein gewähltes Projekt; alle
 * projektbezogenen Aufrufe tragen ?project=<id>. Die Auswahl liegt im URL-Hash
 * (#project=<name>, hat Vorrang) und in localStorage; fehlt sie oder ist sie unbekannt,
 * gilt das erste Projekt. Ein Wechsel baut Ansicht, Sitzungsauswahl, Cursor und
 * WebSocket komplett neu auf (S.gen verwirft Antworten, die noch zum alten Projekt
 * gehören). Die Projektliste (Zustandspunkte) wird alle 3 s über /api/projects
 * aktualisiert. Gibt es kein Projekt, zeigt die UI einen Leerzustand.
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
 * Port-Übernahme von außen: {"type":"port_taken","port":…,"by":{id,name}} (ein anderes
 * Projekt hat dem gezeigten den Port per take_over weggenommen) öffnet einen Dialog
 * „Switch to <by>?“ mit Yes / No / No for this session. „No for this session“ setzt
 * PORT_TAKEN_QUIET_KEY in sessionStorage (gilt für diesen Tab); danach nur noch ein
 * Toast. Übernahmen, die dieser Tab selbst angestoßen hat (S.ownTakeOvers, wenige
 * Sekunden), lösen keinen Dialog aus.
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
  const OWN_TAKE_OVER_MS = 5000; // so lange gilt ein port_taken als Folge einer eigenen take_over-Anfrage
  const DEFAULT_BAUD = 115200;

  const LEVELS = ['debug', 'info', 'warn', 'error', 'raw'];
  const SOURCES = ['device', 'host', 'system'];
  const STATE_LABEL = { connected: 'connected', connecting: 'connecting …', released: 'released', no_port: 'no port' };
  // Zustand auch ohne Farbe lesbar
  const STATE_SYMBOL = { connected: '●', connecting: '◐', released: '○', no_port: '–' };
  const REASON_LABEL = {
    connect: 'port opened',
    rom_reset: 'ROM reset',
    millis_jump: 'board time jumped back',
    boot_marker: 'boot marker',
    clear: 'history cleared',
  };
  const EOL = { crlf: '\r\n', lf: '\n', none: '' };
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

  // „No for this session“ beim Dialog „Port taken over“: gilt nur für diesen Browser-Tab
  const PORT_TAKEN_QUIET_KEY = 'dbgmon.ui.portTakenQuiet';

  function portTakenQuiet() {
    try {
      return sessionStorage.getItem(PORT_TAKEN_QUIET_KEY) === '1';
    } catch {
      return false;
    }
  }

  function setPortTakenQuiet() {
    try {
      sessionStorage.setItem(PORT_TAKEN_QUIET_KEY, '1');
    } catch {
      /* ohne Speicher fragt der Dialog eben wieder */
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
    ownTakeOvers: [], // eigene take_over-Anfragen: { port, id, name, until } (kleingeschrieben)
    portTaken: null, // offener Dialog „Port taken over“: { pid, port, by: { id, name } }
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
    ptDialog: $('port-taken-dialog'),
    ptText: $('pt-text'),
    ptYes: $('pt-yes'),
    ptNo: $('pt-no'),
    ptNoSession: $('pt-no-session'),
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
    /** ``details``: übrige Felder des Fehlerobjekts, z. B. ``held_by`` bei port_in_use/port_released. */
    constructor(message, code, details = {}) {
      super(message);
      this.code = code;
      this.details = details;
    }
  }

  /** REST-Aufruf; liefert den Body. ``meta`` (optional) bekommt ``status`` (z. B. 200 vs. 201). */
  async function api(method, path, body, meta) {
    const opts = { method, headers: { Accept: 'application/json' } };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    let resp;
    try {
      resp = await fetch(path, opts);
    } catch {
      throw new ApiFailure('Daemon unreachable', 'network');
    }
    let data = null;
    try {
      data = await resp.json();
    } catch {
      data = null;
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

  function failureText(e) {
    if (e && e.code === 'port_released') {
      const held = (e.details && e.details.held_by) || {};
      return `The port is currently released by project ${held.name || '?'} (e.g. flashing) – try again once it is acquired again.`;
    }
    const code = e && e.code && e.code !== 'network' && e.code !== 'http' ? ` (${e.code})` : '';
    return `${e && e.message ? e.message : String(e)}${code}`;
  }

  /**
   * Anfrage mit Port-Übernahme nach Rückfrage: ``send(takeOver)`` schickt POST/PATCH; bei
   * 409 port_in_use fragt die UI „COM3 belongs to X. Take over?“ und schickt bei Ja erneut mit
   * take_over: true. ``target`` ({ id, name }) ist das übernehmende Projekt: Die Anfrage wird
   * vorher gemerkt, damit ihr port_taken hier keinen Dialog öffnet (das Ereignis kann vor der
   * Antwort eintreffen). Liefert die Antwort oder null (Rückfrage verneint).
   */
  async function withTakeOver(port, send, target) {
    try {
      return await send(false);
    } catch (e) {
      if (!e || e.code !== 'port_in_use') throw e;
      const held = (e.details && e.details.held_by) || {};
      if (!window.confirm(`${port} belongs to ${held.name || 'another project'}. Take over?`)) return null;
      rememberOwnTakeOver(port, target);
      return await send(true);
    }
  }

  function lower(value) {
    return String(value ?? '').toLowerCase();
  }

  /** Abgelaufene Einträge der eigenen take_over-Anfragen verwerfen. */
  function pruneOwnTakeOvers() {
    const now = Date.now();
    S.ownTakeOvers = S.ownTakeOvers.filter((t) => t.until > now);
  }

  function rememberOwnTakeOver(port, target) {
    pruneOwnTakeOvers();
    S.ownTakeOvers.push({
      port: lower(port),
      id: target && target.id ? lower(target.id) : null,
      name: target && target.name ? lower(target.name) : null,
      until: Date.now() + OWN_TAKE_OVER_MS,
    });
  }

  /** Stammt dieses port_taken von einer take_over-Anfrage dieses Tabs (Port + Zielprojekt)? */
  function isOwnTakeOver(port, by) {
    pruneOwnTakeOvers();
    const id = lower(by.id);
    const name = lower(by.name);
    return S.ownTakeOvers.some(
      (t) => t.port === lower(port) && ((t.id !== null && t.id === id) || (t.name !== null && t.name === name)),
    );
  }

  /** Antwort von POST/PATCH: ``taken_from`` melden und für die Projektliste entfernen. */
  function takeTakenFrom(p) {
    const { taken_from: takenFrom, ...project } = p;
    if (takenFrom) toast(`Port ${project.port} taken over from project ${takenFrom.name}`, 'info');
    return project;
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
    return row;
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

  /** Welches Projekt zeigen? Gewähltes, sonst Hash, sonst localStorage, sonst das erste. */
  function pickProject() {
    return (
      S.projects.find((p) => p.id === S.projectId) ||
      findProject(hashProject()) ||
      findProject(prefs.project) ||
      findProject(prefs.projectName) ||
      S.projects[0] ||
      null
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
    const sig = JSON.stringify([S.projectId, S.projects.map((p) => [p.id, p.name, p.state, p.port])]);
    if (sig !== S.projectSig) {
      // nur bei Änderungen neu aufbauen – sonst schließt sich eine offene Auswahl
      S.projectSig = sig;
      const opts = [];
      if (S.projects.length === 0) opts.push(option('', '– no project –'));
      else if (!S.projectId) opts.push(option('', '– select project –'));
      for (const p of S.projects) {
        const o = option(p.id, `${STATE_SYMBOL[p.state] || '○'} ${p.name}`);
        o.className = `state-${p.state}`;
        o.title = `${STATE_LABEL[p.state] || p.state} · ${p.port ? `${p.port} @ ${p.baud} baud` : 'no port'}`;
        opts.push(o);
      }
      dom.projectSel.replaceChildren(...opts);
      dom.projectSel.value = S.projectId || '';
    }
    const cur = S.projects.find((p) => p.id === S.projectId);
    dom.projectDot.className = `dot state-${cur ? cur.state : 'unknown'}`;
    dom.projectDot.title = cur ? `${cur.name}: ${STATE_LABEL[cur.state] || cur.state}` : 'no project selected';
    dom.projectSel.title = cur ? `${cur.name} · ${STATE_LABEL[cur.state] || cur.state}` : '';
  }

  /** Alles Projektbezogene verwerfen: Socket, Cursor, Zeilen, Sitzungen, Ansicht. */
  function resetProjectView() {
    S.gen += 1;
    if (S.reconnectTimer !== null) {
      clearTimeout(S.reconnectTimer);
      S.reconnectTimer = null;
    }
    const ws = S.ws;
    S.ws = null; // onclose/onmessage dieses Sockets werden ignoriert, kein Neuverbinden
    if (ws) ws.close();
    S.backoff = BACKOFF_MIN;
    dropPending();
    S.loaded = false;
    S.lastSeenId = null;
    S.status = null;
    S.leaseDeadline = null;
    tickLease();
    S.configDirty = false;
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
    if (S.portTaken && S.portTaken.pid !== p.id) closePortTaken(); // Nutzer hat selbst gewechselt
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
    closePortTaken();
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
    const next = S.projects[0];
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

  // ---------------------------------------------------------------- Port von außen übernommen (WS port_taken)

  /**
   * Ein anderes Projekt hat dem gezeigten den Port weggenommen: Dialog „Switch to <by>?“.
   * Eigene Übernahmen zeigen keinen Dialog; nach „No for this session“ nur einen Toast.
   * Ein weiteres port_taken bei offenem Dialog aktualisiert ihn (kein Stapeln).
   */
  function onPortTaken(pid, msg) {
    if (pid !== S.projectId || S.stopped) return;
    const by = msg.by || {};
    if (!by.id) return;
    const port = msg.port || '?';
    const name = by.name || by.id;
    if (isOwnTakeOver(port, by)) return; // die eigene Anfrage meldet sich selbst (taken_from)
    if (portTakenQuiet()) {
      toast(`Port ${port} was taken over by project ${name}`, 'info');
      return;
    }
    S.portTaken = { pid, port, by: { id: by.id, name } };
    dom.ptText.textContent = `Port ${port} was taken over by project ${name}. Switch to ${name}?`;
    if (!dom.ptDialog.open) dom.ptDialog.showModal();
    dom.ptYes.focus();
  }

  /** Dialog „Port taken over“ schließen (wie „No“). */
  function closePortTaken() {
    S.portTaken = null;
    if (dom.ptDialog.open) dom.ptDialog.close();
  }

  /** „Yes“: auf das übernehmende Projekt wechseln wie bei einer Auswahl im Dropdown. */
  async function portTakenYes() {
    const pt = S.portTaken;
    closePortTaken();
    if (!pt || S.stopped) return;
    if (!S.projects.some((p) => p.id === pt.by.id)) await refreshProjects(); // Liste kennt es noch nicht
    const p = S.projects.find((x) => x.id === pt.by.id);
    if (!p) {
      toast(`Project ${pt.by.name} does not exist (anymore).`);
      return;
    }
    selectProject(p.id);
  }

  function portTakenNoForSession() {
    setPortTakenQuiet();
    closePortTaken();
  }

  /** Projektliste neu laden (alle 3 s): Zustandspunkte, Umbenennen, Löschen, neue Projekte. */
  async function refreshProjects() {
    if (S.stopped || S.stopping) return;
    const epoch = S.listEpoch;
    let data;
    try {
      data = await api('GET', '/api/projects');
    } catch {
      // ohne Live-Strom (Leerzustand) zeigt nur diese Abfrage, ob der Daemon da ist
      if (S.noProject && !S.stopped) setConn('unreachable');
      return;
    }
    if (epoch !== S.listEpoch || S.stopped) return; // inzwischen selbst geändert
    applyProjectList(data.projects);
    if (S.noProject) {
      setConn('open');
      if (S.projects.length > 0) {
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
      if (p.used_by) label += `${label ? ' ' : ''}(open: ${p.used_by})`;
      opts.push(option(p.port, label || p.port));
    }
    dom.pdPortList.replaceChildren(...opts);
  }

  function openProjectDialog(mode) {
    if (S.stopped) return;
    const cur = mode === 'edit' ? currentProject() : null;
    if (mode === 'edit' && !cur) return;
    S.dialogMode = mode;
    dom.pdTitle.textContent = cur ? `Edit project ${cur.name}` : 'Create project';
    dom.pdSubmit.textContent = cur ? 'Save' : 'Create';
    dom.pdName.value = cur ? cur.name : '';
    dom.pdPort.value = cur && cur.port ? cur.port : '';
    dom.pdPort.placeholder = cur ? 'empty = unchanged' : 'e.g. COM3 – empty = set later';
    // „no port“ (Port entfernen) nur beim Ändern eines Projekts mit Port
    dom.pdNoPortRow.hidden = !(cur && cur.port);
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
    let target; // übernehmendes Projekt, falls es zur Port-Übernahme kommt
    const meta = {}; // HTTP-Status: POST mit id liefert 200, wenn es das Projekt schon gab
    // Felder werden nur geschickt, wenn sie sich ändern; "port": null nur bei „no port“
    if (create) {
      const body = { name };
      if (port) body.port = port;
      if (baud !== null) body.baud = baud;
      if (idText) body.id = idText.toLowerCase();
      target = { id: body.id || null, name };
      request = (takeOver) => {
        if (takeOver) body.take_over = true;
        return api('POST', '/api/projects', body, meta);
      };
    } else {
      const cur = currentProject();
      if (!cur) {
        dom.dialog.close();
        return;
      }
      const body = {};
      if (name !== cur.name) body.name = name;
      if (dom.pdNoPort.checked && cur.port) body.port = null; // Port entfernen
      else if (port && port !== cur.port) body.port = port;
      if (baud !== null && baud !== cur.baud) body.baud = baud;
      if (Object.keys(body).length === 0) {
        dom.dialog.close(); // nichts geändert
        return;
      }
      target = { id: cur.id, name };
      request = (takeOver) => {
        if (takeOver) body.take_over = true;
        return api('PATCH', projectPath(cur.id), body);
      };
    }
    dom.pdSubmit.disabled = true;
    let p;
    try {
      p = await withTakeOver(port, request, target);
    } catch (e) {
      const msg = failureText(e); // z. B. name_taken, port_released
      setDialogError(msg);
      toast(msg);
      dom.pdSubmit.disabled = false;
      return;
    }
    dom.pdSubmit.disabled = false;
    if (p === null) return; // Übernahme verneint: Dialog bleibt offen
    p = takeTakenFrom(p);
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
    if (!pid) return;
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

    dom.badge.className = `badge state-${st.state}`;
    dom.badge.textContent = STATE_LABEL[st.state] || st.state;
    dom.badge.title = `State since ${fmtDateTime(st.state_since)}`;
    dom.portInfo.textContent = st.port ? `${st.port} @ ${st.baud} baud` : 'no port configured';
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

    dom.btnReset.title = st.state === 'connected' ? 'Reset the board via RTS' : 'only with a connected port';
    applyControls();

    syncConfigInputs();
    if (prev && prev.session !== st.session) refreshSessions();
  }

  /** Knöpfe/Eingaben, die die API brauchen: gesperrt bei beendetem Daemon bzw. ohne Projekt. */
  function applyControls() {
    const st = S.status;
    const stopped = S.stopped;
    const off = stopped || !S.projectId;
    for (const c of [
      dom.portSel,
      dom.portsRefresh,
      dom.baud,
      dom.configApply,
      dom.releaseTimeout,
      dom.sessionSel,
      dom.sendInput,
      dom.btnSend,
      dom.btnMark,
      dom.btnClear,
      dom.btnProjectEdit,
      dom.btnProjectDelete,
    ]) {
      c.disabled = off;
    }
    dom.projectSel.disabled = stopped || S.projects.length === 0;
    dom.btnProjectAdd.disabled = stopped;
    dom.btnCreateFirst.disabled = stopped;
    dom.btnShutdown.disabled = stopped;
    dom.btnRelease.disabled = off || !(st && st.port);
    dom.btnAcquire.disabled = off || !st || st.state !== 'released';
    dom.btnReset.disabled = off || !st || st.state !== 'connected';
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

  function syncConfigInputs() {
    const st = S.status;
    if (!st || S.configDirty) return;
    ensurePortOption(st.port);
    dom.portSel.value = st.port || '';
    dom.baud.value = st.baud ?? '';
  }

  async function loadPorts() {
    const data = await run(() => api('GET', '/api/ports'));
    if (!data) return;
    const keep = S.configDirty ? dom.portSel.value : (S.status && S.status.port) || '';
    dom.portSel.replaceChildren(option('', '– select port –'));
    for (const p of data.ports) {
      let label = p.port;
      if (p.description && p.description !== 'n/a' && p.description !== p.port) label += ` – ${p.description}`;
      if (p.used_by) label += ` (open: ${p.used_by})`;
      else if (p.in_use) label += ' (open)';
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
    const resp = await run(() =>
      withTakeOver(
        body.port,
        (takeOver) => {
          if (takeOver) body.take_over = true;
          return api('PATCH', projectPath(pid), body);
        },
        { id: pid, name: S.projectName },
      ),
    );
    applyControls();
    const st = resp ? takeTakenFrom(resp) : null;
    if (st && st.id === S.projectId) {
      S.configDirty = false;
      setStatus(st);
      toast(`Configuration set: ${st.port} @ ${st.baud} baud`, 'ok');
      loadPorts();
    }
  }

  // ---------------------------------------------------------------- Port-Aktionen

  async function release() {
    if (!S.projectId) return;
    const timeout = Number(dom.releaseTimeout.value);
    if (!Number.isFinite(timeout) || timeout < 1 || timeout > 3600) {
      toast('The timeout must be between 1 and 3600 seconds.');
      return;
    }
    prefs.releaseTimeout = timeout;
    savePrefs();
    const r = await run(() => api('POST', pq('/api/port/release'), { timeout_s: timeout }));
    if (!r) return;
    setStatus(r.status);
    if (r.released) toast(`Port released for ${timeout} s`, 'ok');
    else toast('Port was not released.', 'info');
  }

  async function acquire() {
    if (!S.projectId) return;
    const st = await run(() => api('POST', pq('/api/port/acquire')));
    if (st) setStatus(st);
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
    closePortTaken();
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
    const text = dom.sendInput.value;
    const eol = EOL[dom.eol.value] ?? '\r\n';
    dom.btnSend.disabled = true;
    const r = await run(() => api('POST', pq('/api/send'), { text, eol }));
    applyControls();
    if (r) {
      pushHistory(text);
      dom.sendInput.value = '';
    }
    dom.sendInput.focus();
  }

  async function mark() {
    if (!S.projectId) return;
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
      if (S.history.length === 0) return;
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
    const p = pickProject();
    if (!p) {
      enterNoProject();
      return false;
    }
    if (p.id !== S.projectId) setSelected(p);
    const pid = p.id;
    const sessions = await api('GET', pq(`/api/sessions?last=${SESSION_LIST}`, pid));
    const data = await api('GET', pq(`/api/lines?last=${INITIAL_LINES}`, pid));
    if (gen !== S.gen || pid !== S.projectId) return false;
    applySessions(sessions);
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
      } else if (msg.type === 'cleared') {
        onCleared();
      } else if (msg.type === 'port_taken') {
        onPortTaken(pid, msg); // Port an ein anderes Projekt abgegeben: wechseln?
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
    dom.ptYes.addEventListener('click', portTakenYes);
    dom.ptNo.addEventListener('click', closePortTaken);
    dom.ptNoSession.addEventListener('click', portTakenNoForSession);
    dom.ptDialog.addEventListener('close', () => {
      S.portTaken = null; // auch Escape: wie „No“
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
