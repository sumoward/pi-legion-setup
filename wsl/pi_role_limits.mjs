import { writeFileSync } from "node:fs";

export default function roleLimits(pi) {
  const maxTools = Number(process.env.PI_MAX_ROLE_TOOLS);
  if (!Number.isSafeInteger(maxTools) || maxTools < 1) throw new Error("Invalid tool limit");
  let calls = 0;
  let failures = 0;
  const repeats = new Map();
  let stopped;

  function stop(reason, ctx) {
    if (stopped) return { block: true, reason: stopped };
    stopped = reason;
    console.error(`Role handoff: ${stopped}`);
    ctx.abort();
    writeFileSync("/limits/stopped", "", { flag: "wx" });
    return { block: true, reason: stopped };
  }

  pi.on("tool_call", (event, ctx) => {
    if (stopped) return { block: true, reason: stopped };
    if (calls >= maxTools) return stop("tool ceiling", ctx);
    const key = JSON.stringify([event.toolName, event.input]);
    const count = (repeats.get(key) ?? 0) + 1;
    if (count >= 3) return stop("no progress: repeated identical tool call", ctx);
    repeats.set(key, count);
    calls++;
  });

  pi.on("tool_result", (event, ctx) => {
    if (event.isError) {
      if (++failures >= 2) stop("repeated tool failure", ctx);
    } else {
      failures = 0;
    }
  });

  writeFileSync("/limits/ready", "");
}
