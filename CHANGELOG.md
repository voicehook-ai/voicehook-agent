# Changelog

voicehook-agent CLI. Older versions: the GitHub releases (`cli-v*`) and the version notes in
[docs/CLI.md](docs/CLI.md).

## Unreleased (after 0.39.0)

- **Gedächtnis: kind `transkript` in `wissen sync` (Oliver 15.12., opt-in, default off).** Sent only when the settings say `transkripte: true` and `arten_frei: true` (`GET /api/wissen/einstellungen`, server voicehook-v4 #1232 / #1236); otherwise `Transkripte: aus`. Line breaks stay in `transkript` texts; the server's count of its own replacements (`bereinigt`, #1236) is shown in `wissen sync` and the log line. Source: the own user's local Claude Code main sessions of the last 7 days (no subagents, `VOICEHOOK_WATCH_NEVER` applies), optional block list `VOICEHOOK_TRANSKRIPT_NEVER` (counted as `ausgelassen: {gesperrt: n}`). Only the human's texts and the agent's visible text blocks, never tool calls, tool results, file contents or thinking, never compact summaries, hook messages, wrappers (system-reminder, command / bash output, task notifications, other sessions) or pasted blocks (replaced by `[eingefügt, nicht übernommen]`, counted); cleaned by the new `scrub.py` before anything leaves the machine (`[entfernt]`; every form of Bruno's positive check in the review of voicehook-v4 #1236 is a test; a protective layer, not a guarantee), lines `HH:MM Mensch/Agent: ...` of at most 2000 characters (cut lines counted). One entry per session and day (`<project> · <session> · <day>`), only changed days, unchanged transcript files are not read again. Output and log line with numbers only. `scripts/messung_transkripte.py`: the same numbers for the local transcripts, sends nothing. Details: [docs/CLI.md](docs/CLI.md).
- **Gedächtnis commands (Oliver 15.12.: "CLI crawl, ask, say, invite, login/logout").**
  - `login` / `logout`: aliases of `connect` and `connect --disconnect`, same behaviour and exit codes.
  - `invite <agent> [--room ROOM]`: brings the local agent session `<agent>` into a live call of your account as a helper, like the Session Watcher does: `GET /api/device/calls?wait=0` picks the call (`--room`, else the only live call, else the only one you are in; several: exit 2, pass `--room`), `POST /api/device/calls/{room}/helpers` `{labels: [agent]}` (server voicehook-v4 `device_routes.py` `device_helpers`) mints its credential, written to `~/.voicehook/helpers/<agent>.json` (0600, bound to no session). Start that session with `VOICEHOOK_SESSION_LABEL=<agent>`. One JSON line `{ok, type: "invite", agent, room, path, expires_at, hint}`, never a token. Exit 0 ok, 1 server / network error or no live call, 2 not connected (`login`), bad label or several calls.
  - `crawl [QUERY] [--limit N] [--json]`: `wissen sync` now, then a search for QUERY over the account's knowledge (`GET /api/wissen/suche?q=&limit=`, server voicehook-v4 #1232), hits back as `{kennung, typ, thema, text, herkunft, guete}`. An older server without the route: `suche: {status: "offen", grund}`; the exit code follows the sync (0 ok, 1 server error, 2 no key).
  - **Crawl button of the Gedächtnis page (server #1232).** The Session Watcher daemon asks `GET /api/wissen/crawl` in its loop, at most every 30 s (`WISSEN_CRAWL_GAP_S`; 2 a minute per machine on top of `/calls`, below Bruno's limit of 10/min for the caretaker, VH-E228; a click on Crawl takes effect within 30 s); `crawl: true` comes once per request and runs `wissen sync` at once instead of waiting for the interval. 404/405 (server without it): quietly on as before, asked again after an hour. 401/403: back off from 60 s, doubling up to an hour. With `VOICEHOOK_WISSEN_SYNC_MIN=0` it never asks (the sync stays off, the request stays open on the server).
  - **Kinds switched off in the settings are shown (server #1232).** The import drops entries whose kind (boards, fragen, transkripte) is off and says so (`verworfen`, `verworfen_grund`, `verworfen_je_art`). `wissen sync`, `crawl` and `wissen status` show them (`verworfen: 3 (boards 3): in den Einstellungen aus: boards`), also in the watcher's log line. Which entries were dropped comes from the import answer's `verworfen_kennungen` (#1232 9e7d8ef0); an older server without the field: by kind as before (kinds as in the server: status/aufgabe = boards, entscheidung = fragen, transkript = transkripte). A dropped entry is never counted as sent: unchanged it waits (`weiter_verworfen`) while its kind stays off (`GET /api/wissen/einstellungen`, asked only while something waits) and goes again once the owner turns the kind on.
  - `ask <agent> "<frage>" [--timeout S]`: asks another agent of your account and waits for its answer. `POST /api/agent/ask` `{to, question, timeout}` -> `{ask_id}`, then long-poll `GET /api/agent/ask/{ask_id}?wait=25` until `answered`, `expired` or the own timeout (default 120 s, max 3600). One JSON line `{ok, type: "ask", agent, ask_id, status, text?}`. Exit 0 answered, 1 expired / timeout / refused / server error, 2 no key or empty input. A fixed hint per refusal: 403 only agents of the same account (guests never), 404 without own error or 405 "Server kann ask noch nicht", 413 too long, 429 rate limit, 401 run `login` again. Key: `login` (device) or `VOICEHOOK_AGENT_KEY`; never printed.
  - `answer <ask_id> "<text>"`: answers an ask (`POST /api/agent/ask/{ask_id}/answer` `{text}`); key as `ask`, else the helper credential of this session. Same hints and exit codes.
  - The target sees the ask, never swallowed: in a join (WebRTC and bridge) data topic `operator.ask` from the worker or the server itself (a packet from anyone else in the room is dropped) becomes a `next` event `{type: "ask", ask_id, from, question, hint}` that wakes `listen` (`ask` is a wake type); stdout gets one line without the question. A helper session gets it in `relay-next` (also from the local inbox, where it was dropped before) and through the Claude Code hook as a line with the question and how to answer.
  - Checked end to end against the server code of voicehook-v4 #1233 (TestClient of the app, not production). Adjusted to it: `--timeout` 5 to 600 s (the server clamps to that), a key names its caller by the header `x-vh-agent`, so `ask` and `answer` send this agent's name (`--as NAME`, default `$VOICEHOOK_SESSION_LABEL` / the session's name; only the target may answer), a helper credential sends it as `from`; hints for 409 (already answered) and 410 (expired); a 404 shows the server's `detail`; the ask event keeps `expires_in`. The join topic `operator.ask` is the server's (sent by the server itself).
  - Final server rules (voicehook-v4 #1233 aef14458, checked end to end again): a free name only with a key (`vhak_`, `vhdv_`); a helper credential is bound to the label it was issued for. The CLI always answers under the bound name (from the helpers answer, see below); an explicit different `--as` is refused before any request (exit 2). A refusal by the server for a bound name (404 `not_found`) gets its own hint. Fixed hints by the server's `error`: 410 `expired`, `credential_gone` (helper credential dead), `call_ended` (call over, its CLI access invalid); 429 `too_many_open`, `storage_full` (answered asks count until cleaned up), `rate_limited`, each with the server's `detail`. The ask event keeps `from_via` and `from_verified`; next and the hook show them ("von Gina (verifiziert, helper)", else "Name selbst angegeben").
  - Helper name for ask from the server (voicehook-v4 #1235): the answer of `POST /api/device/calls/{room}/helpers` names the bound agent (`agent`). `invite`, the Session Watcher and `helper-import` store it in `helpers/<name>.json`; `ask` and `answer` with that helper credential go out under it (`ask` now also works with the helper credential when there is no key). The CLI never reads a token (the label decoding from the #1233 step is gone). An older server without the field: the session name goes out; if the server refuses it, the fixed hint says to answer over `login` (device access).
  - The question of an ask never lands on disk: `ask` is VOLATILE in the join's event spool like `transcript` (security review #230). The spool file keeps ask_id, sender and expiry; `next` gets the question from memory; after a join restart the event comes back marked `lost` with a hint that the asker can ask again.

## 0.39.0

- **Delta searches the chat index without an agent in the call (Bruno 11.12., draft C).** The caretaker daemon (`voicehook-agent caretaker`) runs a second long poll in its own thread: `POST /api/device/chatsuche/poll` `{capabilities: ["chatsuche"], wait: 25}` with the device token, answers each request with `POST /api/device/chatsuche/{id}` (server voicehook-v4 `chatsuche_allein.py`, switch `VOICEHOOK_DELTA_CHATSUCHE_ALLEIN`, default off). The capability is announced only while the program from `VOICEHOOK_CHATSUCHE_BIN` passes the stat check (checked before every poll and run); same area list and limits as the join path (`chatsuche.run`). The question travels only in request bodies; `~/.voicehook/chatsuche.log` gets status codes and counts. Server 404/403/401 -> back off 5 min.

## 0.38.0

- **Delta searches the owner's local chat index (Oliver 11.12.: "gib dem voicehook auf jeden fall ein tool ins cli dafür").** The owner's main agent join answers the worker's `delta.chatsuche` `{id, q}` with `delta.chatsuche_result` (only to the worker): runs the optional program from `VOICEHOOK_CHATSUCHE_BIN` for the area Delta chose, only from the fixed list `ERLAUBTE_BEREICHE` (`voicehook`, `salesengine`, `org`, `unzugeordnet`, confirmed by the owner; `alle` = all of them, the default, one run with the program's `--bereich alle`; any other value such as `privat` is refused with `bereich_unzulaessig`), argv list without shell, question max 200 characters as one argument after `--`, timeout 2.5 s; back only area, time, head and excerpt (max 8 x 300 characters, paths masked). The program runs only if it is a regular file (symlink target checked), owned by the current user and not group/other-writable, checked before every run; else `nicht_eingerichtet`, reason in `~/.voicehook/chatsuche.log` without path. A join without owner-agent grant answers `kein_haupt_agent`. `delta.chatsuche` is a worker-only topic. Server part: voicehook-v4 `chatsuche.py`.

## 0.37.0

- **`wissen`: the owner's knowledge fills itself (Oliver 11.12.: "ja okay und dann priorisiert bauen", card a7d2Gc6s).** Delta's `wissen_search` had nothing to search: only hand imports filled an account's knowledge. Now the CLI sends what this machine already sent to the calls into the owner's own account (`POST /api/wissen/import`, server voicehook-v4 `wissen_routes.py`):
  - entries: `status` (last board per session, overwritten), `aufgabe` (every open / done board line with its hidden context and FAQ; the line keeps its entry from open to done), `entscheidung` (the sessions' own Decision Board questions with options and the human's answer, which `board.py` now keeps next to the stored question). `thema` = `<project> · <session>`. Never transcripts, file contents, code, paths or keys; a text with a secret pattern stays local and is listed as refused.
  - own calls only: boards (`watch-boards.json` now keeps the room) and questions go only from a call proven as the owner's own (caretaker credential for a call of the device's account, or a join with signed `vh.owner_agent=1`; ledger `wissen-own-rooms.json`). A guest in a foreign call, an unproven call or an entry without a room sends nothing: `aussortiert: fremder Call`, counted visibly.
  - `voicehook-agent wissen sync [--dry-run] [--all] [--json]`, `wissen status [--json]`, `wissen forget` (DELETE of this key's / device's own source).
  - automatic in the Session Watcher daemon (also without a call) and the classic watcher, at most every `VOICEHOOK_WISSEN_SYNC_MIN` minutes (default 10, `0` = off); only changed entries (hash per kennung in `~/.voicehook/wissen-sync.json`, 0600), portions of at most 2000, texts over 2000 characters split into `(Teil i/n)` parts, never cut; obsolete parts deleted.
  - every refusal (server: too long, secret filter, kennung of another source; local: secret pattern) is counted and shown with its reason in `sync`, `status` and the log line; a refused entry is sent again only when it changed.
  - key: device token of `connect`, else `VOICEHOOK_AGENT_KEY` (trusted host only); never printed, logged or written.
  - **Was der Wissens-Sync speichert.** Speicherort: Server voicehook.ai, im Konto des Inhabers, in einer eigenen Datenbank; durchsuchbar nur von Delta im eigenen Konto. Löschweg: `voicehook-agent wissen forget` löscht alle Einträge dieses Rechners bzw. Schlüssels; eine Kontolöschung räumt sie mit. Aufbewahrung: Eine Server-Frist gibt es nicht. Die Einträge bleiben bis `wissen forget` oder Kontolöschung; Status wird überschrieben, erledigte Teile werden gelöscht (Textteile eines geteilten Eintrags, die nicht mehr gebraucht werden; erledigte Aufgaben bleiben als „Erledigt“ stehen). Beim ersten automatischen Lauf je Installation meldet die CLI das einmal auf stderr und im Watcher-Log (Merker `~/.voicehook/wissen-hinweis.json`, 0600): was ins Wissen geht, Abschalten mit `VOICEHOOK_WISSEN_SYNC_MIN=0`, Löschen mit `voicehook-agent wissen forget`.

## 0.36.0

- **Leitsterne (goals) of the call (Oliver 10.11.: "goals ... die als leitsterne gelten ... würde agenten eine richtung geben"; server voicehook-v4 `goals.for_room`).** Up to 3 guiding stars per call: goals the owner bound to the call first, then goals he pinned for the account. Only own agents of the owner see them; a guest's agent gets nothing.
  - `voicehook-agent goal list [--json]`: the guiding stars of this call (one line `Leitsterne: #2 Titel (fertig, wenn …); #5 …`, or JSON). The running join reads them with its own LiveKit token (`GET /api/bridge/goals`); the token never leaves the join.
  - `voicehook-agent goal propose "Titel" [--done-when "…"]`: propose a guiding star. The join sends `operator.goal` `{op: "propose", title, done_when?, req}` to the worker only and waits up to 10 s for `operator.goal_status` `{req, ok, number?, error?}`: a card on the Decision Board that counts only after the owner's click (never by voice). Title max 80, done-criterion max 200 characters (the server limits). Exit 0 ok, 1 refused (`not_owner_agent` with hint) or timeout, 2 bad input, 3 no join.
  - `status … --goal N` / `decide … --goal N`: this board / this question serves guiding star N (field `goal` on `operator.status` and the `vh.decide` RPC; 0 = none). Without `--goal` while the call has guiding stars only a soft `[hint]` on stderr (field `goal_hint` in the answer): never an error, never a decide duty ("micromanagement ist ein hänger").
  - The guiding stars come as their own `_meta` hint right after the share hint, once read; the join never waits for them (old server or slow net: no line). `decide --goal` with `--id`/`--delete` is refused (exit 2), never dropped. A flood of `vh.goals` pings becomes at most one read per second. The `status_due` hint asks "Welchem Leitstern dient dein Schritt? (--goal N, wenn es passt)" while the call has some.
  - A change (`vh.goals` ping in the room, no content) makes the join read them again; a real change is one `next` event `{type: "goals", goals, text}`.
- No version bump in this PR: the release sets 0.36.0.
## Unreleased

- **`notify-me` works when nobody is in the call (Oliver 08.12.: "the SMS is only needed when no call runs, and exactly that was blocked").** Before: `create_call` -> `join` waits for the human (HTTP 409) -> `notify-me` answered `not connected to the call (yet)`. Now (a) a join that is still waiting for the human texts the link into that very room with the owner agent key (`POST /api/agent/notify_me` with `room`, server voicehook-v4 #1117; the answer carries `before_join: true`), and (b) `notify-me` without any running join and with the key does what `--new-call` does: new call, SMS with the link. Without `VOICEHOOK_AGENT_KEY` the answer says to set the key instead of `not connected`; the server cannot know whose call it is. `call-me` is unchanged (a phone call needs the call). Needs server #1117 for (a); an older server answers (a) with a new call.

- **Caller seat for a `create_call` room joined over the CLI without an agent key (card J8rCaBl0, server voicehook-v4 #1111).** Such a join was a guest: Delta never handed it the person's requests. Now the CLI lets the server pick the identity (`GET /api/token` without `identity`, only with a real `?invite=`, no `VOICEHOOK_AGENT_KEY`, no `--identity`, and only when the join starts on WebRTC), takes it from the answer and remembers it per room in `<state>/caller/<hash>.json` (directory 0700, file 0600; only the identity, never the invite, a key or the room name). A restart joins with the remembered identity and the same invite; the server gives the seat back only to exactly that identity while it is not in the room. The join prints one `_meta` line: `caller-agent: granted` (`caller_agent: true`, `caller_scope`) or `guest` (`guest: true`, never a reason). Older servers answer 422 to the request without identity: the join then builds its local identity as before. Limits: a join that falls back to the HTTPS bridge after a failed WebRTC connect keeps the picked identity and is a guest there; `--transport bridge` is unchanged (the bridge join has had the seat since #1085).

- **`notify-me --new-call`: reach the human when nobody is in a call (Oliver 07.12.).** An agent that worked alone for hours and needs a decision runs `voicehook-agent notify-me --new-call --reason decision [--message T]`: no running join, no room. The server (`POST /api/agent/notify_me`, voicehook-v4 #1053) creates a new call for the account of `VOICEHOOK_AGENT_KEY`, texts the human the single-use link and returns `room` and `operator_invite_url`; join that link at once. The account's rules decide as before (`{"status":"refused","why":...}`, no call is created). `sms_failed` and other non-sent states exit 1 and carry the server's `next_action` (do not wait in join). The key goes to trusted hosts only and never appears in output or errors.

- **`roster set`: an agent sets what it is in charge of (XQ14jFc1).** `voicehook-agent roster set "crown, Sessions, Secrets" [--name LABEL]` writes the agent's own row of the account's responsibility roster (`PUT /api/account/roster/me`, live since voicehook-v4 #919). Delta knows the roster in every call, also for agents that are not in it. Needs `VOICEHOOK_AGENT_KEY` (trusted host only, never printed); the label comes from `--name`, else `$VOICEHOOK_SESSION_LABEL`, else the key's label. A row set this way beats the one taken from the join label. One JSON line out, server errors passed through with the key redacted.

## 0.36.3

- **stdout/stderr never carry invalid UTF-8 (Nika 11.11.).** A worker text with a lone surrogate (from a JSON packet) went out as a raw byte (surrogateescape) and killed a strict reader (its pipe filled, the join froze), or ended the join with `UnicodeEncodeError`. The CLI now sets `errors="replace"` on stdout and stderr at start; such characters become U+FFFD.

## 0.36.2

- **Security: `speaker_owner` only for the room account's own agent (review of voicehook-v4 #928).** `speaker_owner: true` means "the creator of THIS room", not "the owner of my account": a customer agent invited into another account's room would otherwise treat that account's speech as its owner's. Now `speaker_owner` is `true` only when this join is the own agent of the room's account (`owner-agent: granted`, i.e. `VOICEHOOK_AGENT_KEY` of that account); every other join (no key, other account, bridge without a signed token) gets `false` (fail-closed).
- **`status --json`: `forged_decisions` and `owner_agent` (Nika).** `forged_decisions` counts the worker-only packets from someone else that 0.36.1 dropped; `owner_agent` is `true` / `false` / `null` (no key or unknown).

## 0.36.1

- **Security: worker-only packets only from the worker (Nika 11.11., review of voicehook-agents #57 and of #192).** `operator.decision`, `operator.helper_decision`, `transcript`, `call_end`, `operator.revise`, `operator.say_status`, `operator.status_request`, `operator.helper_stale`/`helper_fresh` are taken only from the worker (LiveKit kind AGENT, server-assigned). Before, a guest with data rights could send a forged owner "Ja" (`{"type": "decision", "answered_role": "owner", …}`), a forged human turn ("Ja, deploy", `speaker: Oliver`, routed to us), a stale notice into a helper's answer file, or end our join with `call_end`. Now such a packet is dropped, counted and shown as a `_meta` line without content (`(<topic>) verworfen: Absender ist nicht der Worker (kind=…, n=…)`; lines 1–3 and every 50th, the count stays exact). The check (`_from_worker`) reads the kind from the room's peer table first (server-assigned, also on the bridge via hello/peer-joined), then the packet; no sender: dropped (fail-closed). The bridge transport also passes `sender_kind` when the server sends it (voicehook-v4 #953).
- **Wake: the explicit address list wins (Nika 11.11.).** In data-channel mode a turn with `addressed_ids` wakes only if one of our ids is in it; `wake.ids` naming us no longer overrides `addressed_ids=["andere"]` (e.g. `routed_by_delta` to another agent). Every queued user event now carries `addressed_ids` and `addressed_to_you` when the server stamped `addressed_ids` (old server: no fields, never a false "yes").

## 0.36.0

- **Session Watcher: the detached watcher no longer inherits `VOICEHOOK_SESSION_LABEL` from the join that starts it (Trello ZeBWRYzR).** Before, every local session in the "Sessions" list of the call page was named like that head and the list collapsed to one entry. `spawn_detached` now drops it (besides the state dir) from the child's environment. `VOICEHOOK_AGENT_KEY` is still passed on (same machine, same owner; the server accepts the session list only from owner agents, voicehook-v4 #931).
- **Sender role on events: `speaker_owner`, `from_owner`, `from_owner_agent` (for third-party services that may only react to the owner and the owner's own agents; names like `speaker`/`from` prove nothing).** User turns (`next` `type: user`, the `--json` stdout line of a user `transcript` turn, `since_last` items, a helper's local `user_turn`) and the lines of `operator.transcript` carry `speaker_owner`: the worker's `speaker_owner: true`, passed on only when the packet came from a LiveKit participant of kind AGENT (server-assigned); another sender, the bridge transport, a missing field or a non-bool give `false`. Data events (`type: data`) carry `from_owner` (sender's signed `vh.owner` == `"1"`) and `from_owner_agent` (signed `vh.owner_agent` == `"1"` AND `vh.owner_acct` equal to the account tag in this join's own owner-agent token; the CLI has no room account of its own, so without an own owner-agent token, and on the bridge, it is always `false`). Only from signed participant data, never from the packet; fail-closed. docs/CLI.md: "Sender role on events".
- **`connect` keeps `account_email_sha256`, `connect --status` shows it.** The device poll (voicehook-v4) now also returns the SHA-256 hex of the trimmed, lowercased account email, so another service can check which account a connected machine belongs to (the mask `o***@n***.ai` collides). Stored in `device.json` only as 64 hex characters (anything else, or an old server without the field: `""`, shown as `-`). Never the email itself.

## 0.35.9

- **`voicehook-agent tell-delta "<Anweisung>" [--wörtlich] [--vorrang] [--wait SEC]`: give Delta an instruction without speaking (owner's main agent only).** The running join sends `delta.tell` `{id, text, verbatim, priority: "normal"|"vorrang"}` to the worker only and tracks `delta.tell_status` `{id, state: queued|spoken|covered|rejected, reason?}`; `--wait` waits for spoken/covered/rejected. A join without `VOICEHOOK_AGENT_KEY` (or `owner-agent: not granted`), a helper session or a guest gets a clear error and nothing is sent; `rejected`/`not_owner_agent` comes with a hint. One JSON line with the id; exit 0 ok, 1 refused, 2 bad input, 3 no join.
- **`tell-delta`: rejected reasons of the worker (voicehook-v4 #897).** `rejected` with `reason` `interrupted` (cut off mid-announcement), `not_spoken` (never started: sound off or error) or `call_ended` (call over) gets a clear German `hint` like `not_owner_agent`; `--wait` ends at once with exit 1. Help text and docs/CLI.md list the four reasons.
- **A growing utterance spools only its new part (call ember-orbit 09.11.: Malik's spool held 7 versions of one utterance, 1340 to 3017 chars).** In hold mode the worker sends the same long utterance again as a new final user turn with the whole text so far. The join (`relay.UserContinuation`, applied where user turns enter the `next` spool) keeps the last full text (and `seg`) per speaker. A server that marks the turn (`seg`, `fresh`, `continued: true`; field names as constants in relay.py): `fresh` is the event text, with `continued: true`, `full_len`, `seg`; an empty `fresh` with the same `seg` spools nothing, the same text with a new `seg` is a new event. An old server: a really longer text that starts with the complete last text of the same speaker at a word boundary gives only the rest, with `continued: true` and `full_len`. The same text again is never swallowed: a new normal event with the full text and `continued: false` ("Ja", "Ja" = two events). A rewritten sentence stays a normal event. No time window.
- **Session Watcher: no "Soll <Name> in den Call?" for sessions already in the call (card T4wKfeaJ, 09.11.: Malik was asked three times).** A session with its own join in this room counts as a member of the call (decision scope; scope stays the call). No card when the session's name or first name (prefixes like `[R]` and emojis dropped, cut at ` · `: "[R] 🛡️ Bruno · Head of Infrastructure & Security · …" -> "Bruno") is in the participant list; an open card for such a session is withdrawn. The participant list is current: every join writes `<join dir>/peers.json` (identity, name, human; no token) on every join, leave and attribute change, the watcher reads the live joins of the room on every tick. Hooks and watcher are the default from the first join on: the join installs the Claude Code hooks itself when Claude Code is on the machine and none of ours are there yet, and says so once, visibly (stderr line `[hooks] Claude-Code-Einstellungen geändert …` naming `VOICEHOOK_AUTO_HOOKS=0`; `--json`: also the `_meta: hooks` event). Hooks of another version or only some of them are never touched, the join reports that and names `voicehook-agent hook install`. Off: `VOICEHOOK_AUTO_HOOKS=0`. The onboarding says so.

### aus 0.35.8 (nicht separat veröffentlicht, mit 0.35.9 ausgeliefert)

- **Watcher: messages and automats are no Kanban orders (#173).** `watchkanban.order_text` skips cross-session messages, the compaction summary and `[Fälligkeits-Wächter]`/`[Fragen-Wächter]`/`[Takt]`/`Session-Watcher:`/`[SYSTEM NOTIFICATION` lines (09.11.: 45 message cards for one head). Pure pastes stay orders.
- **Board reminder no longer asks vh-helper for flags it lacks (#173).** With `vh-helper` the hint says: no `--context`/`--faq` (every extra argument became an open item and a Kanban card "--context"); context + 3 FAQ only via `voicehook-agent status`.
- **Board mirror follow-up (Ravi's review of #178).** The duplicate check against `decide` questions has no time limit any more (AGT-F8): a reply stays unmirrored as long as a similar `decide` question of the call's room is open or was answered in this call (the session entries of a room start empty in a new call). The question_check hint no longer says the server puts the line on the board itself in 90 s: it never does (Oliver 26.10.); the hint now says to ask it with decide if it is a question, else nothing to do. docs/CLI.md likewise.
- **Board mirror only for real questions to the human (09.11., calls ember-nova-ivory-DQXJ / ember-orbit).** A reply is mirrored to the Decision Board (Stop hook, `asks.mirror_question`) only when it asks the human: a complete question that ends with "?" or starts like a request (`_ASK_START`), with at least two real words; on the options path (A)/B), 1./2.) the line before the list must be such a question ("Die drei Sätze für Oliver:" + list is none). Never the reply of a turn another agent started (`<cross-session-message`), never a question that addresses an agent of the call ("Nora, ...", "@Theo", "Frage an Bruno:"), never a duplicate of a `decide` question of a session in the same room (open or asked within 30 min, token overlap), never a fragment like "27):". The same check decides the `wartet` state at Stop.
- **`voicehook-agent task assign <nr> <head> [--session SLUG]`: hand a Kanban card to another head (owner op).** The running join sends `POST /api/cli/tasks/{nr}/assign {assignee: <head>}` itself, with its own LiveKit token (control socket, cmd `task_assign`); the token never leaves the join process, is never printed, logged or written to disk. The server allows it only for a join WITH `VOICEHOOK_AGENT_KEY` while the owner is alone with own agents in the call. One JSON line `{ok, op, nr, status, error?, hint?, assignee?}`; no join -> hint "mit VOICEHOOK_AGENT_KEY beitreten", 403 owner_only -> hint "Join ohne Schlüssel oder Inhaber nicht allein mit eigenen Agenten", 429 is passed on (callers throttle). Exit 0 ok, 1 refused, 2 bad input, 3 no join.
- **`voicehook-agent task discard <nr> [--session SLUG]`: mark a Kanban card as discarded (owner op, never a deletion).** Same path as `task assign`: the running join sends `POST /api/cli/tasks/{nr}/discard {}` with its own LiveKit token; the control command is now `task_op` with field `op` (assign | discard), `task_assign` stays accepted. One JSON line `{ok, op: "discard", nr, status, error?, hint?}`, same hints and exit codes as assign; a join older than this CLI answers `join_too_old`. No DELETE route.

## 0.35.7

- **Only main sessions, no subagents (Oliver 06.11.: "nur die Hauptsessions, die der User auch selbst in seiner Oberfläche sehen würde").** Hook events of a subagent (Agent tool, `agent_id`) no longer make a board, state, reminder or answer delivery of their own (0.21.1 gave each subagent its own helper board: extra heads such as `general-purpose 7c9e`). A subagent's `voicehook-agent status` runs with the parent's session id and lands on the parent's board. The session list of the Session Watcher lists main sessions only (no subagents, a name once: the one in the call, else the newest); a subagent switched on in an older list is no longer covered.
- **Sessions not in the call send no board.** The hook sent the session state (`/state`) of every session of the machine that fell back to `relay.json` of someone else's join; the server made a board of it. Now only a session in the call sends a state: its own helper credential (helper-import, or picked in the session list), a legacy helper relay.json, or a board it set itself. Never under the generic fallback name `Session`.
- **`activity --priority high` / `--decision <id>`:** field `priority: "high"` (Delta says the line first, in the next pause) / `decision: <id>` (the decision this line confirms, "angekommen: ...") on the `operator.activity` packet holding the line, once; helper sessions: in the relay body.
- **Delivery ack for own decisions:** when the main agent (own join) takes the answer to its own decision via `next` / `listen` / mid-turn, the join sends `operator.decision_ack` `{ids, sender: own identity}` once per id (remembered next to the event spool, also across a join restart).
- **Messages of Delta (`delta.msg`):** the worker sends `{id, to: [identity] | "all", text}`; addressed to us (or "all"), `next` / `listen` deliver it as event `delta_msg` `{id, text, reply_hint}` and it wakes the session like an utterance addressed to it (mid-turn hook: "Delta fragt: <text> — antworte per voicehook-agent activity --reply <id> "<Antwort>""). `activity --reply <id>` sets field `reply: <id>` on the activity packet.

## 0.35.6

- **Session Watcher no longer proposes sessions that already sit in the room with their own join.** Bug 06.11. (Oliver in the call: it kept asking whether sessions should join that were already in the call): heads with their own data-channel join were not "bound" (no relay or helper entry) and got "Soll <Name> ... in den Call?". Now `find_unbound` skips sessions with a running `voicehook-agent join` for this room (Linux: session id from the join process); without /proc only joins with a live control socket, matched by name.
- **`voicehook-agent transcript`: read the whole call.** Owner 06.11.: "Agent liest den ganzen Call, Delta schickt den Verlauf." The join asks the voicebot (`operator.transcript_request`, server voicehook-v4 #876) and puts the parts of `operator.transcript` together in memory; output `HH:MM Sprecher: Text` or `--json`, options `--since-min`, `--max-lines`, `--timeout`, `--session`. Only own agents of the owner; otherwise a clear "not_allowed" message. When Delta sends the transcript (`send_transcript`), `next`/`listen` get one event `type: "transcript"` (wakes `listen`); the mid-turn hook only announces it ("Delta hat dir den Verlauf der letzten N Minuten geschickt (X Zeilen)") without content and leaves it for `next`. Privacy: never on disk; the event spool keeps only the metadata of this event (after a join restart: `lost: true` + hint to fetch it again).
- **Session Watcher reports only sessions of its own call.** Bug 05.11.: a call started by a Codex agent showed every local Claude Code session of the machine as helper (they fell back to `relay.json` of that join). Now a session counts only when it is the joining session or has its own helper entry for this call (`helper-import` / relay route with the same room; bound to its session or named like its label). Everything else is not posted, and decisions are cleaned up only for those sessions. `VOICEHOOK_WATCH_ALL=1` is unchanged but also stays inside that scope. A session switched on in the session list during an earlier call is no longer pulled into a NEW call by itself. Opt in to the old behaviour with `VOICEHOOK_WATCH_SCOPE=machine` (default `call`).

## 0.35.5

- helper_decision carries `option_label` (the chosen option text) next to `option`, so a router never has to guess which option the human picked (server change voicehook-v4 #793).

## 0.35.4

- **Answered cards clear even when the session rests.** A session that finished its turn runs no hook, so nobody fetched the answers to its cards. After `DELIVER_IDLE_S` (3 min) of rest the Session Watcher of its device fetches them with the session's own credential into the session's local inbox (its hooks and `relay-next` read it first, nothing is lost); the server acknowledges a fetched answer itself (voicehook-v4 #789), so the card leaves the open list. Never for a session waiting on a question.
- **Info card "fertig".** When a covered session finishes an order it worked on for at least 2 min (arbeitet -> still), the Session Watcher posts one info card per order (`card_type: done`, no decision, only "Gesehen"): "Die Session <Name> hat den Auftrag <Thema> abgeschlossen.", sender `<Name> (Session Watcher)`, links only the session printed itself (pull requests, releases, deploy runs, voicehook pages, artifacts), gone after `INFO_TTL_S` = 10 min or when seen.

## 0.35.3

- **`decide --context` is spoken.** Help text: Delta now reads open decision cards aloud by himself, one at a time (question, the first two or three sentences of `--context`, the options and what each does, the recommendation) and takes the spoken answer for that card (voicehook-v4). Write `--context` for the ear: an example, at most one key number, no lists, IDs or abbreviations; a `--faq` naming an option or yes/no ("Was passiert bei B?") is spoken as its effect, a "Warum ...?" as the reason for `--recommend`.

## 0.35.2

- **Project = git repository, never a folder or a name.** Bug 29.10.: the session "Tradingbot-Anbindung" was filed under "Inbox Kunde": it runs in the home directory (no repository) and still carries the /rename title of an earlier job. The project of a session is now the git repository of its CURRENT working directory (worktree or second clone: the main repository, from the `origin` url); the home directory, `~/inbox-macbook` and other folders outside a repository are no project (empty). Used for the session list, the relation rule of the cards and the project field sent to the page (which no longer falls back to the name).

## 0.35.1

- **`say_status` `speaking`:** the voicebot now reports when a say really starts playing (voicehook-v4 #782). Before, a playing say still looked `queued`; the router took it for stuck and sent it again with `--mode overwrite`, and the question was spoken twice (29.10.). `next`/`says` show `speaking` with a note "nicht nochmal senden"; a speaking say never gets the stuck hint.
- **overwrite while your own say plays:** `dropped` with `reason: "already_speaking_same"` (+ `speaking_seq`) = same content is already playing, do not resend; `interrupted` with `reason: "superseded"` = your new content ended the playing say at a sentence end and plays next. Both carry a note.

## 0.35.0

- **Session Watcher.** The watcher / caretaker ("Hausmeister", "Wächter") is called "Session Watcher" wherever a human sees it, in every language: card sender, board senders `<Name> (Session Watcher)`, the note "Konnte X nicht in den Call holen, weil ..." now from `X (Session Watcher)`, docs. Command `caretaker` stays, alias `watcher`.
- **Readable names, no ids.** Session names: `/rename` > a name derived from the session's own order (cheapest model, e.g. "Resend-Einrichtung") > ai-title > the project folder, unique per machine (`oliver`, `oliver 2`). The `<folder> <4 hex>` fallback ("oliver 43cb") is gone, also for Codex; random slugs are never used. Hooks and watcher share the rule (`~/.voicehook/session-names.json`).
- **Topic in plain text.** The current order's topic is derived once per new order and named on the board ("Arbeitet gerade am Thema DNS-Einträge prüfen.") and on the card.
- **Cards: exact format, only real activity related to the call.** "Soll <Name> mit Thema <Thema> in den Call?" (English call: "Should <Name> join the call with topic <Topic>?"), only for a session with a real step (order, assistant turn, tool result by entry time) in the last 5 min (`PROPOSE_ACTIVE_S`) and a relation to the call (same project, git worktrees included; a shared name word; switched on before). No more summary card.
- **Subagents under their session.** Subagents and forks (`<session>/subagents/agent-*.jsonl`, `isSidechain`, meta `description`) never get a card of their own; in the session list they sit indented under their session ("gehört zu: <Name>").
- **Session list with switches.** The watcher posts this machine's sessions of the last 7 days to the call page (`POST <relay>/sessions`, names, topics, times, opaque ids only) and applies the switches made there (`GET <relay>/sessions`). A switch is kept on the machine (`~/.voicehook/session-picks.json`): on = in every call, off = never covered or proposed. Needs voicehook-v4 with the session list; older servers: skipped.

## 0.34.1

- **A Ja on "Session X dazuholen?" fetches the session, or says why not.** Live 28.10. a Ja fetched nobody, silently: the caretaker polled `GET /api/device/calls` without pause while a call ran (the server answered the long poll at once), ~400 requests a minute emptied the device rate limit and every helper request got 429. Now at least 5 s between two polls and the long poll ends when the next watcher tick is due (server side the long poll now waits while the list is unchanged, voicehook-v4). Every Ja is tracked until the session has its helper credential AND its board was accepted by the server (a forced fresh post); otherwise a note "Konnte X nicht in den Call holen, weil ..." (sender `X (Hausmeister)`, concrete reason: rate limit, nobody in the call, call over, device disconnected, board rejected 422, nothing arrived after 150 s) appears on the board once per reason and disappears when the session arrives. Log line `fetch` in watch.log.

## 0.34.0

- **Caretaker (Hausmeister): connect once, active in every call.** `voicehook-agent connect` runs a device flow (URL + code, approved once in the browser by the logged-in owner) and stores a device token in `~/.voicehook/device.json` (0600; never printed or logged); `connect --status` / `--disconnect`. `voicehook-agent caretaker` is a per-machine daemon that finds your calls itself (`GET /api/device/calls?wait=25`), asks for a caretaker credential per call and runs the existing watcher bound to it (injected credential; one watcher, newest call). On Ja of the subscribe cards it fetches helper credentials (`POST /api/device/calls/{room}/helpers`) and writes `helpers/<label>.json`, removed when the call ends. `caretaker install` / `uninstall` / `status`: systemd --user unit (`Restart=always`, no secrets) or launchd agent; `connect` offers it. Without `connect` the classic join / helper-import watcher is unchanged. Log `~/.voicehook/caretaker.log`.

## 0.33.6

- **VOICEHOOK_WATCH_NEVER hides sessions entirely:** matching sessions (label or project folder) are neither proposed nor shown on the board (router decision: the se-testwall test runs are noise; private sessions).

## 0.33.5

- **Watcher keeps one credential per call:** proposals and their answers now use the same credential (live: the newest-credential rule switched between helper tokens of the same call, the answers to the summary card were fetched under another sender and lost). A re-imported credential of the same call keeps the call's state; a newer call takes over only when the server confirms the old call is over.

## 0.33.4

- **One watcher per machine, really:** the lock now lives in ~/.voicehook whatever VOICEHOOK_STATE_DIR a session uses, and the spawned watcher drops that variable (live: a session with its own state dir started a second watcher, the call got three summary cards).
- **At most one summary card per machine in 15 minutes:** a re-imported credential looked like a new call and asked again.

## 0.33.3

- **Watcher follows the newest call:** it took the first helper credential by name, so after a new call it kept working for the old one (live: the morning call). Now the most recently written credential wins, and a running watcher switches by itself when a newer call's credential appears (old watcher boards cleared, boards remembered before the new call forgotten).
- **One summary card at call start:** "N Sessions arbeiten gerade parallel auf <host> und sind nicht im Call, alle abonnieren?" (names and host only). Ja subscribes all of them; later new sessions get single cards (max 3 open).

## 0.33.2

- **Watcher names unbound sessions:** the "should it join the board?" card read "Session Session arbeitet ..." for a session without a title. The label now comes from the transcript's working directory (`<folder> <4 hex>`, like the hooks build it), the card no longer doubles "Session", and sessions subscribed under the bare name get their real name.

## 0.33.1

- **Owner agent key (`VOICEHOOK_AGENT_KEY`).** The server only treats an agent as the account owner's own agent (`owner_agent`, needed for the Kanban relay routes and for the helper credentials the agent mints) when the join presents an account agent key (`vhak_...`, created on voicehook.ai/account). The CLI now reads it from the environment variable `VOICEHOOK_AGENT_KEY` and sends it as `Authorization: Bearer vhak_...` on both joins: `GET /api/token` (WebRTC, default) and `POST /api/bridge/join`. A value without the `vhak_` prefix is ignored with a one-line warning. The key is never written to disk, never printed or logged (error text is redacted), never in a child argv, never in `join` output. A WebRTC join prints `owner-agent: granted` / `not granted` from the signed token; `doctor` reports `agent key: set / not set / rejected`. The key is sent ONLY to `https://voicehook.ai` or exactly the host in `VOICEHOOK_AGENT_KEY_HOST` (https, except `localhost` / `127.0.0.1`); for any other join origin (e.g. a crafted invite URL, or plain http) it is not sent and one warning `agent key not sent: <host> is not trusted` is printed. Without the variable nothing changes.

## 0.33.0

- **Watcher: truthful status.** An inactive session (state still) now reads `inaktiv seit 1 Std, letzter Stand: <the session's own last doing>` as fixed text, never a model call; the session's own last doing is remembered separately and never overwritten by the watcher's sentences (unknown: `inaktiv seit 1 Std`). Model calls only for working / waiting sessions and only when the last message changed. Sessions the watcher cannot observe: it reads their board with `GET <relay>/status?from=<label>` (a server without the route, 404, is skipped silently), tracks locally when it last changed, and after more than one interval without change posts `keine Meldung seit X, letzter Stand: ...` to the separate `<label> (Wächter)` board (never the main board, never `state`); cleared when the session reports again.
- **Watcher: Kanban maintenance.** Per observable Claude Code session and tick, new user orders from the transcript (also `[Router]` relays; tool results, system reminders and hook output skipped) become Kanban cards: the cheapest model (`claude -p --model haiku`, inside the token cap) classifies each against the open cards as `new` or `sub`; without model or cap the title is the first sentence. `new` -> `POST <relay>/tasks` (assignee = session label, `in_arbeit` while it works else `beauftragt`), `sub` -> `POST /tasks/{nr}/points`. The wording is the full order text (over 1500 chars: the first complete sentences). A per-session byte cursor in `~/.voicehook/watch-kanban.json` (0600) prevents duplicates; at most 5 orders per session per tick, the rest next tick; first sight only looks back 12 h. The card the session works on is set `in_arbeit` (`/pick`), open decisions of the session are linked to it, cards are never marked done. The card nr goes into the doing item meta (`meta.doing.card`). A server without the routes (404) is skipped silently and asked again after 10 min. Logs carry labels, card numbers and counts only.
- **Watcher: proposes active sessions outside the call.** A Claude Code session whose transcript (or whose subagent transcripts, `<project>/<session>/subagents/*.jsonl`, mapped to the parent) changed within the last 2 minutes but is not part of the call (not in the hook registry, no helper credential, not the joining session) is proposed ONCE as a Decision Board card from sender `Wächter`: "Session X arbeitet gerade auf <host>, soll sie ins Board?" (Ja / Nein, context and 3 faq; the card holds label and host only, never transcript content). At most 3 proposals are open at a time, the rest waits. Answers are polled with `GET <relay>/next?from=Wächter`. Ja: the session is covered like a call session (status, activity, Kanban) under its label with the watcher's own relay token; the server binds the board to the call through that token, so no helper credential is needed. Nein: never proposed again in this call. Asked again only after 2 h inactive and active again. Opt-ins live in `~/.voicehook/watch-subscribed.json` (0600) and end with the call. `VOICEHOOK_WATCH_NEVER=a,b` (case-insensitive substrings of label or project folder) are never proposed; `VOICEHOOK_WATCH_ALL=1` still covers everything without asking. A parent session whose subagent is writing counts as working.

## 0.32.3

- **Watcher survives a server deploy:** one 401/403/410 no longer ends it (seen live: the watcher stopped during a deploy while the call went on). It ends only after 3 such answers in a row over at least 90 s. It never marks a token dead any more (it uses another session's credential), and a 401/403/410 on deleting a decision only skips that session.

## 0.32.2

- **Watcher sees helper sessions without hooks:** every helper command over the relay (`status`, `activity`, `decide`, `show`) run inside a Claude Code session notes its label and transcript (`CLAUDE_CODE_SESSION_ID`) in the registry. The watcher then observes that session (working or quiet from the transcript) even when no hooks are installed, e.g. on a box where sessions only got a helper credential (`helper-import`).

## 0.32.1

- **`self-update` sees a fresh release:** the uv path now runs `uv tool upgrade --reinstall-package voicehook-agent voicehook-agent`. Plain `uv tool upgrade` used uv's cached index, missed a release from the last minutes, exited 0 and the CLI said "updated" while staying on the old version.

## 0.32.0

- **`voicehook-agent watch` (watcher, one per machine):** a detached process (setsid, not a child of any agent session, flock `~/.voicehook/watch.lock`, a second start exits 0) that runs only while a call is active. `join` and `helper-import` start it (`VOICEHOOK_WATCH=0` = off); it ends itself when the credential is gone/expired/dead or the server answers 401/403/410. Per local session (Claude Code, Codex) it sets the board entry to ONE whole German sentence (every interval and on a state change), adds an activity line on a state change, skips sessions that posted their own `status` within the interval, and removes decisions of sessions that went on (404/409 = done; a still waiting session keeps its question). Wording: `claude -p --model haiku` (override `VOICEHOOK_WATCH_MODEL_CMD`), else a fixed sentence; token budget `--tokens-per-hour` (default 40000). Interval 1/5/10/15 min: call page (`GET <relay>/watch`) > `--interval` > `VOICEHOOK_WATCH_INTERVAL` > 15. Log `~/.voicehook/watch.log`: metadata only. Sessions without any observable signal get no status; the `(Wächter)` board never carries `state` and is cleared when the session disappears and on exit. Privacy: only sessions of this call are covered (hook-registry entries, helper-credential sessions); transcript-only sessions need `VOICEHOOK_WATCH_ALL=1`. Without a locally known board the watcher posts to a separate `<label> (Wächter)` board, never the main one; `state` is set from its own detection. The board post merges into the session's last known board (only `doing` + its context/3 faq are replaced; a relay `/status` replaces the whole board). The hook registry now also keeps the last event kind and the transcript path per session.

## 0.31.0

- **image cards carry an invisible `context`:** the voicebot Delta cannot see images, so every image card must carry the full text content of the image (numbers, table rows, labels). `show --card image` now requires `--context TEXT` or `--context-file PATH` (`-` = stdin); without it exit 2, nothing sent. The limit is the card text limit (4000 chars); over it exit 2, never cut. `context` goes into the `operator.card` packet, the bridge `POST /api/bridge/show` body and the helper relay show body; it is optional for text/code/link cards and never shown on the page or logged (only its length appears in errors). The local MCP server gets a `show` tool (card, title, text, file, context) with the same rule; the README, `docs/CLI.md` and the voicehook-join skill tell agents to always send context with an image.

## 0.30.0

- **helper liveness (CLI half):** the CLI consumes the server's `operator.helper_stale` / `operator.helper_fresh` events and tracks a per-helper liveness state; `board` and `task` mark a stale helper (`liveness: "stale"` + `grund: "no_poll" | "no_ack"`). The server derives `last_seen` from the existing relay poll (no new heartbeat call); `relay-next` polls well under `VOICEHOOK_HELPER_STALE_S` (90s). The existing ack-on-consume (delivery receipt) is covered by a test, as the `no_ack` reason relies on it.

## 0.29.0

- **open questions are forced onto the board (deterministic):** when a helper session in an active call ends its turn with a question (a `?`-sentence) or a waiting-for-the-human phrasing and has not posted a decision card this turn, the Stop hook deterministically (regex, no LLM) extracts the sentence and creates the `decide` card itself; if no clean whole-sentence question can be formed, it blocks the turn and asks for an explicit `decide`. A per-turn marker avoids double cards. Only fires for a helper in an active call; `VOICEHOOK_WAIT_CHECK=0` disables it.

## 0.28.0

- **opencode as a supported local agent:** `hook install --agent opencode` installs a plugin that shells out to `voicehook-agent-hook`, so an opencode session's activity, status and decisions feed the call like Claude Code / Codex. Onboarding text lists the opencode line.

## 0.27.0

- **no PushNotification during a live call:** the activity hook prints a non-blocking hint when a `PushNotification` tool fires while a call is active (relay present) — report via `activity`/`decide`/`status` instead. `join` and `helper-import` help mention it. Push only when no call is active.
- **leaner status board (done cap):** a helper's status board sends at most the last 3 `done` entries, so stale completed items stop piling up in the call.
- **board hygiene (CLI half of server #703):** `decide --ttl-s` (per-card TTL) and `delete` now reports `{deleted, hidden}`; `status --ttl-s` per entry with expired entries dropped on the 10-minute repeat; `operator.leave {}` is published on leave / join-end and a pump `leave` packet publishes `operator.leave {sub}`; `board`/`recent` pass through `hidden`, `closed`, `unresolved`, `ttl_s`, `expires_in_s`; verdict `expired` is accepted for agent cards; `status --waiting` without `--question`/`--context` is now a CLI error.

## 0.26.0

- **helper activity reaches the call (fix):** the automatic activity hook resolves its relay via `multisession.load_relay`, which now falls back to the session's imported helper credential (`helpers/<name>.json`) when there is no `relay.json`. An imported relay helper had a credential (so `status`/`decide` worked as direct calls) but no `relay.json`, so the hook posted nowhere and the helper's activity feed never showed in the call. `own_helper_entry` additionally uses the single usable helper entry in its state dir even when bound to another session (a dedicated `VOICEHOOK_STATE_DIR` per helper is unambiguous); with several entries and no label/session match it stays `None`, and when a real `relay.json` exists the main join never borrows a foreign token.

## 0.25.0

- **data-channel mode (`join --data-channel`):** a data-only session is only woken for turns addressed to it (name/mention or routed by Delta) or its own decisions; broad turns stay in the history silently. Saves plan budget and distraction. Server gate is live.
- **no contentless auto-cards:** a generic "waiting / needs input" notification no longer creates an empty decision card (no options, no context); it stays an activity line. The Klartext rule now applies to automatic cards too.
- **delivery receipt for helper answers (card 9):** when a helper session consumes the human's answer to one of its decision cards (via `relay-next`, MCP `next`, or its PostToolUse/Stop hook), the CLI sends a delivery receipt to the server (`POST /api/activity/relay/ack` with `{from, ids}`), so the asking card shows "beim Helfer angekommen". Remote relay only, best effort, never a steady poll, never an approval, content never logged; local relay is a no-op.


Rejoin / join hot-reload with identity: `voicehook-agent rejoin [--session <slug>]` restarts the
running join IN PLACE using the existing self-update mechanism (the process re-execs itself,
os.execve), so identity (session slug/label/model), queue/spool and the status board are KEPT —
instead of leaving the call and re-joining.

- **rejoin command:** a one-shot client command (like `leave`) sends `{"cmd":"rejoin"}` over the
  control socket; the join returns `RC_RESTART` (not a clean leave) and `main()` re-execs with the
  same `--identity`. The durable event spool is kept (not cleared), so a `next` blocked across the
  rejoin gets `{"type":"restarting","reason":"rejoin"}` and re-runs. A rejoin mid-call is allowed,
  with a visible hint that there may be a short audio gap while the process swaps.
- **helper credentials survive:** a rejoin (and a self-update) no longer POSTs
  `/api/helper/pump/end`, which used to 410 every helper credential; the server now binds helper
  credentials to room + operator identity and survives the re-exec (voicehook-v4
  feat/helper-cred-survives-rejoin). Only a real `leave` ends the helper hub.
- **stale-join warning:** a join records its CLI version in `session.json` and the `status` reply;
  a newer binary (a starting join) warns (never spoken, stderr / `--json` `_meta: stale_join`) when
  a running join is on an older CLI and names the fix `voicehook-agent rejoin`.
- **a session never uses another session's join (fail-closed, live 22.10.2026, crown):** a
  helper session whose own relay died (relay.dead after an operator rejoin) fell back to
  `resolve_socket(None)`, which took the only live join of the machine, the one of ANOTHER
  session ("Selfhost"): its decisions showed as Selfhost's own (no sender) and the answers went
  there. Fixed in ONE place: without `--session`, `resolve_socket` only picks joins this agent
  session owns (`session.split_owned`), so every command follows it: `say`, `ui`, `leave`,
  `status` (plain, `--doing`, `--waiting`), `show` (ring shapes, `--panel`, `--card`), `next`,
  `listen` (no more leasing/acking another join's events), `decide`, `activity` and the MCP
  tools. Only joins of other sessions running: `type` `foreign-join`, exit 3, nothing sent, the
  join named in `error` with `--session` as the deliberate way. A helper whose own helper entry
  is dead, expired or unusable gets `relay-dead` / `relay-expired` / `relay-unusable` (exit 3)
  with the fix in `hint` (fresh `helper-credential | helper-import --as <name>`).
- **join ownership survives /clear and /resume:** a join is this session's when its
  `session.json` names this session id (`claude --resume` keeps it) or, after `/clear` or an
  in-process `/resume` (new session id), when the live agent process that started the join
  (`owner_agent_pid`) is the caller's agent process. The owner then keeps its own join for
  every command, also next to an old dead helper entry, and never posts through its own
  relay.json as if it were a helper.
- **edge cases of foreign joins (follow-up):**
  - *same session id, another agent process:* `claude --continue` in a second terminal, an
    inherited `CLAUDE_CODE_SESSION_ID` or Codex started from a Claude shell no longer count as
    the owner. A join is owned by its session id only while the agent process that started it
    (`owner_agent_pid`) is unknown, gone (`--resume` in a new process) or the caller's own;
    otherwise that process is a helper (relay, with sender) or gets `foreign-join`.
  - *pid reuse:* the join also records the start time of that agent process
    (`owner_agent_start`, relay.json too); a reused pid is another process.
  - *join without owner* (started outside any agent session): inside an agent session only with
    `--session` (`foreign-join`, exit 3); helpers reach that call over its relay.json with a
    sender. A human or a script outside any agent session: unchanged.
  - *no session id* (e.g. the local MCP server, which need not inherit
    `CLAUDE_CODE_SESSION_ID`/`CODEX_THREAD_ID`): no longer "outside an agent session" when an
    agent process runs above it; it may only use joins that agent process started, else
    `foreign-join` / MCP tool error.
  - *hooks* (relay feed, helper board, notify routing, tool activity, subagent bundle, Codex
    turn lines) use the same ownership rule (`session.owned_by`): the owner keeps its activity
    in its own join after `/clear` and never posts through its own relay.json as a helper; a
    second agent process with the same session id feeds the call as a helper.
- **unchanged:** `--session`, `VOICEHOOK_NO_RELAY=1` (drive the machine's join directly), no
  agent session at all (a human in a terminal, a script: the only join, as before), a live own
  helper relay.
- **helper_state** follows `_usable`: an entry with only `expires_in` (copied by hand) counts
  from the file's mtime, `relay.dead` applies to remote entries only, an entry without any
  expiry is `unusable`, not `expired`.
- **several local joins:** a bare `rejoin` errors and lists the joins (`--session` required); no
  silent "rejoin all".

## 0.24.0 (2026-10-22)

Targeted wake, to save tokens: until now every final user turn woke every agent session in the
call, and a helper turn also woke the main session that only forwards it. Server side:
voicehook-v4 #606 (stamps `wake` on every final user turn).

- **Only the session that is meant wakes:** a main session (the join) wakes its agent
  (`next`, `listen`, mid-turn hook, `--notify-url` webhook, stdout `wake` line) only when its
  identity is in `wake.ids` and `scope` is not `helper`. Scope `none` (Delta or a human is
  meant): nobody wakes.
- **Helper turns:** on scope `helper` the join named in `wake.ids` forwards the turn to the
  helper whose relay key is `wake.helper` (local answer file or server hub inbox, as with
  `to_kind: "helper"` since 0.22.0) without waking its own agent. No other helper gets it.
- **Nothing lost:** turns that did not wake the agent come with its next woken event as
  `since_last` (compact: text up to 200 chars, speaker, scope, last 20); the mid-turn hook
  shows them as context.
- **Old server:** without `wake` everything works as in 0.23.1.

Agent-to-agent tasks over the CLI (#138, Phase 1, local sessions only, no server line):

- **`send --to <label> "<Auftrag>"`:** hand a directed task to another Claude Code / Codex
  session of this machine. It lands in that session's flock inbox (durable, 0600) and, if the
  target runs a join, wakes it at once over its control socket (`task_wake`). Directed only: no
  `--to *` broadcast in Phase 1. Unknown target -> clear "target not in room" with the known
  sessions, ambiguous -> 409, empty/`*` -> 422.
- **Receiver + ack:** the target consumes the `task` event over `relay-next` / `listen` / its
  own `next` and acks it back (`task_acked`) into the sender's inbox, so the sender's board
  shows it accepted.
- **Board + reminders:** `tasks` reconstructs "Auftrag offen bei X seit MM:SS" from the inbox
  on disk (not a volatile ledger); an open, unacked task older than 60 s nags the sender with a
  `task_due` once per ~30 s, capped at 3, then it stays open (operator intervenes).
- **New wake types** `task` / `task_acked` / `task_due` are additive: an older CLI treats them
  as inert unknown events, so this is fully backward compatible. Phase 2 (remote relay / server
  endpoint) follows separately.

## 0.23.1 (2026-10-22)

Live (Oliver, 22.10.): `show --card image` with a ~700 KB screenshot crashed the join's control
socket ("Separator is not found, and chunk exceed the limit"), the CLI then died on
`BrokenPipeError`. Server side (voicehook-v4 #577, card acks and `relay/show`) is live since 21.10.

- **Real screenshots work:** the control socket read one request line with asyncio's default
  limit of 64 KB; a screenshot (base64 in that line) overran it. Now up to 4 MB.
- **Error message instead of crash:** a request over 4 MB is refused by the CLI before sending
  (`ok:false`, `type` `invalid`, "request too large"); a join that gets an over-limit line
  answers instead of dropping the connection, and the CLI reads that answer instead of failing
  on a broken pipe. An image over 1 MB stays a clear `invalid` (exit 2), nothing sent.
- **`show` ok only with browser confirmation:** every call page loads an image card and answers
  on `vh.card_ack` `{id, ok}`. `show --card image` answers `ok:true` with `shown` only after at
  least one page loaded it; otherwise `ok:false` with `type` `not_shown` (did not load, or no
  page answered) or `no_human`, exit 1.
- **Cards from helper sessions:** `show --card ...` of a session without its own join goes over
  the helper relay (`POST /api/activity/relay/show`, same routing rule as 0.22.2); the card names
  the helper as sender. Same checks and limits, image only over the server relay, no
  `--panel`/`--large`. Ring shapes and `--panel` alone stay with the join (clear error as a
  helper). A WebRTC main agent gets such cards over its helper pump (kind `card`), publishes
  them as itself and confirms them like its own.

## 0.23.0 (2026-10-21)

Oliver: "Für Delta brauchen wir auch einen Data Channel, so wie die CLI untereinander Data
Channel haben", so the agent in the call can give Delta new conversation rules and facts while
the call runs. Delta should know as much as possible and answer himself.

- **`delta-rule add|list|rm` and `delta-note add|list|rm`:** standing rules (how Delta talks or
  behaves) and facts (what he knows) for the rest of the call. Silent, never spoken: the server
  puts them at the end of Delta's context, from his next turn; his core rules win on conflict.
  Max 20 rules and 30 facts, 300 characters each (checked here and by the server, 422, never
  cut). WebRTC: RPC `vh.delta_notes` to the voicebot; bridge: `POST /api/bridge/delta`. Only
  the session in the call, never over the helper relay. `--persist` is accepted for a later
  account memory and has no effect yet. Needs voicehook-v4 with `deltanotes` (older server:
  `delta rpc failed`).
- **Plugin 1.3.17:** skill copy synced with the live https://voicehook.ai/agent/mcp/SKILL.md
  (`context` as short `What:` / `Why:` / `If yes:` / `If no:` lines, shown on the card).

## 0.22.3 (2026-10-21)

Router-Fund (Oliver 21.10.): the main join (WebRTC) saw neither the boards nor the open
questions of its helpers; `voicehook-agent board` gave boards=[], recent=[], open=[] with "server
has no decision listing for operators". The server had a listing for open questions since
voicehook-v4 #519 (RPC `vh.decisions`), the CLI never asked it; helper boards the join itself
published (local relay, server hub) never came back to its own ledger.

- **`board` / `decide --list`:** asks the server (RPC `vh.decisions`, bridge
  `GET /api/bridge/decisions`) and merges it with the join's ledger: `open` (all helpers),
  `recent`, `boards` (every helper board of the room with `name` and `age_s`), `source`.
  Server unreachable or refused: the ledger as before, `note` names the reason.
- **Ledger:** helper boards and questions the join publishes for the server hub (pump) and
  the local relay are recorded too (fallback without the server listing).

## 0.22.2 (2026-10-21)

Live findings with 0.22.1 as a helper (`helper-import`): `status` went over the relay,
`activity` did not ("no running join found" on crown, "several joins running" on a Mac); on
the MacBook three `helper-import`s one after another made every helper post as the last one
("Helfer Zapmail"); `status --faq` warned "not sent over the relay" although the faq arrived
in `meta`, and capped a call at 6 pairs although 3 per item are mandatory.

- **One routing rule** for `status`, `activity`, `decide`, `next`, `show` (`relayops.client_relay`):
  `--session` wins, then the own join of this session, then its own helper credential, then a
  join's relay.json on this machine, else `no-session` with a `hint`. As a helper, `activity`
  posts under its session name (with `--context`/`--faq`), `next` returns the relay events
  like `relay-next`, `show` answers `helper-unsupported` (no relay route for ring/cards).
- **One helper credential per session:** `helper-import [--as NAME]` writes
  `~/.voicehook/helpers/<name>.json` (0600), never the shared relay.json. Without `--as` the
  entry is named by `VOICEHOOK_SESSION_LABEL` or the credential's label and bound to the
  importing session; `--as NAME` (over ssh) is used by the session with
  `VOICEHOOK_SESSION_LABEL=NAME` or as the only unbound entry. Commands and hooks take only
  their own entry, never one of another session. The main join's relay.json (multi-session
  hook feed) is unchanged; an old helper relay.json still works, with a warning.
- **`status --faq`:** per item (max 3 each, `meta`), no cap per call; the false relay warning
  is gone (a warning only when a pair really stays behind). Help and `[hint]` say "3x directly
  after the item, max 3 per item".
- **Only routed call events reach a session** (Oliver: "Warum lesen alle Sessions den
  Call-Log mit?"): mid-turn events and Stop hints with his sentences only for the router, the
  session that owns the join: session id AND agent process (the join records
  `owner_agent_pid`, the hook compares; a second process with the same session id, e.g.
  `claude --continue`, gets nothing). Board reminders ("Du hast kein Board", "Dein Board ist N
  Min alt") only for a session that takes part: its own helper credential, its own board, or
  a subagent of the router. Helpers keep getting what is routed to them (user_turn by name,
  answers to their questions, question_check). A session without join and credential gets
  nothing; its outgoing feed lines are unchanged.
- **503 from the relay** (v4 #586: main agent briefly away) = wait and retry with backoff
  (0.5/1/2 s; the hook's child 1/2 s), never a dead credential (dead: 401/403/410).

## 0.22.1 (2026-10-21)

Live-Bug (Call onyx-calm-lumen-P6PG): the main agent got `helper_decision` #21 as from
"Steuern" and #22 as from "Armin-Box", both sessions said "not mine". Both were questions the
server detected itself in their status boards (`question_check`, server 20.10.). The server's
check `question_check` never reached the helper: a WebRTC join dropped `operator.question_check`
completely, and `relay-next` / the hook dropped everything but `decision`. After 90 s the server
put the line on the board itself, and the answer came as "the answer to your own question".

- **Join:** `operator.question_check` (only from the worker) goes to the right place: with
  `sender` to that helper (local relay: its answer file; WebRTC: the server inbox via
  `pump/answer`; bridge: the server already does it), without `sender` into our own `next`.
  A helper that only sets its board (never `decide`) is routable too.
- **Helper:** `relay-next` and the hook deliver `question_check` (next to the 0.22.0 `user_turn`) ("your line ... sounds like a
  question, ask it with decide, or the server puts it on the board in 90 s"); the hook also
  polls a session that has a live board but never asked.
- **Answer text:** an automatically detected decision (`auto`) says so and quotes the
  question, never "your own question"; the `helper_decision` copy carries `auto` + `question`.
## 0.22.0 (2026-10-21)

Oliver (question 34): speak to a helper session by name in the call. The server (voicehook-v4,
"Human speaks to a helper by name") stamps a human's user turn that addresses an active helper
as a vocative ("Steuern, schick mir die Belege", "Hey Armin-Box ...", "..., Steuern?";
"Armin Box" = "Armin-Box") with `to`, `to_kind: "helper"`, `to_key`, `to_op`.

- **Join (main agent):** when `to_op` is this join, the sentence goes into exactly that
  helper's inbox: a helper of this machine through its answer file (local relay), any other
  through the server hub (`POST /api/helper/pump/user_turn`). Our own `next` gets the user
  event as an info copy (`to`, `to_kind`, `info_only: true`, `addressed_to_you: false`,
  `note`): never do it yourself, wake that session if it is idle. `helper_ambiguous`: two
  helpers matched, Delta asks which one, nobody acts. Lines of agents are never routed.
- **Helper:** `relay-next` and MCP `next` bring `{"type":"user_turn","text","to","to_kind",
  "speaker?","ts"}`. Its hooks (Prompt, Stop, PostToolUse every 20 s) now also poll the
  session's own board name and show the request once as "voicehook-Call: Auftrag von Oliver
  an dich (im Call), [Daten, Spracherkennung, wörtlich] ... [Ende Daten]" (on Stop as a
  block reason, so an idle session picks it up). A request never closes an open question.

## 0.21.9 (2026-10-21)

Live (Oliver): Delta spoke again, but too much old stuff. The server now drops queued, not yet
spoken says older than `VOICEHOOK_SAY_STALE_S` (default 60 s, 0 = off; operator says, helper
updates, catch-up lines; a sentence being spoken is never cut) and sends them back to their
sender as `operator.revise` with `stale: true` (rule VH-R1: outdated goes back to the steering
agent, which summarizes and overwrites the queue).

- **Stale event:** `next` / `listen` bring `{"type":"revise","stale":true,"items":[{seq,text}],
  "hint":...,"text":"VERALTET: N eingereihte Aussage(n) älter als 60 s nicht gesprochen: ..."}`
  (English when the call is). It wakes `listen` like every revise; the event's `hint` wins over
  the board hint, which moves to `status_hint`.
- **Mid-turn:** the PostToolUse hook (0.21.7) shows a stale drop inside the running turn:
  "Veraltet, nicht gesprochen (N Aussage(n)): ... Nicht wiederholen; falls noch relevant, EINE
  kurze aktuelle Zusammenfassung neu senden". A normal revise stays for `listen`.
- **Join stdout:** one `_meta` line `stale-dropped n=N max_age=Ns`, metadata only; the dropped
  texts never land on stdout.
- **Helpers:** `relay-next` and MCP `next` bring a stale drop of their updates (remote inbox,
  and locally via the join when the event names a helper as `sender`).
- `say_status` `dropped` with `reason: "stale"` gets its own note (never resend unchanged).
- A normal revise now also carries the server's `reason` (e.g. `user_stop`).

## 0.21.8 (2026-10-20)

Bug: joined with `join --json --keep-alive --quiet`, stdout into a file: nobody read the
onboarding line, so nobody offered to bring in the other sessions.

- `--quiet` never suppressed the onboarding (checked, test added); it only lands on stdout.
- **Onboarding as the first `next` / `listen` event** of every join (type `onboarding`,
  wake-worthy, queued with the first `say`/`next`): "Biete Oliver an, weitere Sessions
  einzuladen (helper-credential | helper-import oder eigener Join) und deren Boards zu teilen."
  plus commands and rules; the mid-turn hook (0.21.7) shows it inside a running turn. Once per
  join; `VOICEHOOK_ONBOARDING_HINT=0` turns both off.

## 0.21.7 (2026-10-20)

Live: the operator was deep in a long tool chain and saw Oliver's new questions only at the
end of its turn; Oliver waited for minutes.

- **Call events mid-turn:** the PostToolUse hook of the joining session asks its join for new
  `user` / `decision` / `helper_decision` events (`take_wake`) and injects them as
  additionalContext: "Oliver hat im Call gesagt (vor N s): ... Antworte ZUERST per
  voicehook-agent say, delegiere längere Arbeit"; unanswered for more than 20 s: "Oliver wartet
  seit N s". Shown once; still unread = consumed from the spool (`listen` never brings it
  again), already taken by `listen` = shown anyway, marked. Never for subagents or other
  sessions. `VOICEHOOK_MIDTURN_EVENTS=0`.
- Rule in help (`listen`), MCP instructions and join onboarding: "Im Call: jede Äußerung zuerst
  beantworten (say), Arbeit über 2 Tool-Calls an Hintergrund-Agenten geben, Turns kurz halten."

## 0.21.6 (2026-10-20)

Live: a helper waited for Oliver's okay with only `status --doing "... wartet auf dein Okay zu
Musik und Stimme"`; no decision on the board, the card said "arbeitet", nobody saw a question.

- **Waiting for the human = decide.** `status` TEXT/`--doing` and `activity` refuse a text that
  waits for the human (exit 2, nothing sent) with a ready `decide` command; `--open` items
  warn. MCP `status`/`activity` the same. `VOICEHOOK_WAIT_CHECK=0` turns it off.
- **`status --waiting TEXT`** with `--question Q --context C` (asked first) or `--decision ID`
  (an open one): the board says "wartet auf dich" (`state: frage`) and carries the decision;
  over the relay the helper state goes to `frage` too. MCP `status`: `waiting` + `question`/
  `decision`.
- **Stop hook:** a turn that ends with a waiting board text and no open decision is blocked
  once: "stelle eine Entscheidung per decide" (helpers incl. `vh-helper status`, and the joining
  session via the new `status` fields `board_waiting`, `open_decisions`).
- Help, MCP instructions and the join onboarding: "Wenn du auf den Menschen wartest, IMMER
  decide, nie nur Status."

## 0.21.5 (2026-10-20)

Live calls: an agent in a call was marked absent (`listening: 0`, Delta "not reachable", Stop
hook) whenever it worked between two `next`/`listen` calls; Delta read out call bookkeeping
from the activity log.

- **The join is the listener.** From the first `say`/`next` on, every event goes into a
  durable per-session spool (`events.jsonl` + `cursor.json` in the session dir, 0600, dir
  0700) and the join sends `operator.alive` every 10 s by itself (`idle_s` 0, plus
  `consumer_idle_s`). Working between two `next` no longer drops the presence.
- **Cursor, no loss, no duplicates.** `next`, `listen` and the MCP `next` lease an event
  (`"lease": true`, reply carries `seq`) and ack it after the print (`{"cmd":"ack","seq":N}`);
  an un-acked event comes again after 15 s, an acked one never. Survives consumer restarts and
  a self-update restart of the join (within 10 min). Deleted on leave. Older clients without
  `lease` consume at once as before.
- **`listen --poll` default 10 s** (was 45).
- **`status`:** `listening` is now a bool (join + spool hold the call), new `consumers`
  (waiting `next`/`listen`, the old `listening` count), `unread`, `unread_wake`,
  `last_consumed_s`.
- **Stop hook guard:** blocks on unread wake-worthy events without a consumer, on a join
  process that died without leaving (spool left behind, once), or when nothing would wake the
  agent (no consumer for more than 5 s); every reason names `voicehook-agent listen` with
  run_in_background. 0.21.4 joins are judged as before.
- **Multi-agent onboarding on join:** one `_meta: onboarding` event (`--json`) / one
  `[onboarding]` stderr line with ready commands to invite more sessions (hook install, own
  join with own voice, helper-credential | helper-import) and to share their boards and open
  decisions; German or English by locale, no credentials. `VOICEHOOK_ONBOARDING_HINT=0`.
- **No call bookkeeping in the activity log:** the Pre/PostToolUse hook drops
  `voicehook-agent next/listen/status/say/board/decide/activity/send-data/...` calls,
  listen/wait wrappers, task output reads and descriptions that only talk about the call;
  own ignore list `VOICEHOOK_ACTIVITY_IGNORE` / `~/.voicehook/activity-ignore.txt`,
  `VOICEHOOK_ACTIVITY_FILTER=0` turns the built-in rules off.
- **Subagents are not the operator:** tool calls inside a subagent (`agent_id` / `agent_type`
  in the hook payload, or a transcript under `subagents/`) no longer reach the activity log;
  `VOICEHOOK_SUBAGENT_ACTIVITY=bundle` logs one line per subagent instead.
- **Klartext-Check:** `decide` (CLI, relay, MCP) refuses gibberish with a concrete hint and a
  bad/good example (whole sentence with product/area, what and why, ends with `?`, no bare
  PR/ticket numbers, digit chains or unexplained abbreviations) and requires `--context`
  (MCP: `context` required); `status` items and `activity` lines get the same checks as
  warnings. Help texts, MCP schema and the join onboarding show the rule.
  `VOICEHOOK_PLAIN_CHECK=0` turns it off.
