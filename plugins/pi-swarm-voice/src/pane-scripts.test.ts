// Runs the generated bash against stand-in herdr and tmux programs, never the real ones.
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { attachWallCommand, bashHerdrHelpers, bashRefuseWhileHerdrLive, manualSendCommand } from "./backend.ts";
import {
  classifyReceipt, defaultSettings, dispatchWithReceipt, interruptScript, liveKeysScript, pollPaneScript,
  type TargetRole,
} from "./server.ts";

const hasTools = process.platform !== "win32" && Boolean(Bun.which("bash") && Bun.which("python3"));

const HERDR = `#!/bin/bash
case "$1 $2" in
"workspace list") echo '{"result":{"workspaces":[{"label":"pi-swarm","workspace_id":"w3"}]}}' ;;
"pane list") [ "$MODE" = nopanes ] && exit 0
  echo '{"result":{"panes":[{"pane_id":"w3:p1","label":"lead","agent":"pi","workspace_id":"w3"},{"pane_id":"w3:p2","label":"worker1","workspace_id":"w3"}]}}' ;;
"pane read") echo "$(cat "$DIR/pane" 2>/dev/null)"; echo '~/code'; echo "2.6%/131k (auto)  (basalt) $(cat "$DIR/model" 2>/dev/null || echo old) • medium"; echo ;;
"agent get") [ "$3" = w3:p1 ] || exit 1 ;;
*) printf 'herdr %s\\n' "$(printf '<%s>' "$@")" >> "$DIR/log"
  case "$1 $2 $4" in
  "agent prompt /model "*) [ "$MODE" = picker ] || printf '%s' "\${4#*/*/}" > "$DIR/model" ;;
  "agent prompt "*) [ "$MODE" = still ] || echo "$4" >> "$DIR/pane" ;;
  esac ;;
esac
exit 0
`;
const TMUX = `#!/bin/bash
case "$1" in
list-panes) echo '%1|worker1' ;;
send-keys) printf 'tmux %s\\n' "$(printf '<%s>' "$@")" >> "$DIR/log" ;;
capture-pane) echo '$ ' ;;
esac
exit 0
`;

let root = "";
beforeAll(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), "pane-scripts-"));
});
afterAll(() => fs.rmSync(root, { recursive: true, force: true }));

async function runScript(script: string, mode = "") {
  const dir = fs.mkdtempSync(path.join(root, "run-"));
  fs.writeFileSync(path.join(dir, "herdr"), HERDR, { mode: 0o755 });
  fs.writeFileSync(path.join(dir, "tmux"), TMUX, { mode: 0o755 });
  const proc = Bun.spawn(["bash", "-c", script], {
    env: { PATH: `${dir}:/usr/local/bin:/usr/bin:/bin`, HOME: dir, HERDR_BIN: path.join(dir, "herdr"), DIR: dir, MODE: mode },
    stdout: "pipe", stderr: "pipe",
  });
  const [stdout, stderr, code] = await Promise.all([
    new Response(proc.stdout).text(), new Response(proc.stderr).text(), proc.exited,
  ]);
  const log = path.join(dir, "log");
  return {
    ok: code === 0, code, stdout, stderr, timedOut: false,
    sent: fs.existsSync(log) ? fs.readFileSync(log, "utf8").trim().split("\n") : [],
  };
}

async function dispatch(target: TargetRole, model: string, mode = "") {
  let sent: string[] = [];
  const { res, verifyDelim } = await dispatchWithReceipt(defaultSettings(), target, "run the tests", model, async (_s, script) => {
    const r = await runScript(script, mode);
    sent = r.sent;
    return r;
  });
  return { res, sent, receipt: classifyReceipt(res.stdout, verifyDelim, target, "run the tests") };
}

