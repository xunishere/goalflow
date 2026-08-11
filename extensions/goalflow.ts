import { mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { Type } from "@earendil-works/pi-ai";
import {
  DEFAULT_MAX_BYTES,
  DEFAULT_MAX_LINES,
  defineTool,
  formatSize,
  truncateHead,
  truncateTail,
  type ExtensionAPI,
  type TruncationResult,
} from "@earendil-works/pi-coding-agent";

const packageRoot = dirname(dirname(fileURLToPath(import.meta.url)));
const cli = join(packageRoot, "scripts", "goalflow.py");
const python = process.env.GOALFLOW_PYTHON || (process.platform === "win32" ? "python" : "python3");
const PARENT_MAX_BYTES = 8 * 1024;
const PARENT_MAX_LINES = 200;

async function runGoalFlow(pi: ExtensionAPI, cwd: string, args: string[], signal?: AbortSignal) {
  // Do not impose a generic hard timeout: forced process-tree termination can leave a non-lease lock.
  // Pi's AbortSignal remains available for explicit user cancellation; the CLI cleans only its own nonce lock.
  return pi.exec(python, [cli, "--project-root", cwd, ...args], { signal });
}

async function boundedToolOutput(output: string, keep: "head" | "tail") {
  const truncation = (keep === "head" ? truncateHead : truncateTail)(output, {
    maxBytes: PARENT_MAX_BYTES,
    maxLines: PARENT_MAX_LINES,
  });
  let text = truncation.content;
  let fullOutputPath: string | undefined;
  if (truncation.truncated) {
    const directory = await mkdtemp(join(tmpdir(), "goalflow-pi-"));
    fullOutputPath = join(directory, "output.txt");
    await writeFile(fullOutputPath, output, "utf8");
    text += `\n\n[GoalFlow output truncated: showing ${truncation.outputLines} of ${truncation.totalLines} lines`;
    text += ` (${formatSize(truncation.outputBytes)} of ${formatSize(truncation.totalBytes)}).`;
    text += ` Full output: ${fullOutputPath}]`;
  }
  return { text, truncation, fullOutputPath };
}

const goalflowTaskTool = (pi: ExtensionAPI) => defineTool({
  name: "goalflow_task",
  label: "GoalFlow Task",
  description: `Run a bounded GoalFlow native task-record operation. Arguments are argv tokens after goalflow task. Parent-facing output is explicitly truncated to ${PARENT_MAX_LINES} lines or ${formatSize(PARENT_MAX_BYTES)}; a truncated result includes a full-output path. Task done never means Goal/Stage/Run acceptance.`,
  parameters: Type.Object({
    arguments: Type.Array(Type.String({ maxLength: 4096 }), {
      minItems: 1,
      maxItems: 64,
      description: "Argument tokens after `goalflow task`, for example ['status'] or ['heartbeat', 'task-id']",
    }),
  }),
  async execute(_toolCallId, params, signal, _onUpdate, ctx) {
    const result = await runGoalFlow(pi, ctx.cwd, ["task", ...params.arguments], signal);
    const raw = result.code === 0
      ? (result.stdout.trim() || "{}")
      : (result.stderr || result.stdout || `GoalFlow exited ${result.code}`).trim();
    const bounded = await boundedToolOutput(raw, result.code === 0 ? "head" : "tail");
    if (result.code !== 0) {
      throw new Error(bounded.text);
    }
    return {
      content: [{ type: "text", text: bounded.text }],
      details: {
        exitCode: result.code,
        truncation: bounded.truncation.truncated ? bounded.truncation : undefined,
        fullOutputPath: bounded.fullOutputPath,
      } as { exitCode: number; truncation?: TruncationResult; fullOutputPath?: string },
    };
  },
});

export default function goalflowExtension(pi: ExtensionAPI) {
  pi.registerTool(goalflowTaskTool(pi));
  pi.registerCommand("goalflow", {
    description: "Run GoalFlow CLI arguments in the current project",
    handler: async (args, ctx) => {
      const tokens = args.trim() ? args.trim().split(/\s+/) : ["task", "status"];
      const result = await runGoalFlow(pi, ctx.cwd, tokens);
      const raw = (result.stdout || result.stderr || `GoalFlow exited ${result.code}`).trim();
      const truncation = truncateTail(raw, { maxBytes: DEFAULT_MAX_BYTES, maxLines: DEFAULT_MAX_LINES });
      const notice = truncation.truncated
        ? `\n[Notification truncated to ${truncation.outputLines}/${truncation.totalLines} lines.]`
        : "";
      ctx.ui.notify(truncation.content + notice, result.code === 0 ? "info" : "error");
    },
  });
}
