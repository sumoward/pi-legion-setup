# Offline / prepper track (research + product)

Brian idea, 2026-12-20: Pi Swarm's free+local identity extends to
prepper/offline air-gapped AI — a machine that is genuinely useful
with no internet, no account, and no cloud, on hardware the user
already owns. This is a research/product track, not a pivot: the
coding swarm stays the core, offline knowledge is a second face of
the same local-first stack. No fear marketing.

## What exists (checked 2026-12-20)

- **Project N.O.M.A.D.** (Crosstalk Solutions, Apache-2.0): offline
  knowledge/AI server bundle — Kiwix (Wikipedia/medical/survival
  ZIMs), Ollama + Qdrant RAG, Kolibri education, ProtoMaps offline
  maps, Docker command center. x86-64, GPU-aware. Caveat: **zero
  auth by design**, explicitly not for internet exposure; LAN/
  physical-access trust model.
  https://github.com/Crosstalk-Solutions/project-nomad
- **Kiwix**: the ZIM offline-library standard (Wikipedia, WikiMed,
  Gutenberg, manuals); standalone `kiwix-serve` runs anywhere,
  including ARM. Content is the asset; the server is commodity.
- **"Survival LLM"** style products: mostly preloaded drives/boxes
  (PrepperDisk/Doom Box class, $199–699 in comparisons) selling
  curation + hardware, not novel models.

## Pi Swarm angle (differentiators)

1. **Auth by default** where N.O.M.A.D. has none: pairing codes,
   trust levels, tailnet-only inference (see MACHINE-LINKING.md).
2. **Machine linking on a local network**: several modest machines
   pool CPU/GPU/knowledge offline — the swarm story, air-gapped.
3. **Citations or it didn't happen**: local RAG over Kiwix/ZIM,
   maps, and manuals must cite sources inline; uncited medical/
   survival claims are labelled as model opinion.
4. **Low-power tiers**: hardware-tier model picks, battery/solar
   awareness in routing, graceful degradation to tiny models and
   read-only knowledge when power is scarce.
5. **No-account/no-cloud operation**: installer and updates work
   from local media (USB sneakernet update packs with checksums);
   zero telemetry, verifiable offline.
6. **User-friendly installer**: one-command setup per tier, content
   pack picker (sizes honest up front), first-run health check.

## Safety / liability

- Medical/survival content is reference material with citations,
  not advice; clear disclaimers, encourage professional help where
  available, never present model output as authoritative.
- Content packs carry source + date; stale medical guidance is a
  real risk — version and expiry labels on every pack.
- No fear marketing, no apocalypse branding; position as
  resilience, rural/off-grid, travel, education, data sovereignty.

## Monetization options (free OSS core stays free)

- Setup kits: preloaded encrypted USB/SSD content+model packs.
- Refurb hardware: tested ex-corporate laptops/mini-PCs, Pi Swarm
  preinstalled, honest tier labelling.
- Support, training, and update subscriptions (content refresh
  packs, model updates) — optional, never required to operate.
- Paid lead/cloud lanes remain optional escalation, as everywhere
  in Pi Swarm.

## Roadmap steps (queued, not started)

1. Offline mode flag: prove swarm + dashboard + ledger run with
   networking disabled; document every accidental network call.
2. Kiwix/ZIM integration: local library service + RAG with
   citations over a small starter pack.
3. Low-power profile: battery/solar-aware routing (machines.py
   already scores it), model/context degradation ladder.
4. Installer + USB update pack with checksums/signatures.
5. Compare-and-borrow review of N.O.M.A.D. modules under their
   licences; do not fork the bundle wholesale.

## Competitor borrow list (respect licences; borrow ideas, not content)

- **Project N.O.M.A.D.**: command-center bundle pattern — Kiwix,
  Kolibri, ProtoMaps, Ollama+Qdrant, CyberChef — hardware
  tiers/benchmarking, LAN browser access. Improve on its no-auth
  caveat with pairing/trust (machines.py).
- **Kiwix**: ZIM content packs, `kiwix-serve`, hotspot mode.
- **Internet-in-a-Box**: Wi-Fi learning-hub model for a room/
  community, not just one user.
- **Survival LLM**: cited passages, source-licence tracking, bring-
  your-own files, hardware-based model choice, safety eval that
  drops unsafe small models, simple installer.
- **Commercial USBs (PortableMind/Docket/DrAcher class)**:
  plug-and-run, encryption, voice/vision, maps/GPS, Faraday-bag
  kits, update packs — the packaging bar, at OSS-core prices.
- **Prepper Disk**: Raspberry Pi Wi-Fi library appliance shape.

**Pi Swarm differentiator:** multi-agent build/repair/organise
(not just chat over documents), machine linking across whatever
hardware is present, and ledger/eval evidence for what the local
models can actually do. Licence rule: reuse code/content only
within its licence (Apache/MIT/CC as applicable), attribute, and
never copy commercial content packs.
