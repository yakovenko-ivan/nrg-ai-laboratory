# Worked research tutorials — 0D and 1D

These examples use existing tracked definitions, not new scientific acceptance or authorization. Preview does not execute NRG but both generators initialize configured output roots. The 0D preview additionally validates the preparation runtime (task_setup and configured executables), while the 1D preview does not require that runtime. Therefore neither should be treated as a strictly no-write filesystem operation. A preview is non-native; prepare/start invokes native mechanisms and is conditional on a separately qualified ordinary environment, exact inputs and explicit approvals. Use only an independently configured ordinary lane with approval; never bypass G HOLD. The historical example TOMLs define their own parameters; do not silently substitute values from other campaigns.

## 1. 0D ignition delay: mechanism, temperature and pressure

Use [campaign_0d_mechanisms_TP.toml](../campaign_tools/examples/campaign_0d_mechanisms_TP.toml). The constant-volume reactor has two cells of 0.1 mm, 20 mol% H2, N2/O2 ratio 3.762. The sweep is 1000–1500 K in 100 K steps, 1–5 atm in one-atm steps, and Konnov, Keromnes, Tereza, Zhang. Expected factorial count: 6 × 5 × 4 = **120**. The deck sets CPM, initial dt 1e-8 s, CFL disabled, final time 2 ms or wall ceiling 3600 s, postprocess interval 0.1 µs. A fixed end time need not contain ignition; report right-censoring rather than an invented delay. The tracked quasistationary example is a distinct definition; use its own reviewed physical-completion profile if that is the scientific goal.

## 2. 1D outward wall/radial flame: geometry and transport

Use [campaign_1d_wall_flame_keromnes.toml](../campaign_tools/examples/campaign_1d_wall_flame_keromnes.toml). The deck specifies Cartesian/cylindrical/spherical geometry, 0.1024 m domain, 0.2/0.4 mm cells, 4–15 mol% H2 (step 1), 300 K, 1 atm, Keromnes, FDS low-Mach, radiation and Soret independently on/off. Expected factorial count: 3 × 12 × 2 × 2 × 2 = **288**. The actual tracked ignition region is 4.8 mm at 3000 K with H2O:N2 = 1:1.881; it is not the separately discussed 5 mm/1:3.762 setup. Verify wall/outlet semantics in the approved package interface and generated setup, not from the filename. The deck uses a 30 s physical ceiling and 7200 s wall ceiling, 1 ms output/field saves, 5 ms checkpoint interval. Review storage and runtime for a small scientific pilot before approving any larger sweep. Do not infer flame extinction or steady propagation from reaching a ceiling.

## 3. Exact conventional sequence for either deck

The commands are examples for the authorized ordinary LAB root. Choose one `DEF` only. Preview creates no cases but may initialize output roots; approve those roots first. The following stages are deliberately separate: do not paste them as a single automatic execution script. Use the equivalent `nrg_*` tools through Pi and normal confirmations, or operator-owned CLI after separate approval.

```bash
DEF=campaign_tools/examples/campaign_0d_mechanisms_TP.toml
# Alternative: DEF=campaign_tools/examples/campaign_1d_wall_flame_keromnes.toml
nrg-lab campaign-preview --campaign "$DEF" --limit 4
```

Expected preview: correct family, total 120 or 288 cases and sampled logical identities. The disposable D2B source checkout returned 288 for 1D; 0D stopped at missing external task_setup (120 is the static factorial count, not a successful preview). Do not create fake resources or bypass validation. If mismatch, STOP. Design prompt: “Preview this exact deck. Identify axes, constants, attempt controls, numerical assumptions, expected count and missing observables. Do not generate or run.” If a new user-specific definition is needed, use the canonical scientific definitions directory per AGENTS and approve its exact content first.

After design acceptance and generation authorization:

```bash
nrg-lab campaign-generate --campaign "$DEF"
```

Record the actual returned `cases.csv` path as `CASES` (no guessed output directory). Expected output: deterministic manifest, setups and cases table. Verify identity and current status:

```bash
nrg-lab campaign-identity-inspect --cases "$CASES"
nrg-lab campaign-status --cases "$CASES"
```

After separate native preparation authority, validate configured package interface, task resources, exact binary/source and budget:

```bash
nrg-lab campaign-prepare --cases "$CASES"
nrg-lab campaign-status --cases "$CASES"
```

Expected: all selected cases prepared or matching; reject fingerprint conflict. Do not prepare any case merely because the preview worked. After separate execution authority, for an approved **ordinary time-limited** campaign only:

```bash
nrg-lab campaign-start --cases "$CASES"
```

Record returned runner ID as `JOB`; inspect:

```bash
nrg-lab campaign-job-status --job "$JOB"
nrg-lab campaign-execution-summary --cases "$CASES"
```

A physical-completion goal requires the correct trusted physical start and offline audit, not this generic launch. See [user guide](user-guide.md#13-campaigns-with-trusted-physical-termination). Preserve failed/STOP records; do not reset or silently retry. Pause/resume, portable transfer and selective extension use the corresponding user-guide sections.

## 4. Scientific analysis and reporting

After approved execution, inspect terminal records, raw-history completeness, effective input hashes and finite states. Create a study with a meaningful unique slug and exact cases path:

```bash
nrg-lab create-study --slug ignition-delay-review --request "Compare ignition delays at fixed state" --cases "$CASES"
```

For the 1D example use a new slug and request about front position, geometry, radiation and Soret. Record returned study path as `STUDY`. Use the study protocol and appropriate skills. The 0D analysis should document the ignition criterion, units, sampling error, censored cases and comparisons at fixed T/p; the 1D analysis should document front definition, detection failure/extinction, geometry and mesh dependence, and separate physical outcome from runner termination. Plot only verified outputs; do not fabricate figures or expected numerical trends.

```bash
nrg-lab study-pilot-plan --study "$STUDY" --max-cases 20
```

For a materially new analysis on these >50-case campaigns run the exact returned representative IDs with `nrg-lab run-study-pilot --study "$STUDY" --case-id <returned-id>` (repeat `--case-id` for each selected ID). Verify per-case metric/provenance/error fields, coverage and definitions. Only after valid hash-bound pilot and approval:

```bash
nrg-lab run-study --study "$STUDY"
nrg-lab study-summary --study "$STUDY"
```

Expected artifacts: study metadata, analysis config/script, per-case results with explicit missing/failed entries, aggregated tables, figures and conclusions. No numeric outcome is predicted here. See [user guide](user-guide.md#34-create-a-scientific-study) and [workflows](workflows.md). These steps describe the existing ordinary tools; the specific historical examples have not been rerun for v0.8.0; the separate KSC25 demonstration is recorded in [release notes](release-v0.8.0.md).
