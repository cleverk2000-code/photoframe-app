# PhotoFrame · Home Assistant local app

Private PhotoFrame app for Home Assistant OS and a **stock Seeed reTerminal E1002** (800 × 480). No custom firmware, HACS, publicly shared dashboard or always-on local AI model is required. The app's HTML is for HA administration; an opt-in uploader sends complete PNGs to SenseCraft without exposing a network port.

## HA OS installation

1. On the public source repository's [Actions page](../../actions), find the passing **PhotoFrame build and test** run and download the **PhotoFrame-HA-local-app** artifact.
2. Unzip the inner `PhotoFrame-HA-local-app.zip` into the HA OS **local apps** folder (current developer documentation calls it `/local_apps`; older Supervisor/Samba versions may display `/addons`). The folder should contain `photoframe_app/config.yaml` directly under the local apps root.
3. HA **Settings → Apps → Install app → ⋮ → Check for updates → Local apps → PhotoFrame → Install**, then Start and Open Web UI. Start on boot is intentionally off until configured. The production installation and its settings remain local; the public repository contains code and public-domain art only. [HA local app docs](https://contributors.home-assistant.io/apps/first-app/)
4. Under **앱 설정**, choose HA weather entity, reading age/SR, caption style/sizes and optionally enter Workers AI Account ID and scoped token. The connection test uses a generic prompt only. Update tokens locally, never in GitHub, logs or a panel URL.
5. Under **키즈노트**, map each archive child ID to the preferred display name and choose the existing sync button and status sensor. Choose the local Kidsnote archive path under `/media` or `/share` (default `/media/Kidsnote` for new installs), mounted read-only. Auto sync is **off until explicitly enabled**. The app never changes the Kit's existing 168-hour interval. Choose your existing HA weather entity, Kidsnote sync button, and backup status sensor in the local UI. Defaults: 19:00 KST, ±30 minutes, do not repeat an already-successful or active sync, at most one eligible retry at a 15-minute separation, stop starting at the end of the window. A run may finish later.
6. In **앱 설정 → SenseCraft PNG 자동 전송**, enter a fresh HMI API key, choose **기기 불러오기** and the exact device, enable automatic transmission, review sharing consent and save. The key lives in the app's private /data (including potential HA backups). No public port, dashboard URL, fields, custom firmware or repeat uploads are needed. Port 8100 is only an optional LAN preview; do not share it. The account and the display schedule remain yours.
7. A changed 800×480 PNG, **including names and Kidsnote summaries if shown**, goes to Seeed cloud storage. Enable this only if acceptable. An already-approved device retains its dedicated PhotoFrame slots. The app checks one-page membership and uses the scoped replace action for that specific device; older vendor pages may remain in cloud storage. This migration build deliberately does not grant a fresh device automatic deployment without its verified existing approval. The last successful time means API acceptance, not physical refresh. Actual display waits for device connectivity and refresh settings. An uncertain create is paused until you check the cloud and explicitly permit another creation. Other failures retry on a capped backoff. Switching off stops future transmissions; it cannot recall an in-flight upload. Source: [official API](https://github.com/Seeed-Solution/reterminal_skill/blob/main/skill/references/api.md).

## 0.1.21 migration for existing Home Assistant installations

This update is based on the installed 0.1.20 frame behavior, not the earlier public 0.1.12 artifact. Keep the existing local app slug `photoframe`, app data volume, and installation. Back up the app and verify the configured Kidsnote archive path is explicitly saved before updating in place. Do not uninstall, clear `/data`, reuse test assets, or re-enroll a working frame. The existing API keys, selected device/approval, archive, schedules, and saved display settings are local and should remain untouched. A fresh install is not authorized for automatic device assignment by this migration.

If current art is unavailable, outdated, or invalid, the app reports the problem and leaves the previously verified frame alone. It does not render or upload a demo picture. An information mode still generates the regular local Kidsnote/weather panel. Public CI validates packaging using public fixtures only; it does not install in HA, upload to Seeed, or verify the physical screen.

## Defaults / behavior

- Weekday 07:00–09:00 info; 09:00–17:30 artwork; 17:30–22:00 info. Saturday 07:00–09:00 info, then continuous artwork until Sunday 18:30 (Sunday 07:00 resumes hourly artwork changes). Sunday 18:30–22:00 info. No scheduled panel redraw 22:00–07:00: Saturday night's last artwork remains on the display. Each day has its own artwork slots (default Saturday 13, Sunday 12); existing weekend start/end settings now mean Saturday start and Sunday end without changing stored values. Art rotates at each hour during active display hours; the stock panel follows its actual refresh interval.
- **명화 모드**, **알림장 모드**, **스케줄대로 복귀** are HA-side controls. The first two create an override through the next mode boundary, not a persistent edit to the schedule. Previews are the output prepared by HA, not an acknowledgment from the unconnected panel.
- Artwork: curated/eligible public-domain museum images and bounded candidates; a single Cloudflare Workers AI vision request picks eligible works and marks each chosen painting's main subject when configured. Rendering normally fills the screen without stretching, crops around the marked subject, centers on missing or invalid analysis, and crops without artificial margins when a marked subject cannot fit. In 앱 설정 → 명화 표시, turn AI crop off to center the artwork without changing AI selection or captions. Turn it back on to use stored coordinates, or run 오늘 작품 다시 선정 to get new analysis. Artist/title facts are from the museum; kid-level Korean and English captions when available; an unavailable or invalid artwork leaves the current screen unchanged instead of displaying or sending a test image; image-only palette conversion and optional dithering. Default white text with black stroke, alternate black text on opaque white, separate title and explanation sizes.
- English: editable default age 7, SR 3.2, four words. Daily saved result; three new words plus one review where history exists. A local list is the fallback on API failure.
- Kidsnote: archive summaries and supplies stay on the LAN by default. Optional cloud text polishing is limited to generic recognized activity labels after explicit opt-in; raw notes and photos are not sent for text polishing. Enabling SenseCraft separately sends every visible detail of the rendered panel, including names. Precise supplies and dates are extracted from the archive, not invented by the model.
- Display HTML and PNG are read-only and require the high-entropy panel URL. Administration is reachable through HA ingress only. The app stores credentials with restrictive file permissions, not encryption; protect backups and do not forward app ports publicly.

## Information screen palette (0.1.4)

The information screen uses thicker accents in the [official Seeedash](https://sensecraft.seeed.cc/hmi) six RGB primaries and neutrals. Artwork's preview, dithering placement and crop are unchanged; its six palette indices are remapped to those exact RGB values only for the transmitted PNG. Seeedash's official web UI uses image page metadata `dither: 3` (E6 Full Color) and `resolution: "800x480"`; 0.1.3 used generic `dither: 0` (BW). Delivery invalidates the old monochrome page hash once and then skips unchanged colors. Stock firmware is unchanged.

## Device diagnostics (0.1.3)

An already-enabled 0.1.2 installation keeps its API key, selected device and playlist, with an in-memory 90 s startup grace period before normal changed-image delivery resumes automatically. A fresh installation is still off by default. The diagnostic button only reads the official device list; missing playlist/status fields mean unknown, not a failure. A successful downlink is API acceptance, not proof that a device has downloaded or displayed the file. An empty or invalid art catalog leaves the current screen unchanged; it never uploads a sample artwork.

## HA weather on the information screen (0.1.9)

AM and PM show HA's representative hourly temperature and humidity, with the same-hour chance of precipitation if available. If the selected forecast lacks a chance and the optional Seoul regional fallback is enabled, the app asks [Open-Meteo](https://open-meteo.com/en/docs) for the fixed public Seoul city forecast, never Home Assistant coordinates, credentials or family data. This regional chance is the representative hour's forecast, not the chance for the whole morning or afternoon. If HA provides no feels-like value but does provide temperature, relative humidity, and wind with known units, `체감 약` is a [BoM-style shade estimate](https://www.aer.gov.au/system/files/Ausgrid%20-%205.04%20-%20Planning%20Standard%20Spatial%20demand%20forecast%20-%202014.pdf#page=31). Missing values remain a dash; a measured or forecast zero is shown as 0. The next-day switch is 22:00–23:59 KST; midnight displays the same day's forecast as today.

## Tests

`PYTHONPATH=photoframe_app/src python -m unittest discover -s tests -v`

The workflow also builds the container, tests ingress and an incorrect display key, and produces the HA local-app ZIP. A passing container job does not pair, flash or verify the physical reTerminal.


## Private curator ingest

Use only the authenticated Home Assistant ingress for this local app: `GET api/curation-policy` returns the anti-CSRF `session`, KST today/tomorrow dates, approved Chicago identifiers, art slot count for tomorrow, age/SR, independent `providers.words` / `providers.art`, request needs and prepare/activation status. Use the existing HA ingress session cookie and do not log the session, settings, preview, images, or credentials. `request.due` is the read-only late-afternoon signal; the app never calls GPT itself.

- `POST api/curated-once` with the KST current date, four words and enough allowlisted artworks for today's slots. This publishes the local preview regardless of quiet time without switching the current display mode or directly contacting the panel.
- `POST api/curated-stage` with `date` (KST today), `art_date` (tomorrow), and only the GPT-selected fields `words` and/or `artworks`. Stage separately from display. Expect `waiting_sync` or `sync_not_configured`; `applied` means a new scheduled Kidsnote success after staging was observed, the words were committed and tomorrow's art saved. Tomorrow's art never appears as today's list. Repeating the same POST is safe. A different bundle for the same day is rejected instead of replacing it. `expired` means the sync was not observed on the matching day; no automatic changes to Kidsnote settings.
- Both endpoints require `Content-Type: application/json`, current `X-PhotoFrame-Request`, and authenticated ingress. Words are four distinct lowercase English headwords with short English definitions (`{"word":"glide","definition":"to move smoothly"}`). Artwork entries are `{"id":"<approved Chicago ID>","description_ko":"...","description_en":"...","subject_box":[l,t,r,b]}` with an optional normalized crop. All accepted artwork assets and attribution resolve locally. No child data, secrets, or external URLs may be sent.
- Confirm one-off via the authenticated policy's `once.status`, regular web tabs and `GET api/preview.png`. When logging, record only counts, status and PNG dimensions/palette checks. Live panel retrieval remains on the existing SenseCraft cadence.


## Private Kidsnote review

Use signed HA ingress. `GET api/kids-digest` is metadata only (opaque entry keys/digests, pending count, sync, process-ephemeral public key `submit_key_pem`, and current `session` for CSRF). It never returns notes.
`POST api/kids-digest/export` with `{"public_key_pem":"...","challenge":"<32 lowercase hex>"}` and `X-PhotoFrame-Request`. The key must be fresh RSA-3072 SPKI (e=65537). Only encrypted results return. Format `{version:1,alg:"RSA-OAEP-256+A256GCM",challenge,encrypted_key,nonce,ciphertext}` with standard base64 binary fields; OAEP SHA256/MGF1 SHA256, no label, AES-256-GCM 12-byte nonce and appended tag, AAD UTF-8 `PhotoFrame-Kidsnote-v1:export:<challenge>`. Decrypt only in the authorized private review environment.
To submit, encrypt `{"revision":"...","summaries":[{"key":"...","digest":"...","summary":"..."}]}` to the live submit key under AAD direction `submit`; POST `{"envelope":{...}}` to `api/kids-digest` with auth and CSRF. Stale writes return HTTP 409; repeated identical submissions do nothing. Verify safe counts and normal PNG delivery without logging, exporting or persisting source content in a relay.

## Public source and private runtime data

GitHub CI uses only synthetic test fixtures and public-domain artwork and produces the local app ZIP. Existing HA `/data` settings, API keys, panel keys, kid mappings, archive data, approved summaries, and cached panel images must not be committed. The old private data repository is not needed to compile this source. The CI workflow does not use or need HA, Cloudflare, Kidsnote or SenseCraft credentials. Existing installations retain their saved settings and keys when updated in place.


### Daily artwork candidate intake (0.1.29)

PhotoFrame samples the independent [Wikimedia Commons Chicago painting index](https://commons.wikimedia.org/wiki/Paintings_in_the_Art_Institute_of_Chicago).
The date seeds a fresh sample; works from prior days are not excluded. Only
museum-linked JPEG reproductions with public-domain or CC0 file records are
eligible. Downloaded images are decoded, resized and cached before their IDs
are exposed to the GPT curator. The current artwork schedule, curator provider,
and release-on-successful-sync behavior are unchanged. If too few images are
verified to fill the schedule, the existing embedded catalogue is the fallback.

The authenticated curation policy reports `candidate_source`, `candidate_pool`,
`candidates_verified` and verified `candidate_artworks` alongside `candidate_ids`.
Wikimedia is a separate source, not a bypass of a third-party access challenge.

### Dot request controls

The PhotoFrame Kidsnote and art controls record jobs; they do not run an LLM or a local extractive summarizer. Existing independently configured providers and panel schedules are not changed. A linked deployment authenticates to its own private signal-only GitHub repository, with a deploy key generated in the add-on's private data directory. The signal contains a random job identifier and no source data or settings. The Dot claims that identifier over admin-only HA ingress before accessing the existing encrypted digest or public art interfaces. Unlinked deployments leave the direct controls inactive and retain the existing external schedule. Immediate art requests prepare tomorrow's set and do not force a panel refresh.
