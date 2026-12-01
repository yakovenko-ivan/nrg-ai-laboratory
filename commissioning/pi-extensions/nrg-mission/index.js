/**
 * Candidate Pi extension: nrg_mission_start / nrg_mission_status /
 * nrg_mission_stop (A1.3).
 *
 * Thin, typed wrappers over `python -m nrg_mission ...` in the candidate
 * workspace. The extension performs NO authorization of its own: the
 * mission grant, spec pins and supervisor state are the authority. All
 * output is compact JSON, size-capped; no credentials, no raw science.
 */

const { execFile } = require("child_process");
const path = require("path");

// Candidate workspace root (this file lives at <root>/.pi/extensions/nrg-mission/).
const WORKSPACE_ROOT = path.resolve(__dirname, "..", "..", "..");
const MAX_OUTPUT_BYTES = 64 * 1024;

function runMissionCli(args, timeoutMs) {
  return new Promise((resolve) => {
    execFile(
      "python3",
      ["-m", "nrg_mission", ...args],
      {
        cwd: WORKSPACE_ROOT,
        timeout: timeoutMs,
        maxBuffer: MAX_OUTPUT_BYTES,
        env: { ...process.env, PYTHONPATH: WORKSPACE_ROOT },
      },
      (error, stdout, stderr) => {
        if (error && !stdout) {
          resolve({
            content: [
              {
                type: "text",
                text: JSON.stringify({
                  ok: false,
                  error: String(error.message || error).slice(0, 400),
                  stderr: String(stderr || "").slice(0, 400),
                }),
              },
            ],
            details: { ok: false },
          });
          return;
        }
        resolve({
          content: [{ type: "text", text: stdout.slice(0, MAX_OUTPUT_BYTES) }],
          details: { ok: !error },
        });
      }
    );
  });
}

module.exports = function (pi) {
  pi.registerTool({
    name: "nrg_mission_start",
    label: "NRG mission start",
    description:
      "Start or resume one bounded scientific mission defined by a " +
      "typed declarative spec (already authorized by the mission grant " +
      "and verified binary/input pins). Read-only supervisor wrapper; " +
      "it performs no authorization itself.",
    parameters: {
      type: "object",
      properties: {
        spec_path: { type: "string", description: "mission spec JSON path" },
        state_path: { type: "string", description: "mission state JSON path" },
      },
      required: ["spec_path", "state_path"],
    },
    async execute(_toolCallId, params) {
      return runMissionCli(
        ["start", "--spec", params.spec_path, "--state", params.state_path],
        2 * 60 * 60 * 1000
      );
    },
  });

  pi.registerTool({
    name: "nrg_mission_status",
    label: "NRG mission status",
    description:
      "Read-only mission status (phase, counters, budget, first fault, " +
      "gate). Never restarts or mutates the mission.",
    parameters: {
      type: "object",
      properties: {
        state_path: { type: "string", description: "mission state JSON path" },
      },
      required: ["state_path"],
    },
    async execute(_toolCallId, params) {
      return runMissionCli(["status", "--state", params.state_path], 30_000);
    },
  });

  pi.registerTool({
    name: "nrg_mission_stop",
    label: "NRG mission stop",
    description:
      "Request an explicit mission stop: no new launch after this point. " +
      "Running children are terminated by the supervisor's watchdog.",
    parameters: {
      type: "object",
      properties: {
        state_path: { type: "string", description: "mission state JSON path" },
      },
      required: ["state_path"],
    },
    async execute(_toolCallId, params) {
      return runMissionCli(["stop", "--state", params.state_path], 30_000);
    },
  });
};
