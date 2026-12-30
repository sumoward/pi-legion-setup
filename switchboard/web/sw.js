"use strict";

/* Switchboard phone app (SB-21): a small service worker.
 *
 * It caches the page files only, so the page opens on a phone even
 * when the switchboard cannot be reached. A conversation is never
 * cached: only good answers for files in PAGE_FILES are stored, the
 * /ws socket is left untouched, and nothing else is written anywhere.
 *
 * An update replaces the old page on the next open: the cache is
 * versioned, activate deletes every older version, skipWaiting lets
 * the new worker take over at once and clients.claim hands existing
 * pages to it.
 *
 * Fetch is network-first: a fresh page wins when the gateway answers,
 * the cached copy is the fallback, and when neither exists the page
 * gets plain words saying the switchboard cannot be reached.
 */

const VERSION = "switchboard-v2";

// Page files only. No messages, no ledger, no conversation, no socket.
const PAGE_FILES = [
  "./",
  "./index.html",
  "./app.js",
  "./app.css",
  "./audio.js",
  "./mic-worklet.js",
  "./manifest.webmanifest",
  "./icon-192.png",
  "./icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(VERSION);
    await cache.addAll(PAGE_FILES);
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(
      keys.filter((key) => key.startsWith("switchboard-") && key !== VERSION).map((key) => caches.delete(key)));
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname === "/ws") return; // the call socket is never cached
  const isPageFile = !url.search && PAGE_FILES.some(
    (name) => new URL(name, self.location.href).href === url.href);
  event.respondWith((async () => {
    try {
      const fresh = await fetch(request);
      if (isPageFile && fresh.ok) { // an error never replaces the page
        const copy = fresh.clone();
        try { // a full disk must not cost the page we already have
          await (await caches.open(VERSION)).put(request, copy);
        } catch (err) { /* the older copy stays */ }
      }
      return fresh;
    } catch (err) {
      const cached = await caches.match(request, { ignoreSearch: true });
      if (cached) return cached;
      if (request.mode === "navigate") {
        const page = await caches.match("./index.html");
        if (page) return page;
      }
      return new Response(
        "You are offline — the switchboard cannot be reached.",
        { status: 503,
          headers: { "Content-Type": "text/plain; charset=utf-8" } });
    }
  })());
});