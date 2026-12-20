import { expect, test } from "bun:test";
import { preserveMetadataPreview } from "./metadata-preview.ts";

function snapshot(includePaneContent = true) {
  return {
    settings: { mode: "local-wsl", wslDistro: "Ubuntu", wslUser: "test", sshHost: "", tmuxSession: "pi" },
    includePaneContent,
    sessionRunning: true,
    activeTaskId: "task-1",
    leadSoloWarning: includePaneContent,
    leadSoloDetail: includePaneContent ? "Lead working alone" : "",
    panes: [{
      role: "lead", paneId: "%0", found: true, content: includePaneContent ? "pane history" : "",
      lineCount: includePaneContent ? 1 : 0, capturedAt: includePaneContent ? "first" : "later",
    }],
  };
}

test("metadata refreshes keep the lead-solo alert and original pane preview time", () => {
  const initial = snapshot();
  const first = snapshot(false);
  preserveMetadataPreview(initial, first);
  const second = snapshot(false);
  preserveMetadataPreview(first, second);
  expect(second).toMatchObject({ leadSoloWarning: true, leadSoloDetail: "Lead working alone" });
  expect(second.panes[0]).toMatchObject({ content: "pane history", lineCount: 1, previewAt: "first" });
});

test("full refreshes can clear the lead-solo alert and update text", () => {
  const next = snapshot();
  next.leadSoloWarning = false;
  next.leadSoloDetail = "";
  next.panes[0].content = "new output";
  preserveMetadataPreview(snapshot(), next);
  expect(next).toMatchObject({ leadSoloWarning: false, leadSoloDetail: "" });
  expect(next.panes[0].content).toBe("new output");
});

test("does not carry preview data across a different session, stopped wall, or missing prior snapshot", () => {
  const previous = snapshot();
  for (const [prior, next] of [
    [previous, { ...snapshot(false), settings: { ...previous.settings, tmuxSession: "other" } }],
    [previous, { ...snapshot(false), sessionRunning: false }],
    [null, snapshot(false)],
  ] as const) {
    preserveMetadataPreview(prior, next);
    expect(next.leadSoloWarning).toBe(false);
    expect(next.panes[0].content).toBe("");
  }
});

test("does not carry lead-solo status to a different job or preview text to a replaced pane", () => {
  const next = snapshot(false);
  next.activeTaskId = "task-2";
  next.panes[0].paneId = "%1";
  preserveMetadataPreview(snapshot(), next);
  expect(next.leadSoloWarning).toBe(false);
  expect(next.panes[0].content).toBe("");
});
