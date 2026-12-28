export function sanitizeSlug(raw: string, fallback = "swarm-job"): string {
  const cleaned = raw
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 40)
    .replace(/-+$/, "");
  return cleaned || fallback;
}

export function deriveRepoSlugFromSpec(spec: string): string {
  const words = spec
    .toLowerCase()
    .replace(/[^a-z0-9\s]+/g, " ")
    .split(/\s+/)
    .filter(
      (w) =>
        w.length >= 3 &&
        ![
          "lead",
          "worker",
          "worker1",
          "worker2",
          "one",
          "two",
          "shell",
          "plan",
          "build",
          "create",
          "make",
          "write",
          "tiny",
          "small",
          "the",
          "and",
          "with",
          "for",
          "that",
          "this",
          "from",
          "into",
          "only",
          "python",
          "stdlib",
          "tests",
          "review",
          "diff",
          "readme",
        ].includes(w)
    )
    .slice(0, 3);
  const base = words.length > 0 ? `swarm-${words.join("-")}` : `swarm-${new Date().toISOString().slice(5, 10)}`;
  return sanitizeSlug(base);
}
