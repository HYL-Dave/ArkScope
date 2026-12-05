# ArkScope

> **Local-first financial research workbench** — a self-hosted desktop environment
> combining OpenAI and Anthropic research workflows with local financial data
> (news, Seeking Alpha, macro, prices, fundamentals, portfolios, and options).
>
> Renamed from **MindfulRL-Intraday** on 2026-05-31. The lowercase `mindfulrl`
> retained by browser extension identifiers is intentional.

## Overview

ArkScope is a local-first financial research workbench. The Electron shell runs a
React interface and starts a local FastAPI sidecar on an ephemeral loopback port.
Primary app state, job history, and collected data are stored in local SQLite files
under `data/`; the app does not require an external database server.

The current GUI contains Home, Watchlist, Universe, News, AI Research, Holdings,
System, and Settings. AI Research owns persisted threads and model runs; Settings
owns provider configuration, model credentials and routing, collection schedules,
storage status, and investor-profile calibration. Recent backend stabilization
includes unified macro-calendar scheduling, strict task route authority, shared
execution locks across data providers, and enhanced SA extension health diagnostics.

Unattended operation, collection-failure delivery and external read/analysis
access remain planned capabilities. New research-notebook and token-monitoring
products are not planned; existing AI Research, card translation and account-usage
display remain. See the [delivery design](docs/superpowers/specs/2026-09-22-retention-service-and-external-tools-design.md)
for the proposed boundaries and remaining work, not shipped behavior.

Canonical project information:

- **Current context and authority order** → `docs/design/CURRENT_PROJECT_CONTEXT.md`
- **Product contract** → `docs/design/ARKSCOPE_WORKBENCH_PRODUCT_SPEC.md`
- **Architecture and storage contract** → `docs/design/LOCAL_FIRST_RESEARCH_WORKBENCH_SPEC.md`
- **Current priorities and decision log** → `docs/design/PROJECT_PRIORITY_MAP.md`
- **Data acquisition, update triggers, freshness, and retention** → [Data Acquisition And Updates](DATA_ACQUISITION_AND_UPDATES.md)
- **Design-document status index** → `docs/design/README.md`

## Run locally

```bash
# one-time setup
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
npm install

# daily use: build the web UI, then launch Electron and its FastAPI sidecar
npm start
```

Use `npm run dev:desktop` instead when editing the renderer with Vite. If
enabling the repository hooks on a fresh clone, first check
`git config --get core.hooksPath`. Only set it to `.githooks` if no hook path
is already configured; an existing checkout may have its own push safeguards.

Configure credentials, provider settings, and schedules from Settings. The private
`config/.env` file remains an optional operator/import surface, not the default app
configuration authority.

Personal YAML settings live in `~/.config/arkscope/profiles/default/`, outside
the checkout. All checkouts running this version under the same account and home
share that profile unless you set `ARKSCOPE_PROFILE_DIR` to another absolute
directory. A fresh installation reads `config/user_profile.defaults.yaml`
until the first save. To move a profile, keep both `user_profile.yaml` and any
`user_profile.local.yaml` together. This does not transfer the profile database
or credentials.

Browser development uses two terminals:

```bash
python -m src.api  # FastAPI sidecar on 127.0.0.1:8420
npm run dev:web    # Vite dev server on 127.0.0.1:8430
```

## Operator checks and collection

Routine schedules and manual runs belong in Settings. `src.daily_update` remains a
thin operator wrapper over the same scheduler services:

```bash
python -m src.daily_update --status
python -m src.daily_update --all --scope active-universe --dry-run
python -m src.daily_update --all --scope active-universe  # provider calls + local writes
```

The wrapper requires an explicit ticker scope. Its `--all` flag covers the Massive,
Finnhub, and IBKR news sources plus IBKR prices. Macro schedules are managed
separately by the app; SEC filings are not a scheduled source.

### Seeking Alpha browser collector (optional)

