// Dell-side Pi extension: send each typed prompt to wsl/pi_ask.py on the Legion
// over SSH and show its labelled answer. Slash and ! commands stay local.
import { spawn } from "node:child_process";
import { writeSync } from "node:fs";

const HOST = process.env.PI_LEGION_SSH || "sumow@gaming-1";
const REMOTE = process.env.PI_LEGION_ASK || "python3 ~/code/pi-legion-setup/wsl/pi_ask.py";
const SSH = process.env.PI_SSH_BIN || "ssh";

export function askLegion(text: string): Promise<string> {
  return new Promise((resolve) => {
    const child = spawn(SSH, ["-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
      "-o", "ServerAliveInterval=30", HOST, REMOTE]);
    let out = "";
    let err = "";
    child.stdout.on("data", (chunk) => (out += chunk));
    child.stderr.on("data", (chunk) => (err += chunk));
    const fail = (reason: string) =>
      resolve(`[not handled: no answer from the Legion (${HOST}): ${reason.trim().slice(-300)}]`);
    child.on("error", (error) => fail(error.message));
    child.on("close", (code) => (out.startsWith("[") ? resolve(out.trim()) : fail(err || `exit ${code}`)));
    child.stdin.on("error", () => {});
    child.stdin.end(text);
  });
}

// Pi redirects console.log to stderr outside the TUI. A full pipe raises EAGAIN,
// and a throwing input handler would hand the prompt to the Dell model.
async function print(text: string) {
  const data = Buffer.from(`${text}\n`);
  for (let offset = 0; offset < data.length; ) {
    try {
      offset += writeSync(1, data, offset);
    } catch (error: any) {
      if (error.code !== "EAGAIN") return;
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
  }
}

export default function (pi: any) {
  pi.on("input", async (event: any, ctx: any) => {
    const text = event.text.trim();
    if (event.source === "extension" || !text || text.startsWith("/") || text.startsWith("!")) {
      return { action: "continue" };
    }
    if (event.images?.length) {
      const note = "[not handled: images cannot be sent to the Legion; remove them and resend]";
      if (ctx.hasUI) ctx.ui.notify(note, "error");
      else if (ctx.mode === "print") await print(note);
      else pi.sendMessage({ customType: "pi-swarm", content: note, display: true });
      return { action: "handled" };
    }
    if (ctx.hasUI) ctx.ui.setStatus("pi-swarm", "asking the Legion swarm…");
    const answer = await askLegion(text);
    // Pi saves a session only once it holds a user or assistant message.
    ctx.sessionManager.appendMessage({ role: "user", content: text, timestamp: Date.now() });
    pi.sendMessage({ customType: "pi-swarm", content: `> ${text}\n\n${answer}`, display: true });
    if (ctx.hasUI) ctx.ui.setStatus("pi-swarm", undefined);
    else if (ctx.mode === "print") await print(answer);
    return { action: "handled" };
  });
}
