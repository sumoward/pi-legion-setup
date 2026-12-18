/**
 * Consent dialog handler for user confirmation prompts
 */

export class ConsentDialog {
  private stdin: NodeJS.ReadStream = process.stdin;
  
  async waitForConfirmation(prompt?: string, timeoutMs: number = 30000): Promise<string> {
    const responses: string[] = [];
    
    return new Promise((resolve) => {
      const handleData = () => {
        this.stdin.once("data", (chunk: Buffer) => {
          const line = chunk.toString("utf-8").trim();
          
          if (line.toLowerCase().includes("yes") || line.toLowerCase().includes("y")) {
            resolve(line);
          } else if (line.toLowerCase().includes("no") || line.toLowerCase().includes("n")) {
            resolve("");
          } else if (line.length > 0) {
            responses.push(line);
          }
        });
      };
      
      this.stdin.on("data", handleData);
      
      setTimeout(() => {
        this.stdin.removeListener("data", handleData as any);
        resolve(prompt ? "yes" : "");
      }, timeoutMs);
    });
  }

}
