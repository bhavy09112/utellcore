# SiteProof Field PWA

A phone-first web app for the people on the gate and on the floor: two photo checks and a voice note, with a traffic-light
answer. It is a thin client. It decides nothing about compliance: every verdict, reason, citation, retake instruction and
action on screen is copied from the tool result JSON. A missing or unrecognised verdict is shown as grey "No decision, ask
a human", never green. Everything is synthetic (device IDs `DEV-SYN-xxxx`, driver IDs `DRV-SYN-xx`); no person is recorded.

## Run it

```
uv run python -m siteproof.webapp                      # http://127.0.0.1:8080  (this computer only)
uv run python -m siteproof.webapp --host 0.0.0.0       # reachable from a phone on the same Wi-Fi
```

Options: `--host`, `--port` (or env `PORT`), `--ssl-certfile`, `--ssl-keyfile`. Set `SITEPROOF_DB=some.db` to keep the demo
ledger away from `state/siteproof.db`.

### Getting the camera and microphone on a phone

Browsers only allow `getUserMedia` (camera) and the microphone in a secure context: `https://` or `localhost`. A plain
`http://192.168.x.x:8080` page loads, but the live camera and push-to-talk are blocked. The page then says so and offers the
file-input fallback (Take photo / Upload) and a typed note, which work everywhere. Ways to get a secure context, no new
dependencies:

1. **USB port forward (simplest, Android + Chrome).** Plug the phone in with USB debugging on, run `adb reverse tcp:8080 tcp:8080`
   (or Chrome `chrome://inspect` > Port forwarding 8080 -> localhost:8080), then open `http://localhost:8080` on the phone.
   `localhost` is a secure context, so the camera, the service worker and "Add to Home screen" all work. Keep the server on
   `127.0.0.1`.
2. **Self-signed certificate over Wi-Fi.** Replace `192.168.1.50` with this computer's LAN address:
   ```
   openssl req -x509 -newkey rsa:2048 -nodes -keyout key.pem -out cert.pem -days 30 -subj "/CN=siteproof" -addext "subjectAltName=IP:192.168.1.50"
   uv run python -m siteproof.webapp --host 0.0.0.0 --ssl-certfile cert.pem --ssl-keyfile key.pem
   ```
   Open `https://192.168.1.50:8080` on the phone and accept the certificate warning once. The service worker needs a
   certificate the browser trusts, so with a self-signed cert on some phones the camera works but "install" and offline load may not.
   Do not commit `key.pem` or `cert.pem`.
3. **Chrome flag** (Android, testing only): `chrome://flags/#unsafely-treat-insecure-origin-as-secure`, add
   `http://192.168.1.50:8080`, relaunch.

`--host 0.0.0.0` has no authentication: anyone on that network can call the tools. It is a synthetic-data demo server.

## Screens

* **Home**: three 104 px buttons (Gate Check, Install Check, Voice Note), look-up / inbox / sync buttons, and a status strip
  (online or offline, number of queued items, project name; the project id is also refreshed from `telemetry.active_project`
  of each result).
* **Capture** (Gate Check: delivery note + optional crate labels; Install Check: nameplate close-up + optional zone placard
  and crate/tag). Live environment camera with a framing rectangle (plate or slip shaped), a live QR badge, and a 3-frame burst
  (frames about 250 ms apart, sent as ONE `evidence` item, so the server picks the sharpest and reports the choice in
  `evidence_summary`). Fallbacks: `Take photo` (`<input type=file capture=environment>`), `Upload` (several files for one step =
  one burst), and Options > "use a bundled sample" for desktop testing. Frames are downscaled to at most 2000 px and re-encoded
  as JPEG in the browser (this also drops EXIF); the server's privacy guard still runs first on every frame.
  The request is the typed bundle `evidence: [{type, images:[...]}]` for `check_delivery` / `check_install`.
* **Verdict** (full screen): GREEN for `PROCEED` / `PROCEED_WITH_NOTES`; AMBER for `NEEDS_HUMAN_REVIEW`, showing
  `guided_retake.worker_instruction` verbatim and a one-tap Retake button that jumps to the capture step named by
  `needed_shot` (other shots of the session are kept); RED for `HOLD`, showing the first action's `instruction` (or the first
  sentence of `summary`); GREY for an error or an unknown/missing verdict. Below: `human_checklist` as tick boxes (when the result
  has one), confidence and handoff reason, delivery lines / events heard / checks, and the inspector. The mapping is the
  constant `VERDICT_LIGHT` in `app.js`, mirrored by `siteproof.webapp.VERDICT_LIGHT` (a test asserts they are equal).
* **Voice Note**: hold the big button, speak, release. `MediaRecorder` audio is decoded and converted in the browser to
  16 kHz mono PCM WAV (the note tool takes WAV), sent as `log_site_note(audio=...)`. A typed-note box covers no-microphone cases.
* **Asset lookup**: tag or serial -> custody timeline (`GET /api/asset/{tag}/timeline`, from `query_asset`), unknowns, and
  download buttons for the evidence pack (Markdown and JSON).
