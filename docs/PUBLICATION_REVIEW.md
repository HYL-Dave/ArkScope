# Publication Review Policy

ArkScope's design docs are being **unlocked from git-crypt and made public** (the
repo is open-source). This file is the policy for keeping them publishable. The
goal is **honest, clean public docs** — not hiding work.

> Most docs are NOT sensitive. The concern is rarely "this can't be open-sourced";
> it's "this idea isn't proven yet" or "this approach was abandoned." So the rules
> below are mostly about **labeling maturity** and **pruning dead approaches**,
> with a small **secrets/PII hygiene** floor.

---

## 1. Secrets & PII hygiene (hard floor — never publish)
- **No secrets.** No API keys, tokens, passwords, or connection strings with
  embedded credentials. Use generic environment-variable names only; real values
  live in `config/.env` (gitignored).
- **No internal infra.** Generalize internal IPs and hosts as
  `<internal-host>:<port>`. Generic public port conventions are fine.
- **No personal absolute paths.** `~/…` for runnable snippets; `<repo-root>` /
  `<workspace>` / `<data-root>` for layout references — keep the meaningful suffix
  so "where things live" still reads.
- **No personal identifiers** (OS username, personal email, real name).
- Intentional public identifiers are fine to keep: the native-messaging host id
  `com.mindfulrl.sa_alpha_picks`, addon id `sa-alpha-picks@mindfulrl.local`, and
  the local dev port `8420`.
- Paid-provider pricing must carry a `verified_at:` date (prices go stale).

## 2. Maturity labeling (the real point)
A public design doc may describe an **unproven** idea — that's fine, **as long as
it's labeled as such and not overclaimed**.
- Every design doc should carry a status (see **`docs/design/README.md`** — the
  index/status map): CANON / ACTIVE / SHIPPED / DECISION / DEFERRED / PAUSED / MERGE.
- Do **not** present a sketch or hypothesis as a shipped, validated feature. If a
  scoring/signal/strategy idea hasn't been shown to work out-of-sample, say so
  ("proposed", "unvalidated", "deferred") rather than implying it's proven.
- When the underlying code is open-sourced, the features it contains are public
  anyway — so the matching design doc being public is consistent. The honesty bar
  is *accuracy about maturity*, not concealment.

## 3. Prune abandoned approaches
- Remove HOW-docs for approaches no longer used (even if once implemented) rather
  than leaving them to read as current. Provenance worth keeping goes to
  `docs/history/` (small WHAT/WHY records) or is recoverable via git.
- Superseded process journals (audits, consolidation logs) fold into the canonical
  doc or history; they are not standalone authority.

## 4. Retired evaluations and historical encryption

On 2026-11-13 the user retired `DATA_SOURCES_EVALUATION.md`,
`IBKR_INVESTOR_DATA_VALUE.md`, and `PAID_SUBSCRIPTION_EVALUATION.md` under
`data_sources/`, including the subscription report's `.tex` copy. They were
removed, not unlocked into public plaintext. Only the short
[reassessment questions](history/DATA_SUBSCRIPTION_REASSESSMENT.md) remain; old
prices, rankings and purchasing conclusions are not current authority.

No existing tracked document now uses git-crypt. The reserved `docs/strategy/**`
rule remains; new private material still needs individual publication review.
Historical encrypted blobs and their decryption capability are not removed by
retiring current documents. Do not publish keys, remove historical key access,
or rewrite history as part of this documentation change.

Design and feature docs were separately unlocked in 2026-06 after sanitization.
Any future publication must still satisfy sections 1 and 2; do not use blanket
renormalization to bypass a per-file review.

## 5. Known incidents

- A historical development credential was once tracked in plaintext and must be
  treated as permanently compromised because Git retains prior blobs. It is not
  used by any current service. Publication review must reject any reintroduction
  of that value or any credential derived from it.

## 6. Verification artifacts

- Do not commit `.superpowers/`, `docs/superpowers/evidence/`, or
  `data/verification/`. This includes raw logs, screenshots, result XML/JSON,
  review transcripts, source snapshots, and operator receipts. Do not use force
  staging to bypass ignore rules.
- Keep reusable runners in `tests/`, `tests/support/`, or `tests/live/`, and
  small reviewed input fixtures in `tests/fixtures/`. Tests must not import
  private verification output. Prefer synthetic inputs to operator statistics.
- New verification output belongs in ignored `data/verification/` or a private
  external directory. Report results in the work conversation; retain public
  documentation only for current behavior and reproducible commands.
- Enable the tracked pre-commit check with `git config --local core.hooksPath
  .githooks`. Run `python3 tests/repository_hygiene.py --all-tracked` before
  publication. The repository workflow runs the same full-tree check.
- Removing a file from the current tree does not remove its older commits.
  History rewriting, remote deletion, and credential rotation are separate
  decisions; a clean latest tree is not proof of clean history.
- Evidence links in historical plans and specs refer to their original Git
  revisions, not required files in the current checkout. Do not recreate those
  directories to satisfy an old document. Maintained tests use reviewed fixtures.
