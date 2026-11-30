# Provider update available

Extend [In-app provider updates](../specs/server-and-machine-operations.md#in-app-provider-updates)
from "Update hides in the ⋯ menu" to "RCP says when a newer CLI is out".

## Problem

RCP updates provider CLIs by itself only for backend-home installs, and only in team
spaces. Rows on remote machines and in personal spaces are never told their CLI is stale.
The member has to remember ⋯ → Update.

## Behavior

1. **Latest versions.** A daily pass fetches each provider's newest published version
   and keeps the answers in memory. It runs in every space kind, but only when this
   process owns the canonical data directory, and never when `RCP_UPDATE_CHECK=off`.
   - A failed fetch keeps that provider's last good value and logs one info line per
     failure.
   - A provider with no value gets no tag.
2. **Row tag.** The machine card's `ProviderReadiness.update_available` holds the newer
   version, or null. It is non-null when all of these hold:
   - Both the installed `version` and the latest contain an `X.Y.Z`, and the installed
     one is lower. Only the first `X.Y.Z` in each string counts, and pre-release suffixes
     are ignored.
   - No update is running on the row.
   - The row's last successful Update did not leave the version unchanged. When
     `updated_from` equals `version`, the CLI's own updater found nothing newer for its
     channel, as with Claude on `stable`. That row stays untagged until the next Update
     or a restart.
   - On the backend machine, the row's `binary_path` lies inside the backend account
     home, because Update refuses anything else there.
   - RCP is not keeping the row current by itself.
     - `auto_updated` holds for a team space's backend-machine rows whose `binary_path`
       lies inside the backend account home.
     - Such a row is tagged only once this latest version has been known for longer than
       `PROVIDER_AUTO_UPDATE_INTERVAL_SECONDS`. By then the daily pass has had its
       chance, so a tag means it was blocked, by busy turns or a failure.

   Otherwise a warning does not affect the tag. A failed or refused Update leaves both
   the tag and the dot, because the CLI is still stale.

   A remote home is unknown before an attempt. A remote row outside its account home is
   therefore tagged, and its Update is refused with the reason in the hover. The tag and
   the dot stay until someone points the row at a home install or updates the CLI by
   hand. This is accepted: it is true that the CLI is stale.

   Neither the daily pass nor Update changes.
3. **Row button.** A tagged row's status pill becomes an `Update to <latest>` button.
   Hover shows `Installed <version>`. A click runs the same start sequence as ⋯ →
   Update. The pill's precedence, highest first:
   1. Updating
   2. Update failed, from this page's start attempt
   3. Unsaved
   4. Path problems: unreachable, unusable, missing
   5. Update to `<latest>`
   6. Update failed, from the server's `update_warning`
   7. Updated, Up to date, Ready, Not recorded

   When a tagged row also has a warning, the button's hover shows the installed version
   and the warning.
4. **Space dot.** The space landing's Settings gear carries a small red dot while any
   machine card row has `update_available`.
   - The landing reads the existing `GET /api/space/machines` when it mounts and when
     it refreshes. Space Settings replaces the landing while open, so closing Settings
     remounts the landing and re-reads the list.
   - The dot clears only when no tagged row is left. Opening Settings does not clear it.
   - Rows come from cached readiness. A machine nobody has probed since the backend
     started cannot light the dot until a card or launch probes it. This lag is
     accepted.

Look, from the mockups approved on 2026-11-29:
- **Button.** It is a `<button class="provider-path-state available">` in the pill's own
  grid cell, with the pill's size and uppercase type. It uses the pending pill's colors
  (`--cobalt-soft` background, `--cobalt` border mixed at 45%, `--cobalt-dark` text) and a
  hover tint. Updating then keeps the same color family.
- **Dot.** The gear gets `has-update`: an 8px `--red` circle, 5px in from the top-right
  corner, with a 2px ring in the landing's paper color. It looks the same at 390px.

## Sources

Each provider profile declares `ProviderNativeUpdate.latest`, a
`ProviderLatestSource(url, shape)`. The shape is either `github_release`, which reads
the JSON `tag_name`, or `text`, which reads the body. In both shapes the version is the
first `X.Y.Z` in that text. Each source is the one the provider's own updater reads.
All were probed on 2026-11-29.

| Provider | URL | Shape | Sample |
|---|---|---|---|
| codex | `https://api.github.com/repos/openai/codex/releases/latest` | github_release | `rust-v0.172.0` |
| claude | `https://downloads.claude.ai/claude-code-releases/latest` | text | `2.1.332` |
| opencode | `https://api.github.com/repos/anomalyco/opencode/releases/latest` | github_release | `v1.19.6` |
| agy | `https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/` | text | `… Stable Version: 1.5.20. …` |

Installed `--version` samples: codex `codex-cli 0.172.0`, claude `2.1.330 (Claude Code)`,
agy `1.5.18`, opencode `1.18.30`.

## Mechanism

- **`src/rcp/provider_latest.py`** owns `ProviderLatest`. It holds a lock-guarded map
  from provider to version string, plus `refresh(stop)`, which fetches every source.
  `refresh` returns at once when `RCP_UPDATE_CHECK=off`.
  `app.py` builds one instance and adds `refresh` to the existing daily-pass list in
  `schedule_provider_session_sweeps`. That list already runs passes at startup, then
  every `PROVIDER_LATEST_CHECK_INTERVAL_SECONDS` (86400), with stop and shutdown
  handled. The instance goes on `app.state` for the machines route.
- **Fetching.** `release_check._metadata` is generalized into one bounded reader. It
  takes the URL, the allowed redirect hosts, the request headers, and a byte cap, and
  returns the body bytes. Each caller parses JSON itself.
  - Failure text names the source host. `_failure_reason` takes the host.
  - The release check passes its GitHub hosts and headers, unchanged.
  - Provider sources allow no redirects, because none redirected when probed.
  - Provider sources send `User-Agent: rcp-provider-latest` and
    `Accept-Encoding: identity`. GitHub sources also send the release check's GitHub
    `Accept` header.
  - New limits: `PROVIDER_LATEST_MAX_BYTES = 1_048_576` (the codex release JSON is
    about 400 KB) and `PROVIDER_LATEST_DEADLINE_SECONDS = 10`.
- **Versions.** `release_check` exposes `first_version(text)`, a search with its
  existing `_VERSION`, and `version_numbers` (today's `_numbers`). Every source and
  install yields exactly three parts, so the comparison needs no padding.
- **Auto-update rule.** It becomes one predicate in `provider_auto_update.py`:
  `auto_updated(space_kind, machine_id, binary_path, home)`.
  - `auto_update_providers` calls it with the binary it already picks
    (`provider_binary` or discovery) to choose what it updates.
  - `_machine_view` calls it with the row's `binary_path` for the tag rule.
  - The warning is not an input, so a failed row is still retried every day.
- **Interface.** `ProviderLatest.snapshot()` returns a fresh
  `dict[ProviderId, LatestVersion]`, where each `LatestVersion(version, first_seen)` is
  frozen. The dict is empty before the first success, or when `RCP_UPDATE_CHECK=off`.
  `refresh(stop)` runs in the pass's worker thread. It drives the async reader through
  `asyncio.run`, as `ReleaseCheck` does, one source after another, and stops between
  sources when `stop` is set.
- **First seen.** `ProviderLatest` keeps the time each latest version was first seen.
  A new version resets that time. The time lives in memory, so a restart resets it,
  which delays auto-updated rows' tags by at most one interval.
- **Tag placement.** `_machine_view` in `api/space_machines.py` takes a `latest`
  mapping and fills `update_available` after `cached_readiness` returns.
  - The list route and `_one_machine_view` for PATCH, compute check and resolve pass
    `request.app.state.provider_latest.snapshot()`, so returned cards keep the tag.
  - Create has no launcher today, so it returns no readiness and no tag.
  - The launcher does not change, apart from the new field.
  - The space kind comes from the store, and `home` is the backend account's home.

## Alternatives considered

- **Ask each CLI for its newest version.** Only some CLIs can report it, it costs a
  provider process per machine, and it can hit the network with credentials. Rejected.
- **npm or Homebrew registries.** These are not the channel the native updaters install
  from, so they can lead or lag what Update will actually install. Rejected.
- **Tag only, no dot.** The user asked for something that catches attention without
  being loud on the space page.
- **Tag every row, including auto-updated ones.** This is simpler, but it shows a tag
  the backend clears by itself within a day, which is noise. Rejected.
- **Put the flag on `UpdateNotice`.** That model belongs to RCP's own release check,
  and it is frozen and strict. Rejected in favor of the machine list the landing can
  already read.

## Risks

- **agy's source is a status line, not an API.** If its text changes, agy gets no tag.
- **Claude members on the `stable` channel** see a tag until their first Update. That
  Update leaves the version unchanged, which clears the tag (see the row tag rule
  above).
- **A backend with no outbound network** never gets latest versions, and so shows no
  tags.
- **Four outbound hosts are new.** `RCP_UPDATE_CHECK=off` stops all of them.
- **GitHub limits unauthenticated calls to 60 per hour.** This feature adds two per day.
- **A broken source shows as a missing tag.** The info log line names the host.

## Files

- **Python:**
  - `src/rcp/provider_latest.py` (new)
  - `src/rcp/release_check.py`
  - `src/rcp/limits.py`
  - `src/rcp/providers/base.py`
  - the four `src/rcp/providers/*/profile.py` files
  - `src/rcp/runs/provider_auto_update.py`
  - `src/rcp/api/space_machines.py`
  - `src/rcp/api/app.py`
  - `src/rcp/agents/launcher.py`, for the field only
- **Web:**
  - `web/src/core/types.ts`
  - `web/src/projects/providerPaths.ts`. The `Update to` state is chosen in
    `ProviderPathRow` from `update_available`, not inside `providerPathPresentation`.
    So `ProjectSettings.tsx`, which shares that function and has no Update control,
    keeps today's labels.
  - `web/src/projects/MachineCard.tsx`
  - `web/src/projects/ProjectLanding.tsx`
  - `web/src/styles/10-settings.css`
  - `web/src/styles/02-landing.css`
- **Spec:** the rules above move into `server-and-machine-operations.md` under In-app
  provider updates. This file is deleted before merge.

## Phases

Each phase leaves the build green.

1. Generalize the reader, add the sources, `ProviderLatest`, the limits, and the daily
   pass. Unit tests.
2. Add `auto_updated`, the first-seen rule, the field, and `_machine_view` filling it
   on every route. Route tests.
3. Add the row pill button and its precedence. Browser test.
4. Add the landing dot. Browser test.
5. Move the rules into the spec, delete this file, and run the live check.

## Checks

- **Python:**
  - Each source parses its recorded body.
  - A failed fetch keeps the last good value.
  - A string with no `X.Y.Z` gets no tag.
  - An updating row gets no tag.
  - A team backend-home row gets no tag, unless it has `update_warning`.
  - A tagged row keeps its tag after a refused Update.
  - A personal-space backend-home row gets a tag.
  - `RCP_UPDATE_CHECK=off` makes no fetch.
  - An installed version above the latest gets no tag.
  - The daily pass still skips out-of-home binaries, and retries a row with a warning.
  - An auto-updated row behind a latest version seen less than an interval ago gets no
    tag. After the interval, it gets the tag.
  - An Update that leaves the version unchanged clears the tag.
  - Cards returned by PATCH and resolve keep the tag.
- **Web browser test, at 1440px and 390px:**
  - The pill becomes a button.
  - A click starts Update.
  - Updating still outranks the button.
  - The gear dot follows the machine list.
- **Before merge:** a live `refresh` against the four real sources.
