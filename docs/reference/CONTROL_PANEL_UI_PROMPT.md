# Prompt: new UI for "RETR0 Server.exe" (control panel 0.5)

Copy everything between the two lines below into a new Claude conversation. Attach the files listed after it.

---

You are rebuilding the user interface of **"RETR0 Server.exe"**, the Windows control panel for a self-hosted,
independently written replacement server for the Android racing game Real Racing 3 14.0.1 (Project RETR0, a
preservation project after the game's official online services ended on 20 March 2026). The attached
`RETR0ControlPanel.cs` is the current version (0.4, about 3,600 lines). Produce a new version (0.5) that keeps every
existing feature working and adds the new screens described below. Read every attached file before you start.

## 1. Hard technical constraints (do not break these)

1. **One C# source file**, `RETR0ControlPanel.cs`, built by the attached `build.cmd` with the C# compiler that
   ships with Windows: `%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe`, .NET Framework 4.x,
   **C# 5 syntax only**. That means: no `$"..."` string interpolation, no `?.`, no `nameof`, no expression-bodied
   members, no `out var`, no tuples, no pattern matching, nothing from C# 6 or later. `async/await` is allowed
   (C# 5) but prefer `ThreadPool`/`BackgroundWorker` + `BeginInvoke` as the current file does.
2. **References allowed:** System, System.Core, System.Drawing, System.Windows.Forms, System.Web.Extensions
   (for `JavaScriptSerializer`). No NuGet packages, no WPF, no WebView2, no external DLLs, no image files beside the
   exe. Icons are Segoe MDL2 Assets / Segoe Fluent Icons glyphs; the logo stays an embedded base64 PNG.
3. **The exe is a window over the existing scripts, never a replacement for them.** Every action must run one of:
   `retr0_server.cmd`, `client.cmd`, `phone.cmd`, `store_grant.ps1`, the bundled Python
   (`python\Scripts\python.exe -I <script>`), `adb`, or an HTTP call to the local sync service on
   `http://127.0.0.1:8781/retr0/admin/...`. The Python services must stay plain files that can be edited and
   restarted without rebuilding the exe. If a feature needs a new server endpoint, write it as a separate,
   clearly marked patch for `retr0_local_service.py` (section 6), not as logic inside the exe.
4. **Paths are relative to the exe's own folder** (the server package root, next to `retr0_server.ps1`). No
   hard-coded `D:\` paths.
5. **Network:** the exe listens on nothing and talks only to `127.0.0.1` and adb. It must never contact any EA,
   Glu, CloudCell or Google host, and must never trigger a real Google Play purchase.
6. **Long commands** run in the background with progress shown, are cancellable where the script allows, and
   time out after about 2 minutes with a clear message. The UI thread never blocks.
7. **Destructive actions** (uninstall, install-fresh, save push/install/revert, deleting files, overwriting a
   device's APK) need a confirmation dialog that names exactly what will happen, and say whether it can be undone.
   Keep the existing `DangerRow` pattern.
8. **No secrets on screen or in logs:** never display or log the save key, player tokens, the `salt` or `tokens`
   fields of `state.json`, Google account details or device serials in full (show the last 4 characters).

## 2. Keep everything that exists today

Keep the current visual language (dark/light theme, `Theme` tokens, left navigation `Rail`, `HeaderBar`, `DockBar`,
`Card`, `Page` row layout, `Toast` "stopped unexpectedly", activity `FeedList`, `ThemedList`, `Toggle`) and all ten
pages with all their buttons and behaviour:

| Page | Current purpose |
|---|---|
| Overview | service tiles, state line, quick actions |
| Server | start / stop / restart / status of dns, cdn, sync, mp (with sync, LAN mode) via `retr0_server.cmd` |
| Multiplayer | real-time race room (`mp_udp_logger.py`, UDP 60000-60002, `runtime\mp_room.json`) |
| Emulator & client | `client.cmd status/apply/restore/install-fresh/play/ui-text/ui-text-restore/fix-reboot` |
| Phone & tablet | `phone.cmd list/status/setup/undo/save-backup/save-import` for a USB device that plays over Wi-Fi |
| Gifts | queue gifts via `POST /retr0/admin/gift`, list queued/delivered |
| Save editor | `tools\save_editor\retr0_save_tool.py` (status, import, pull, fields, set, set-field, revert, export, push, backup, install) |
| Time trials | `services\local_service\wtt_publish.py` (import-base, catalogue, schedule, set-schedule, publish, unpublish, status) |
| Files | open package folders |
| Logs | tail `runtime\*.log` |

Refactor freely (split the giant `MainForm` into one partial-free nested class per page is fine as long as it stays
one file), but do not drop a button. At the end, list every old action and where it now lives.

## 3. New screens to add

The server has grown well beyond what the panel shows. Add these pages to the rail, in this order after Gifts:

### 3.1 Store & sales
Data sources (all in `runtime\sync_data\`):
- `packs.json`: store packs (built by `pack_catalogue.py`). Each pack: id, cars, R$ (`a`), Gold (`b`), M$ (`c`),
  `kind`.
- `recpacks.json`: 368 recommended (VIP) rec packs, ids 1000000-1000367, same fields, `"kind": "rec"`.
- `sales.json` (optional, may not exist): `{"packs": [pack ids], "rec_packs": [rec pack ids]}`. When present it
  overrides the weekly rotation.
- The weekly plan: the sync log line `sales: N pack sales + M rec pack sales until <date> UTC`
  (`runtime\sync.log`).

Show:
- **This week's sales**: the 40 pack sales currently offered (slot product ids 10426-10435, 10437-10446,
  10467-10476, 10605-10614), with pack id, car names, rewards, and "until" date. Mark whether they come from the
  rotation or from `sales.json`.
- **Rec pack sales**: off by default (`REC_SALES_PER_WEEK = 0` in `retr0_local_service.py`) because the game's store
  did not display type-18 rec sales in testing. Show the state clearly ("Off - rec packs are still offered by the
  game's own Recommended Packs"). Offer an "experimental" toggle that writes `rec_packs` to `sales.json`; label it as
  untested and say a sync restart is needed.
- **Pack browser**: searchable, sortable table of all packs and rec packs (filter by car name, kind, reward), with a
  "Pin to this week's sales" action that edits `sales.json` (write via a temp file + rename; keep a `.bak`).
- **Reset to rotation**: removes `sales.json` after confirmation.
- Button: "Restart sync to apply" (runs `retr0_server.cmd restart -WithSync` with `-Lan` if LAN mode is on).

### 3.2 Store grants (client build)
The RETR0 client APK has native "store preservation grants": every store product is awarded free locally, nothing
reaches Google Play. Read-only page plus actions:
- Show which APK each device runs: emulator via `client.cmd status`, USB device via `phone.cmd status` (both print
  `sha256 <hash> -> <file name>`; known files are in `client\apk\`). Show 64-bit vs 32-bit build, and LAN vs normal.
- List the APK files in `client\apk\` with size, short sha256 and modified date.
- Explain in one line each: currency packs, sale packs, rec packs, "store available" patch (lets purchases work on an
  emulator with no Google account). Pull this text from a constant table in the code, not from the network.
- Actions: `store_grant.ps1 status/apply/restore` (and `install-fresh` behind a danger confirmation).

### 3.3 Players & leaderboards
- Players: `GET /retr0/admin/players` (JSON list: key, username, model, address, last_seen, waiting gifts).
  Table with sort and search. Show last-seen as relative time.
- Rename: `POST /retr0/admin/username?to=<key>&name=<urlencoded>`; validate length and characters before sending.
- Cars: `GET /retr0/admin/cars` for name lookups in other tables.
- Leaderboards / best times: if the server has no endpoint yet, specify a new read-only endpoint
  `GET /retr0/admin/times` (section 6) returning per-event best times per player, and show them as a table grouped by
  event with the player's rank.
- Multiplayer ratings and names: `runtime\sync_data\mp_ratings.json`, `mp_names.json` (read-only table).

### 3.4 Server settings
- Server variables: show `server_variables` from the sync service (currently empty, so the game's defaults apply).
  Show the known rec pack defaults as reference: RecPacksMaxCurrentOffers 3, RecPackMaxPotentialOffers 25,
  RecPacksOfferTimeout 28800 s, RecPacksKeepOfferUntilSold 1, RecPackStreamTriggerPercent 15, RecPacksEnabled 1.
  Editing is "experimental" and goes through a new endpoint (section 6), never by writing `state.json` directly.
- Environment switches the panel passes when it starts the services (e.g. `RETR0_REC_SALES`), stored in a small
  `config\panel.json` the panel owns.
- LAN mode on/off, PC LAN IP detection (show all IPv4 addresses, let the user pick).

### 3.5 Overview additions
Add cards: "This week's sales" (count + until date), "Players seen in the last 24 h", "Client on emulator / phone"
(build names), "Rec sales: off/on".

## 4. Design and quality bar

- Make it look like a polished modern Windows 11 app: 8 px spacing grid, consistent card radii, clear hierarchy
  (page title, subtitle line naming the script it drives, then cards), readable tables with zebra rows, sticky headers,
  sortable columns, empty states that say what to do next ("No sales.json - the weekly rotation is used").
- Every page has a status line that shows the last action, its exit code and duration, plus a "Show output" expander
  with the raw script output.
- Keyboard: Ctrl+1..9 switch pages, F5 refresh the page, Ctrl+F focus search.
- Responsive to window size down to 1100x700 with per-page scrolling; DPI-aware (PerMonitorV2 via manifest-free
  `SetProcessDpiAwareness` call, as today).
- No blocking message boxes for normal results; use the toast and the feed. Message boxes only for confirmations.
- All JSON parsing is defensive: a missing or malformed file shows a friendly empty state, never a crash.

## 5. Process

1. First reply: a short plan, the new page list, and a table mapping every existing action to its new location.
   Wait for my OK.
2. Then deliver the complete new `RETR0ControlPanel.cs` (whole file, not a diff), split across replies if needed,
   each part clearly numbered so I can paste them together.
3. Make sure it compiles with `build.cmd` (C# 5): list any construct you were unsure about.
4. Separately, give the `retr0_local_service.py` patch for section 6 as a unified diff, plus unit tests in the style
   of the existing service code.
5. End with a manual test checklist (one line per button).

## 6. New server endpoints (Python patch, only if needed)

Add to the admin handler in `retr0_local_service.py`, local-only like the existing `/retr0/admin/*` routes:
- `GET /retr0/admin/sales` -> the current plan: `{"until": ..., "source": "rotation"|"sales.json", "pack_sales": [...],
  "rec_sales": [...]}` (reuse `sales_plan`).
- `GET /retr0/admin/times` -> best times per event (no tokens, no salt, no device ids).
- `GET /retr0/admin/server_variables` and `POST /retr0/admin/server_variables` (JSON body, whitelist of known names,
  type-checked).
Never return `salt`, `tokens` or raw device identifiers from any endpoint.

---

## Files to attach

Attach these from `D:\RETR0_Server` (the server package) unless noted.

**Required**
1. `tools\control_panel\RETR0ControlPanel.cs`: the current UI (the file being rewritten)
2. `tools\control_panel\build.cmd`: how it is compiled (C# 5, .NET Framework 4.x)
3. `services\local_service\retr0_local_service.py`: the admin endpoints, sales plan and data files
4. `retr0_server.ps1`: start/stop/restart/status, `-WithSync`, `-Lan`
5. `client.ps1`: emulator commands and APK names
6. `phone.ps1`: USB phone/tablet commands
7. `store_grant.ps1`: store grant commands
8. `OVERVIEW.md`: how the whole package fits together

**Strongly recommended**
9. `README.md`
10. `services\local_service\pack_catalogue.py`: the pack/rec pack JSON format
11. `tools\save_editor\retr0_save_tool.py`: the save editor's commands and JSON output
12. `services\local_service\wtt_publish.py`: the time trial commands and JSON output
13. `<project>\07_DOCUMENTATION\STORE_PRESERVATION_GRANTS.md`: what each grant does (SP-22 to SP-25)

**Small samples (trim first)**
14. `runtime\sync_data\packs.json` and `recpacks.json`: cut each down to the first 5 entries so the format is clear
    without uploading the full lists.
15. `runtime\mp_room.json`: as is.
16. A few lines of `runtime\sync.log` that include the `sales:` line.

**Do NOT attach**
- `runtime\sync_data\state.json` (contains the `salt`, player `tokens` and device ids). If the format is needed,
  make a copy with those fields replaced by `"REDACTED"`.
- Any APK, `.so`, `CC_SeedData.bin`, save file, `cloudsave` folder, or anything from the game's data folders.
- `CLAUDE.md`, keys, or your Google account details.
