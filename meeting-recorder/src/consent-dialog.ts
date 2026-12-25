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

export async function requireTranscriptionConsent(dialog = new ConsentDialog()): Promise<void> {
  if (process.env.MEETING_TRANSCRIPTION_CONSENT === "yes") return;
  if (await dialog.waitForConfirmation() !== "yes") {
    throw new Error("Transcription consent is required. For already consented audio in non-interactive runs, set MEETING_TRANSCRIPTION_CONSENT=yes.");
  }
}
