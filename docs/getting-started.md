# Getting started — choose the correct Pi profile

**Build candidate:** prepare the lane using [operator provisioning](operator-provisioning.md), then request the approved 0D build tools only after live registration and confirmation. See [the build milestone](nrg-build-milestone.md); Development demonstration does not activate Science or authorize a campaign.

The staged D2B lanes are not activated research installations. Use only a verified existing ordinary installation or a separately approved no-tool session. No commands below authorize a new build, native run, grant, network transfer or deletion. Read [architecture](architecture.md) and [capabilities](capabilities.md).

## 1. Read-only evidence session

This profile was used successfully for a retained benchmark scientific assessment. The operator chooses a small exact set of already retained evidence files, checks SHA-256 against their approved manifest, and approves disclosure to the requested model provider. Use a private working directory and fresh output location. Confirm the installed Pi binary, supported flags and provider/model; no automatic fallback. Example shell pattern (substitute approved paths/model and choose an approved deadline before invoking):

```bash
# Run only from the approved evidence directory; verify the exact input manifest first.
sha256sum --check approved-inputs.sha256 && (
  set -o noclobber
  PI_OFFLINE=1 timeout --kill-after=5s 175s "$APPROVED_PI" -p \
  --no-session -ne -ns -np -nc --no-mcp --no-tools \
  --model "$APPROVED_MODEL" --thinking medium --mode text \
  @mission.md @summary.csv "Perform the attached read-only mission." \
  > "$FRESH_REPORT" 2> "$FRESH_STDERR"
)
```

The two input names are illustrative; create the mission and select an actual retained summary, not fabricated evidence. Verify executable and input manifest before invocation; check that output paths do not already exist. Record exit code, elapsed time, input identities and stderr. `PI_OFFLINE=1` is not a guarantee of no provider network request. Text mode does not attest actual served identity or complete token usage; a timeout is not a hard billing or containment guarantee. On error preserve partial output and STOP. No automatic retry.

Mission: “Compare the retained states at common physical timestamps, distinguish reference and solver discrepancies, state missing provenance, propose exactly one discriminating experiment. Do not run tools or claim scientific validation.” Expected result: source-cited report, hypotheses, prospective test, one recommended action. Review its numerical interpretation before accepting it.

## 2. Existing conventional installation

Only in an independently configured and authorized LAB root, verify interpreter/configuration and source identity. Read-only CLI inspection:

```bash
.venv/bin/python -m agent_workspace.lab_bridge lab-info
.venv/bin/python -m agent_workspace.lab_bridge campaign-list
.venv/bin/python -m agent_workspace.lab_bridge study-list
```

Start the installed Pi from that approved root, with the verified venv explicitly bound (`NRG_PYTHON`); ordinary project extension discovery must be intentionally enabled, unlike section 1. Inspect `/nrg-tools` if registered. Do not assume a declaration implies an active tool or grant. Ask Pi to list campaigns, identify one exact existing definition and summarize status without modifying anything. If root, configuration, policy or registry is unknown, STOP. See [Pi integration](pi-integration.md) for ordinary startup and [installation](installation.md) for a separately approved fresh installation. Do not bootstrap permanent D2B lanes.

## 3. Where next?

Use [worked campaigns](worked-campaigns.md) for concrete 0D/1D input decks; [workflows](workflows.md) for large studies, portable execution and guarded development. General autonomous admission, remote services, advisor and native G remain separately gated. Do not invoke quarantined commissioning adapters as ordinary tools.
