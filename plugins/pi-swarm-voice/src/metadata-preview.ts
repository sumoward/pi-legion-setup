const connectionKeys = ["mode", "wslDistro", "wslUser", "sshHost", "tmuxSession"] as const;

interface Snapshot {
  settings: Record<(typeof connectionKeys)[number], string>;
  includePaneContent?: boolean;
  sessionRunning: boolean;
  activeTaskId: string;
  leadSoloWarning: boolean;
  leadSoloDetail: string;
  panes: {
    role: string;
    paneId: string;
    found: boolean;
    content: string;
    lineCount: number;
    capturedAt: string;
    previewAt?: string;
  }[];
}

export function preserveMetadataPreview(previous: Snapshot | null, next: Snapshot): void {
  if (!previous || next.includePaneContent !== false || !next.sessionRunning ||
      !connectionKeys.every((key) => next.settings[key] === previous.settings[key])) return;

  if (next.activeTaskId === previous.activeTaskId) {
    next.leadSoloWarning = previous.leadSoloWarning;
    next.leadSoloDetail = previous.leadSoloDetail;
  }

  for (const pane of next.panes) {
    const old = previous.panes.find((p) => p.found && p.role === pane.role && p.paneId === pane.paneId);
    if (!pane.found || !old) continue;
    pane.previewAt = previous.includePaneContent === false ? old.previewAt : old.capturedAt;
    pane.content = old.content;
    pane.lineCount = old.lineCount;
  }
}
