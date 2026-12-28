// Legion-side Pi extension: record the live model provider beside the session
// file so wsl/pi_ask.py can verify the lead's model before prompting it.
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";

export default function (pi: any) {
  const record = (ctx: any, model = ctx.model) => {
    const session = ctx.sessionManager.getSessionFile();
    if (!session) return;
    mkdirSync(dirname(session), { recursive: true });
    writeFileSync(`${session}.provider`, model?.provider ?? "");
  };
  pi.on("session_start", (_event: any, ctx: any) => record(ctx));
  pi.on("model_select", (event: any, ctx: any) => record(ctx, event.model));
}
