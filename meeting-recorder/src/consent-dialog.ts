import { createInterface } from "node:readline";

export class ConsentDialog {
  constructor(
    private readonly input: NodeJS.ReadableStream & { isTTY?: boolean } = process.stdin,
    private readonly output: NodeJS.WritableStream = process.stderr,
  ) {}

  async waitForConfirmation(prompt = "Do all participants consent to transcription?", timeoutMs = 30_000): Promise<string> {
    if (!this.input.isTTY) return "";
    const terminal = createInterface({ input: this.input, output: this.output });
    return new Promise((resolve) => {
      const timer = setTimeout(() => terminal.close(), timeoutMs);
      terminal.once("close", () => {
        clearTimeout(timer);
        resolve("");
      });
      terminal.question(`${prompt} [y/N] `, (answer) => {
        resolve(/^(y|yes)$/i.test(answer.trim()) ? "yes" : "");
        terminal.close();
      });
    });
  }
}

export class TranscriptionConsentError extends Error {
  constructor() {
    super("Transcription consent is required. For already consented audio in non-interactive runs, set MEETING_TRANSCRIPTION_CONSENT=yes.");
  }
}

export async function requireTranscriptionConsent(dialog = new ConsentDialog(), filename?: string): Promise<void> {
  if (process.env.MEETING_TRANSCRIPTION_CONSENT === "yes") return;
  const name = filename === undefined ? undefined : JSON.stringify(filename)
    .replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, (char) => `\\u{${char.codePointAt(0)!.toString(16)}}`);
  const prompt = name === undefined ? undefined : `Do all participants consent to transcription of ${name}?`;
  if (await dialog.waitForConfirmation(prompt) !== "yes") {
    throw new TranscriptionConsentError();
  }
}