* **Inbox**: queued items and the results of everything that has been sent; tap Open to re-show a verdict screen.

## Amber MCP Inspector

A collapsible drawer on every verdict screen: the exact request (`tools/call`, images replaced by `<base64 N bytes>`), the
exact structured response, the verified citations as rows (`source_type`, `id`, `ref`, verified), the `privacy_guard` audit block, and
telemetry (models used, per-stage latency, estimated cost, active project).

**Honest transport note.** The browser talks HTTP to this FastAPI app, which then calls the REAL MCP server object
(`siteproof.server.build(engine)`, the same tool functions Amber discovers) through the MCP Python SDK's in-memory client
transport. So JSON-RPC `tools/call` framing, argument validation and `structuredContent` are exactly what an MCP client
receives, but the hop is in-process, not a network MCP connection (stdio or streamable HTTP). If the installed SDK has no
in-memory client the app falls back to calling the Engine methods directly and the drawer says so (`transport:
engine-direct`). Audio goes through a temporary WAV file (deleted right after the call) because `log_site_note` takes a path.

## Offline behaviour

* A service worker (`/sw.js`) caches the app shell (`/`, `app.js`, `styles.css`, manifest, icons), network first, so the app
  opens with no connection. It never caches `/api/*`.
* If the device is offline, the server cannot be reached, or it answers 5xx, the capture is stored in IndexedDB
  (localStorage fallback) with its typed evidence, timestamp, synthetic device ID and an idempotency key, and the screen shows
  neutral slate-blue "QUEUED, WILL SYNC" ("No decision yet"). It is never green.
* On the browser `online` event, on app start, on becoming visible, or with Sync now, the queue is sent in order to
  `POST /api/field/sync` (two items per request). Each item carries its idempotency key; the server stores the response
  under that key (SQLite file next to the ledger, `*_field_idem.db`), so a lost response or double tap re-sends harmlessly and runs nothing
  twice. Results land in the Inbox. A permanently rejected item (bad input) is moved to the Inbox as REJECTED.
* Queued `check_delivery` captures replay with `commit=false` (previews). The ledger clock is the engine's, so the capture time is carried
  only as metadata (`captured_at`), not into the ledger; nothing stale is silently committed.

## Endpoints added (all in `siteproof/webapp.py`)

| route | purpose |
|---|---|
| `GET /` , `/console` | Field PWA; the older reviewer console |
| `GET /app.js /styles.css /sw.js /manifest.webmanifest /icons/*` | PWA shell (fixed whitelist) |
| `GET /api/field/status` | project id and name, transport note, traffic-light table |
| `POST /api/field/call` | one tool call: `{tool, arguments, idempotency_key?, captured_at?}` -> `{request, result, is_error, ui.light, transport, replayed}` |
| `POST /api/field/sync` | ordered replay of a queued batch (max 50), per item `done` or `rejected` |
| `GET /api/asset/{tag}/timeline` | custody timeline via `query_asset` |
| `GET /api/asset/{tag}/evidence-pack?format=json\|md` | Goods Receipt / L2 SAT Evidence Pack |

Browser-supplied image refs must be data URIs or names of bundled samples; arbitrary server paths are refused.
`import_project_records` is not exposed to the browser. The older form endpoints (`/api/check_install`, ...) are unchanged.

## Evidence pack

Built only from what the record store and ledger hold: identity, PO line with cumulative receipts, FAT status for the serial,
location history with grades, the `query_asset` readiness checks with citations, handoffs and resolutions (matched by
subject == asset tag), gate-tag bindings, every ledger event for the asset with its `seq`, `hash`, `prev_hash` and a LEDGER
citation, and hash-chain verification. Anything absent is listed under `unknowns` ("no ASSET_RECEIVED event", "no gate tag
bound", ...) and `not_held` (photographs, signatures and L2 SAT test results are not stored by SiteProof). Nothing is filled in.

## Honest limits

* Browser-tested only in headless Edge on desktop (390 x 844 viewport, fake camera and microphone device, offline emulation):
  home, camera, burst, verdict screens, retake jump, queue, offline reload and sync, inbox, asset view. NOT tested on a real phone,
  real glove use, iOS Safari, or a real QR through the camera.
* `BarcodeDetector` is not in Firefox or Safari and is partial on desktop Chrome; there the badge reads "zone lock unavailable on
  this browser" and the server decodes QR/AprilTag from the photo anyway. The badge is a framing aid; it never decides anything.
* Burst frames come from the video stream, so on some phones they are lower resolution than a still photo; use `Take photo` for a close-up if a nameplate is unreadable.
* MediaRecorder codecs differ by browser; the WAV conversion needs `AudioContext.decodeAudioData` for that codec. Typed notes always work.
* Install ("Add to Home screen") and the service worker need a secure context (see above).
* Desktop demo hook: `/#demo=install:I2.jpg` or `/#demo=gate:G1_slip.jpg+G1_cargo.jpg` loads bundled samples into the normal
  flow and presses Run check (it sends the same call a phone would).