describe.skipIf(!hasTools)("generated pane scripts", () => {
  test("the model switch and the task are separate prompts", async () => {
    const { res, sent, receipt } = await dispatch("lead", "basalt/qwen4");
    expect(res.stderr).toBe("");
    expect(sent).toEqual([
      "herdr <agent><prompt><w3:p1></model basalt/qwen4>",
      "herdr <agent><prompt><w3:p1><run the tests>",
    ]);
    expect(receipt.status).toBe("confirmed");
  });

  test("the task is held back when the model switch does not take effect", async () => {
    const { res, sent } = await dispatch("lead", "basalt/qwen4", "picker");
    expect(res.code).toBe(13);
    expect(res.stdout).toContain("ERR_MODEL:");
    expect(sent).toEqual(["herdr <agent><prompt><w3:p1></model basalt/qwen4>"]);
  });

  test("an unchanged pane is never confirmed, on Herdr or tmux", async () => {
    const herdr = await dispatch("lead", "keep", "still");
    expect(herdr.res.stdout).toContain("BACKEND_USED:herdr");
    expect(herdr.receipt.status).toBe("sent_unconfirmed");
    const tmux = await dispatch("worker1", "keep", "nopanes");
    expect(tmux.res.stdout).toContain("BACKEND_USED:tmux");
    expect(tmux.receipt.status).toBe("sent_unconfirmed");
  });

  test("a Herdr pane without an agent gets nothing, and neither does tmux", async () => {
    const { res, sent } = await dispatch("worker1", "keep");
    expect(res.code).toBe(12);
    expect(res.stdout).toContain("ERR_NO_AGENT:");
    expect(sent).toEqual([]);
  });

  test("Stop reaches the Herdr pane, or tmux when Herdr has none", async () => {
    const script = interruptScript(defaultSettings(), "worker1");
    expect((await runScript(script)).sent).toEqual(["herdr <pane><send-keys><w3:p2><ctrl+c>"]);
    expect((await runScript(script, "nopanes")).sent).toEqual(["tmux <send-keys><-t><%1><C-c>"]);
  });

  test("Live Shells read and type into the Herdr pane", async () => {
    const poll = await runScript(pollPaneScript(defaultSettings(), "lead", 80));
    expect(poll.stdout).toContain("META:w3:p1|lead|pi|");
    expect(poll.stdout).toContain("2.6%/131k");
    const keys = async (input: Parameters<typeof liveKeysScript>[3]) =>
      (await runScript(liveKeysScript(defaultSettings(), "worker1", 80, input))).sent;
    const text = "herdr <pane><send-text><w3:p2>";
    const key = "herdr <pane><send-keys><w3:p2>";
    expect(await keys({ text: "ls" })).toEqual([`${text}<ls>`, `${key}<enter>`]);
    expect(await keys({ text: "ls", pressEnter: false })).toEqual([`${text}<ls>`]);
    expect(await keys({ specialKey: "y_enter" })).toEqual([`${text}<y>`, `${key}<enter>`]);
    expect(await keys({ specialKey: "Escape" })).toEqual([`${key}<esc>`]);
    expect(await keys({})).toEqual([`${key}<enter>`]);
  });

  test("tmux-only swarm actions refuse while Herdr is live", async () => {
    const script = `PREFERRED_BACKEND=herdr\nHERDR_WS=pi-swarm\n${bashHerdrHelpers()}${bashRefuseWhileHerdrLive("Stop Swarm")}echo RAN`;
    const live = await runScript(script);
    expect(live.code).toBe(14);
    expect(live.stdout).toBe("");
    expect((await runScript(script, "nopanes")).stdout).toBe("RAN\n");
  });
});

test("copy-paste and terminal commands follow the backend", () => {
  expect(manualSendCommand("herdr", "lead", "it's ok", "keep")).toBe("herdr agent prompt lead 'it'\\''s ok'");
  expect(manualSendCommand("herdr", "shell", "ls", "x", "w3:p9")).toBe("herdr pane run w3:p9 'ls'");
  expect(manualSendCommand("herdr", "shell", "ls", "x")).toBe("~/pi-swarm.sh send shell 'ls'");
  expect(manualSendCommand("tmux", "lead", "go", "a/b")).toBe(
    "~/pi-swarm.sh send lead '/model a/b' && sleep 0.4 && ~/pi-swarm.sh send lead 'go'");
  expect(attachWallCommand("tmux", "pi-swarm", "pi")).not.toContain("herdr");
  expect(attachWallCommand("herdr", "pi-swarm", "pi")).not.toContain(";");
});
