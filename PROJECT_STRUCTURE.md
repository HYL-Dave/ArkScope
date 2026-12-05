# ArkScope source map

For installation and commands, see the [README](README.md). For current scope
and unfinished work, see the [project context](docs/design/CURRENT_PROJECT_CONTEXT.md)
and [priority map](docs/design/PROJECT_PRIORITY_MAP.md).

| Start here | Responsibility |
| --- | --- |
| [Desktop shell](apps/arkscope-desktop/) and [web app](apps/arkscope-web/) | Electron starts the local API and hosts the React interface. |
| [API entry point](src/api/__main__.py), [routes](src/api/routes/) and [service](src/service/) | HTTP endpoints, job execution and scheduling. The [daily update CLI](src/daily_update.py) also calls the scheduler. |
| [Agents](src/agents/), [research tools](src/tools/) and [provider clients](data_sources/) | Model runtimes call tools; tools obtain local records or call source-specific adapters. Check the tool's implementation before assuming it can fetch missing data. |
| [SEC research](src/sec_research/), [fundamentals](src/fundamentals/) and [listing checks and the investigation archive](src/lifecycle_investigation/) | Manual provider checks and read-only historical results; no dedicated model investigator. Some ownership is still in top-level `src/*.py` modules; the directory alone is not a dependency graph. |
| [SA collector](extensions/sa_alpha_picks/), [Python native host](src/sa_native_host.py) and [SA domain](src/sa/) | Chrome and Firefox share capture scripts. A shell launcher starts the host, which coordinates capture and persistence. Firefox's generated load directory is not tracked. |
| [Profile path resolution](src/profile_paths.py) | Resolve personal settings outside the checkout. The tracked `config/user_profile.defaults.yaml` is the neutral fallback. Collected databases and logs in `data/` are local, not fixtures. |
| [Tests](tests/) and [fixtures](tests/fixtures/) | Source-controlled regressions and reviewed inputs. They are distinct from local operator data and generated verification output. |

Start a documentation search in [design](docs/design/README.md) or the
[plans and specs index](docs/maintenance/PLANS_AND_SPECS.md). A plan may still
own an unverified condition even when its code shipped. Historical commit IDs
in these records may predate the public Git root.
