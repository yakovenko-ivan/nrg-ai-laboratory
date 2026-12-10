# Getting started — from a scientific question to an NRG study

For the demonstrated ordinary 0D workflow. First read [installation](installation.md), [operator provisioning](operator-provisioning.md) and [configuration](configuration.md). This guide gives the sequence, not a live authorization. Use the actual registered schemas and approvals.

## 1. Read-only evidence session

If existing results can answer the question, avoid new calculations. Choose exact retained evidence, verify hashes and approve the data disclosure to the intended model. Use the verified Pi version in tool-free print mode, with no extension/package/skill/MCP/tool discovery, explicit model and fresh output. The earlier demonstrated flags and deadline pattern are retained in the [historical getting-started guide](https://github.com/yakovenko-ivan/nrg-ai-laboratory/blob/4bd76adc3691bcc68b074626a7d944482325ed5c/docs/getting-started.md#1-read-only-evidence-session). No model-controlled execution is available in this mode.

## 2. Existing conventional installation

### Build session

In the approved lane, verify LAB/NRG pins, clean sources, independent venv, approved compiler/dependencies and local build profile. The operator starts Pi from the lane LAB root after initializing oneAPI (for Intel). For example, from that root:

```bash
source /opt/intel/oneapi/setvars.sh
export NRG_PYTHON="$PWD/.venv/bin/python"
export NRG_LABORATORY_CONFIG="$PWD/config/laboratory.toml"
export NRG_LABORATORY_LOCAL_CONFIG="$PWD/config/laboratory.local.toml"
export NRG_READ_ONLY_SHELL_POLICY="$PWD/config/read_only_shell_policy.json"
pi
```

Check actual `/nrg-tools` registration, `nrg_lab_info`, and the approved root. Request `nrg_build_plan` for `0d_ignition_delay` with the approved backend (reference: `ifx`). Inspect the full plan digest, source, dependencies, options, fresh root and limits. Request `nrg_build_execute` once with that digest; explicitly confirm. On failure retain the receipt and STOP; do not retry or install dependencies in Pi.

### Runtime session

The successful receipt contains the exact solver/interface hashes and paths. The operator verifies those bytes, dynamic linkage and task_setup resources; see [configuration](configuration.md#0d-only-runtime-profile). Select the complete 0D-only configuration if no 1D executable has been built. Restart Pi in the initialized shell using that configuration. `nrg_lab_info` must show the expected Science root, hashes, 0D preparation and execution readiness. No other lane's binary may be used. Build requests require returning to the canonical build configuration above.

### Research session

Give Pi a scientific objective, not a long sequence of operator commands. Include the state card (mechanism, composition, T/p, energy/BCs, mesh, time step, backend/tolerances, horizon and output cadence), observables, prospective acceptance criteria and bounds.

Pi uses the ordinary design/preview/generate → inspect → prepare/confirm → inspect → start/confirm workflow. Use actual status and native termination; no overwrite, silent retry or reset. Then create a study, define metrics, run the trusted analysis route and review the evidence. For an independent reference, use exact consumed input resources and the approved installed reference environment; compare raw unaligned histories at their actual timestamps and quantify uncertainty. The large-study pilot gate applies where required.

The [worked campaigns](worked-campaigns.md) and [workflows](workflows.md) describe detailed tool and manual sequences; the [study protocol](../agent_workspace/STUDY_PROTOCOL.md) defines analysis obligations. Return missing capability evidence to Development, not a bypass through shell.

## 3. Where next?

Read [capabilities](capabilities.md) and the [v0.8.0 release record](release-v0.8.0.md) before generalizing the 0D demonstration. The 1D ordinary tools have separate runtime prerequisites; the new build tool admits only 0D. General supervised admission, remote services, advisor and G remain separately gated.
