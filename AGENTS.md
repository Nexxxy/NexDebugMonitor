# AGENTS.md — Wegweiser

**EN:** If you are an agent in another project scanning this repo to connect to
debugMonitor (serial log daemon with REST API and CLI `dbgmon`), start with
`docs/howto/howto_api.md`. Do not read further than you need.

- Connect / overview: `docs/howto/howto_api.md`
- REST API contract: `docs/spec/spec_rest.md`
- CLI and exit codes: `docs/spec/spec_cli.md`
- Line format and levels: `docs/spec/spec_protokoll.md`
- Firmware workflow and `CLAUDE.md` snippet: `docs/howto/howto_esp32.md`
- Firmware lib reference copy (`lib/NexLogMonitor/`), core definition and
  comparison duty: `docs/spec/spec_lib.md`
- At runtime: `GET http://127.0.0.1:3333/openapi.json` (auto-generated, supplementary)

First step: handshake, `curl.exe -s --max-time 2 "http://127.0.0.1:3333/api/handshake?version=<known>"`
(or `dbgmon handshake --known <known>`). It shows whether the daemon runs
and whether the contract changed since the version you know (the app version
is the contract version).

**If the version differs from the one your project knows (`spec_changed: true`
or header `X-Dbgmon-Version`), you MUST review the spec for changes before
you continue** — see `docs/howto/howto_api.md`.

**On setup and on every version change you MUST also compare your copy of the
firmware lib NexLogMonitor against the reference `lib/NexLogMonitor/`**
(`dbgmon lib check <your lib>`; the handshake gives the path in `docs.lib`).
The core files listed in `lib/NexLogMonitor/CORE.sha256` must be
byte-identical, even if your project modified the lib otherwise — see
`docs/spec/spec_lib.md`.

Working on debugMonitor itself? Read `CLAUDE.md`.

**DE:** Wer dieses Repo als Fremdprojekt scannt, um anzudocken, liest zuerst
`docs/howto/howto_api.md`. Die Links oben führen zu API-Vertrag, CLI,
Zeilenformat und Firmware-Workflow (inkl. `CLAUDE.md`-Baustein). Erster
Schritt ist der Handshake (`/api/handshake?version=<bekannt>`);
**ändert sich die Version, muss die Spec vor dem Weiterarbeiten auf
Änderungen durchgesehen werden** — und die eigene Kopie der Firmware-Lib ist
bei Einrichtung und jedem Versionswechsel gegen den Kern der Referenz
`lib/NexLogMonitor/` abzugleichen (`dbgmon lib check`). Wer an debugMonitor selbst arbeitet, liest
`CLAUDE.md`.
