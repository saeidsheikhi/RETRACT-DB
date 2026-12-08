# Preregistration

The hypotheses, metrics, thresholds, populations, the Tier-1 design and the priority order of the Tier-2 items
were written down and frozen on **2026-12-04 at 02:58:39 UTC**, before any Tier-1 run. The Tier-1 process
started at 03:17:52 UTC on the same day.

| File | Content | SHA-256 |
|---|---|---|
| `PREREG.md` | the preregistration in prose | `6cc53cdd98327e807a5857d6cc7d7572288829f8685097ac004320d7ac7e7edf` |
| `prereg.json` | the machine-readable version that the hypothesis evaluation reads | `f4d74589dba3383bdfa32d5c3df56123a193352d9978f327163676d0bc857847` |
| `AMENDMENTS.md` | deviations and clarifications recorded after the freeze, with date, reason and impact | `a63a09a3b9bdcd54e8194284c5dac78a1684b71f7da078ec8f1c42d5c7225c43` |

The three files are byte-identical to the files of the original run; nothing was removed or redacted. The
hashes of `PREREG.md` and `prereg.json` are the ones recorded when the preregistration was frozen. The hash of
`AMENDMENTS.md` is that of its final version.

Verify them with

```bash
python -m retract.prereg                       # PREREG.md and prereg.json
cd preregistration && sha256sum -c SHA256SUMS  # all three files
```

The hypothesis evaluation (`python -m retract hypotheses`) and the Tier-1 and Tier-2 runners refuse to run if
`PREREG.md` or `prereg.json` no longer matches.

## Reading the files

The files were written during the original run and are reproduced unchanged, so they use the names of the
original working tree:

- `project/` is the package `retract/` of this repository; `project/tools_m0/` is `retract/probes/`.
- `kit`, `./kit.sh`, `state/` and "journal issue" refer to the infrastructure that supervised the original run.
  It is not part of this repository.
- Commit ids refer to the authors' private development history.

## Outcome

Three hypotheses were supported (H1, H3a, H4) and two were refuted (H2, H3b). The verdicts are in
`results/hypotheses.json` and are explained in `RESULTS.md`. Results are reported under the original criteria;
no hypothesis or threshold was changed after the freeze.