The browser extension captures Alpha Picks, articles, comments, and Market News
through a Native Messaging host into `data/sa_capture.db`. It requires a compatible
Seeking Alpha subscription and a signed-in browser session.

**Why is there no Firefox folder on GitHub?** Both browsers use the source in
[`extensions/sa_alpha_picks/`](extensions/sa_alpha_picks/). Chrome loads that
directory directly. Firefox uses the same scripts and its own manifest template;
its loadable `build/firefox/` directory is generated locally and is not tracked.
Cloning gives you everything needed to build the extension, but does not install it.

| On Linux | What to do |
| --- | --- |
| Before first install | Quit ArkScope Desktop and reopen it after the installer finishes, or restart it if it stayed open: the installer clears the App connection used by audit receipts and advanced Market News recovery, but local capture can still save. |
| First Firefox install | Clone to a directory you will keep. From its root, with the [project Python environment](#run-locally) active, run `bash extensions/sa_alpha_picks/install_firefox.sh`. In `about:debugging#/runtime/this-firefox`, choose **Load Temporary Add-on...** and select **`extensions/sa_alpha_picks/build/firefox/manifest.json`**. [First-time setup and activation](extensions/sa_alpha_picks/FIREFOX.md#first-install-from-a-clone). |
| Firefox already set up | For extension changes, [rebuild from the original checkout and press Reload](extensions/sa_alpha_picks/FIREFOX.md#update-an-existing-installation). Do not run the installer from a second clone: it would point the [native host](src/sa_native_host.py) at that copy. |
| Chrome | Load `extensions/sa_alpha_picks/` as an unpacked extension in developer mode, then run `bash extensions/sa_alpha_picks/install.sh` from the repo root and enter the extension ID shown in `chrome://extensions`. No Firefox build is needed. |

Use the [SA collection guide](SA_COLLECTION_GUIDE.md) for routine collection,
watchlist financial updates, result states and where to inspect article links.
The [Traditional Chinese step-by-step guide](SA_COLLECTION_GUIDE.zh-Hant.md)
separates everyday sync, body repair, watchlist financials and stopped-task recovery.
The [data acquisition policy](DATA_ACQUISITION_AND_UPDATES.md) records freshness,
source selection and the limits of currently implemented capabilities.

## Project layout

See the [source map](PROJECT_STRUCTURE.md) for runtime entry points and
module ownership. Start with the [current project context](docs/design/CURRENT_PROJECT_CONTEXT.md)
for product decisions; the [plans and specs index](docs/maintenance/PLANS_AND_SPECS.md)
distinguishes retained contracts from completed or deferred work.

The checkout contains code, documentation and test fixtures. It does not ship
the operator's collected databases, private profiles or provider credentials.
See the [publication policy](docs/PUBLICATION_REVIEW.md) before sharing data.

## Verification hygiene

Raw verification output and local agent reports stay outside tracked source.
Reusable test helpers live under `tests/`; reviewed inputs live under
`tests/fixtures/`. The pre-commit hook and repository workflow reject files in
the retired evidence tree, `.superpowers/`, and `data/verification/`.

```bash
python3 tests/repository_hygiene.py --all-tracked
# Isolated offline regression; FORMAL_DATA points at the live data directory.
ARKSCOPE_VERIFICATION_WORK="$PWD/data/verification/regression" \
ARKSCOPE_FORMAL_DATA="${FORMAL_DATA:?Set FORMAL_DATA to the live data directory}" \
python tests/offline_runner.py -q tests
```

Set `FORMAL_DATA` to the absolute live-data path before running the offline
entrypoint from an isolated worktree. It blocks that database boundary and
external Python networking, and enables the installed browser acceptance gates.
It does not grant permission to run live canaries. See the
[publication policy](docs/PUBLICATION_REVIEW.md) for the historical-data boundary.

## License

Unless otherwise noted, project-authored source code and documentation are
licensed under the [Apache License, Version 2.0](LICENSE). Third-party
components, assets, and data remain subject to their respective licenses and
terms.
