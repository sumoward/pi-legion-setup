import { describe, expect, test } from "bun:test";
import {
  deriveRepoSlugFromSpec,
  parseNaturalDispatch,
  parseSwarmClauses,
  sanitizeSlug,
  structuredSwarmCommands,
} from "./server.ts";

test("initializes only a free structured job and provides the separate lead command", () => {
  const repo = "abcdefghijklmnopqrstuvwxyz0123456789";
  const { taskId, init, next } = structuredSwarmCommands(repo, "Lead, plan. Worker one, build");
  expect(taskId).toBe("abcdefghijklmnopqrstuvwxyz01234");
  expect(init).toBe(`~/pi-swarm.sh job-init --plan "$HOME/code/${repo}.plan.json" "$HOME/code/${repo}" '${taskId}' free 0 'Lead, plan. Worker one, build'`);
  expect(next).toBe(`~/pi-swarm.sh delegate lead 'plan' '${taskId}'`);
});

test("uses an explicit lead assignment when the spec names no worker", () => {
  const spec = "Lead: compare rollback options without proposing an implementation";
  expect(parseSwarmClauses(spec).hasMultiRole).toBe(false);
  expect(structuredSwarmCommands("example", spec).next).toBe(
    "~/pi-swarm.sh delegate lead 'compare rollback options without proposing an implementation' 'example'",
  );
});

describe("Single-pane natural parser (preserved)", () => {
  test("routes worker one prefix", () => {
    const r = parseNaturalDispatch("worker one, run pytest", "lead");
    expect(r.target).toBe("worker1");
    expect(r.task).toBe("run pytest");
    expect(r.matchedPrefix).toBe(true);
  });

  test("defaults to lead without prefix", () => {
    const r = parseNaturalDispatch("summarize git log", "lead");
    expect(r.target).toBe("lead");
    expect(r.matchedPrefix).toBe(false);
  });
});

describe("Swarm Task Mode clause parser (Option B)", () => {
  test("extracts multi-role clauses for direct fan-out", () => {
    const spec =
      "Lead, plan a tiny CLI that summarizes file stats. Worker one, build it in Python stdlib with unittest. Worker two, review the diff and write README examples. Shell, run tests.";
    const parsed = parseSwarmClauses(spec);
    expect(parsed.hasMultiRole).toBe(true);
    expect(parsed.lead).toContain("plan a tiny CLI");
    expect(parsed.worker1).toContain("build it in Python stdlib");
    expect(parsed.worker2).toContain("review the diff");
    expect(parsed.shell).toContain("run tests");
  });

  test("falls back to lead-driven when no worker clauses exist", () => {
    const spec = "Build a tiny Python CLI that counts lines and words in markdown files with tests and README.";
    const parsed = parseSwarmClauses(spec);
    expect(parsed.hasMultiRole).toBe(false);
  });

  test("derives safe repo slug and strips trailing hyphens after 40-char truncation", () => {
    const slug = deriveRepoSlugFromSpec("Build a markdown word counter CLI!");
    expect(slug).toMatch(/^swarm-[a-z0-9-]+$/);
    expect(slug.length).toBeLessThanOrEqual(40);

    const longSlug = sanitizeSlug("abcdefghijklmnopqrstuvwxyz0123456789----extra-words");
    expect(longSlug.length).toBeLessThanOrEqual(40);
    expect(longSlug.endsWith("-")).toBe(false);
  });
});
