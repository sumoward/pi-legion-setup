import { readFileSync } from "node:fs";
import { expect, test } from "vitest";

function readExample(name: string) {
  return JSON.parse(readFileSync(new URL(name, import.meta.url), "utf8"));
}

test("installed WSL template supports the same Basalt model used for autostart", () => {
  const { providers } = readExample("./models.wsl.json");
  const example = readExample("./models.basalt.example.json").providers.basalt;
  expect(providers.basalt).toEqual(example);
});

test("Basalt example pins the permission system installed by setup", () => {
  const { packages } = readExample("./settings.basalt.example.json");
  expect(packages.filter((source: string) => source.startsWith("npm:@gotgenes/pi-permission-system")))
    .toEqual(["npm:@gotgenes/pi-permission-system@58.1.0"]);
});

test("Basalt example preserves the Pi model field types and selects a loopback model", () => {
  const { providers } = readExample("./models.basalt.example.json");
  const { defaultProvider, defaultModel } = readExample("./settings.basalt.example.json");
  expect(defaultProvider).toBe("basalt");
  expect(providers[defaultProvider].baseUrl).toBe("http://127.0.0.1:8080/v1");
  expect(providers[defaultProvider].models).toContainEqual(expect.objectContaining({ id: defaultModel }));
  expect(providers.moonshot.apiKey).toBe("$MOONSHOT_API_KEY");
  expect(providers.moonshot.authHeader).toBe(true);
  for (const provider of Object.values(providers) as Array<{ models: Array<{ maxTokens: number; contextWindow: number }> }>) {
    for (const model of provider.models) {
      expect(Number.isInteger(model.maxTokens)).toBe(true);
      expect(model.maxTokens).toBeGreaterThan(0);
      expect(model.maxTokens).toBeLessThanOrEqual(model.contextWindow);
    }
  }
});
