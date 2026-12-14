"""Repo-Regel dbgmon_project: Projekt-id aus .dbgmon.json als Define fuer NexLogMonitor.

Vorlage aus der Referenz-Lib von debugMonitor (lib/NexLogMonitor, Nicht-Kern). Der Kern
der Lib haengt an den Boot-Marker " project=<NEXLOG_PROJECT_ID>" an, wenn das Makro
NEXLOG_PROJECT_ID (String-Literal) beim Bauen gesetzt ist. Diese Regel liefert es aus der
Projekt-Datei .dbgmon.json des Firmware-Repos, damit die id nur dort steht.

Ablauf (bei jedem Fetch, also beim ersten Build und nach jeder Aenderung an der
Projekt-Datei; Bazel beobachtet sie):

1. Die Projekt-Datei lesen (Attribut project_file, Standard //:.dbgmon.json im
   Hauptrepo) und als JSON auswerten.
2. "id" pruefen: UUID in kanonischer Form 8-4-4-4-12 Hex-Ziffern, Gross-/Klein egal,
   wird kleingeschrieben. Fehlt die Datei oder ist die id ungueltig: fail.
3. Repo erzeugen mit defs.bzl:
       PROJECT_ID      die id als Text
       NEXLOG_DEFINES  Liste fuer defines/local_defines von cc_library; der Wert ist
                       NEXLOG_PROJECT_ID=\\"<id>\\" mit maskierten Anfuehrungszeichen,
                       weil cc_library ihn wie eine Bourne-Shell zerlegt. Beim Compiler
                       kommt -DNEXLOG_PROJECT_ID="<id>" an. Regeln ohne diese Zerlegung
                       bauen den Wert selbst aus PROJECT_ID.

local = True: Die Regel liest nur eine Datei des Hauptrepos; das Repo wird nie
vendort (bazel vendor ueberspringt lokale Repo-Regeln) und so immer aus der aktuellen
Projekt-Datei erzeugt.

Einbinden (Pfade fuer eine Lib-Kopie unter libs/NexLogMonitor):

    MODULE.bazel:
        dbgmon_project = use_repo_rule("//libs/NexLogMonitor:dbgmon_project.bzl", "dbgmon_project")
        dbgmon_project(name = "dbgmon_project")

    libs/NexLogMonitor/BUILD.bazel:
        load("@dbgmon_project//:defs.bzl", "NEXLOG_DEFINES")
        cc_library(
            name = "NexLogMonitor",
            ...
            local_defines = ["__LOG_LEVEL_DEBUG"] + NEXLOG_DEFINES,
        )

    Das Wurzelpaket braucht eine BUILD.bazel (darf leer sein), damit //:.dbgmon.json
    ein gueltiges Label ist. Mit --lockfile_mode=error muss MODULE.bazel.lock nach der
    Aenderung an MODULE.bazel einmal aktualisiert werden (--lockfile_mode=update).

local_defines (nicht defines) wirkt nur beim Bauen der Lib selbst: Eine andere id baut
nur die Lib neu, nicht alles, was von ihr abhaengt.
"""

_HEX = "0123456789abcdef"

def _canonical_uuid(value):
    """UUID in kanonischer Form (Gross-/Klein egal) -> kleingeschrieben, sonst None."""
    if type(value) != "string" or len(value) != 36:
        return None
    text = value.lower()
    for i in range(36):
        c = text[i]
        if i in (8, 13, 18, 23):
            if c != "-":
                return None
        elif c not in _HEX:
            return None
    return text

def _fail(msg):
    fail("\n[dbgmon_project] FEHLER: " + msg + "\n")

def _dbgmon_project_impl(rctx):
    path = rctx.path(rctx.attr.project_file)
    if not path.exists:
        _fail("Projekt-Datei %s fehlt (anlegen mit: dbgmon init)" % path)
    text = rctx.read(path)
    data = json.decode(text, default = None)
    if type(data) != "dict":
        _fail("Projekt-Datei %s ist kein JSON-Objekt" % path)
    project_id = _canonical_uuid(data.get("id"))
    if project_id == None:
        _fail("Projekt-Datei %s: \"id\" ist keine UUID (8-4-4-4-12 Hex-Ziffern): %r" % (path, data.get("id")))

    # cc_library zerlegt (local_)defines wie eine Bourne-Shell: Die Anfuehrungszeichen
    # des String-Literals muessen maskiert sein, sonst kommt -DNEXLOG_PROJECT_ID=<id>
    # ohne Anfuehrungszeichen beim Compiler an.
    define = "NEXLOG_PROJECT_ID=\\\"%s\\\"" % project_id
    rctx.file("defs.bzl", "\n".join([
        "# Erzeugt von dbgmon_project.bzl aus %s - nicht von Hand aendern." % rctx.attr.project_file,
        "PROJECT_ID = %s" % repr(project_id),
        "NEXLOG_DEFINES = [%s]" % repr(define),
        "",
    ]))
    rctx.file("BUILD.bazel", "exports_files([\"defs.bzl\"])\n")

dbgmon_project = repository_rule(
    implementation = _dbgmon_project_impl,
    attrs = {
        "project_file": attr.label(
            default = Label("//:.dbgmon.json"),
            allow_single_file = True,
            doc = "Projekt-Datei mit der Projekt-id (Feld \"id\").",
        ),
    },
    local = True,
    doc = "Repo mit der Projekt-id aus .dbgmon.json (defs.bzl: PROJECT_ID, NEXLOG_DEFINES).",
)
