export class RefreshCache<T> {
  private revision = 0;
  private mutations = 0;
  private readonly snapshots = new Map<string, { expires: number; value: T }>();
  private readonly inFlight = new Map<string, Promise<T>>();

  constructor(private readonly ttlMs = 2000, private readonly now = Date.now) {}

  read(key: string, load: () => Promise<T>): Promise<T> {
    if (this.mutations > 0) return load();
    const now = this.now();
    for (const [snapshotKey, snapshot] of this.snapshots) {
      if (snapshot.expires <= now) this.snapshots.delete(snapshotKey);
    }
    const cached = this.snapshots.get(key);
    if (cached) return Promise.resolve(cached.value);
    const pending = this.inFlight.get(key);
    if (pending) return pending;

    const revision = this.revision;
    const refresh = Promise.resolve().then(load).then((value) => {
      if (revision === this.revision) {
        this.snapshots.set(key, { expires: this.now() + this.ttlMs, value });
      }
      return value;
    }).finally(() => {
      if (this.inFlight.get(key) === refresh) this.inFlight.delete(key);
    });
    this.inFlight.set(key, refresh);
    return refresh;
  }

  invalidate(): void {
    this.revision++;
    this.snapshots.clear();
    this.inFlight.clear();
  }

  async mutate<R>(runLive: () => Promise<R>): Promise<R> {
    this.invalidate();
    this.mutations++;
    try {
      return await runLive();
    } finally {
      this.mutations--;
      this.invalidate();
    }
  }
}
