// AI Radar client: mark-as-read on open, podcast player (lock-screen + steering-wheel controls,
// resume position, chapters), optional offline save. No build step.
(() => {
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  const fmt = (s) => { s = Math.max(0, Math.floor(s || 0)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };

  // Opening an article marks it read (fire-and-forget; works even as the tab switches away).
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-read]");
    if (a && navigator.sendBeacon) navigator.sendBeacon(`/items/${a.dataset.read}/read`);
  });

  if ("serviceWorker" in navigator && window.isSecureContext) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  function initPlayer() {
    const root = document.getElementById("player");
    if (!root || root.dataset.ready) return;
    root.dataset.ready = "1";
    const audio = document.getElementById("audio");
    const seek = document.getElementById("seek");
    const tNow = document.getElementById("t-now");
    const nowCh = document.getElementById("now-chapter");
    const items = [...document.querySelectorAll("#chapter-list li")];
    const chapters = JSON.parse(root.dataset.chapters || "[]");
    const key = `radar:pos:${root.dataset.episode}`;
    let seeking = false;

    const chapterIndex = (t) => { let i = -1; chapters.forEach((c, j) => { if (c.start_s <= t + 0.25) i = j; }); return i; };
    const goChapter = (delta) => {
      const i = chapterIndex(audio.currentTime);
      // "previous" within the first 3s of a chapter goes to the one before, like a CD player
      const target = delta < 0 && i >= 0 && audio.currentTime - chapters[i].start_s > 3 ? i : i + delta;
      const c = chapters[Math.max(0, Math.min(chapters.length - 1, target))];
      if (c) audio.currentTime = c.start_s;
    };

    // Resume where you left off (e.g. after parking).
    const saved = parseFloat(store.get(key) || "0");
    audio.addEventListener("loadedmetadata", () => {
      seek.max = Math.floor(audio.duration || seek.max);
      if (saved > 5 && saved < audio.duration - 10) audio.currentTime = saved;
    });

    const rate = parseFloat(store.get("radar:rate") || "1");
    const rateBtns = [...document.querySelectorAll(".rates button")];
    const setRate = (r) => {
      audio.playbackRate = r; store.set("radar:rate", String(r));
      rateBtns.forEach((b) => b.classList.toggle("on", parseFloat(b.dataset.rate) === r));
    };
    setRate(rate);
    rateBtns.forEach((b) => b.addEventListener("click", () => setRate(parseFloat(b.dataset.rate))));

    document.getElementById("play").addEventListener("click", () => (audio.paused ? audio.play() : audio.pause()));
    document.getElementById("back").addEventListener("click", () => { audio.currentTime -= 15; });
    document.getElementById("fwd").addEventListener("click", () => { audio.currentTime += 30; });
    document.getElementById("prev").addEventListener("click", () => goChapter(-1));
    document.getElementById("next").addEventListener("click", () => goChapter(1));
    items.forEach((li) => li.querySelector(".ch-seek").addEventListener("click", () => {
      audio.currentTime = parseFloat(li.dataset.start); audio.play();
    }));
    seek.addEventListener("input", () => { seeking = true; tNow.textContent = fmt(seek.value); });
    seek.addEventListener("change", () => { audio.currentTime = parseFloat(seek.value); seeking = false; });

    let lastSaved = 0, lastIdx = -2;
    audio.addEventListener("timeupdate", () => {
      const t = audio.currentTime;
      if (!seeking) { seek.value = Math.floor(t); tNow.textContent = fmt(t); }
      if (Math.abs(t - lastSaved) > 5) { store.set(key, String(t)); lastSaved = t; }
      const i = chapterIndex(t);
      if (i !== lastIdx) {
        lastIdx = i;
        items.forEach((li, j) => li.classList.toggle("now", j === i));
        nowCh.textContent = i >= 0 ? chapters[i].title : "";
        if ("mediaSession" in navigator && i >= 0) {
          navigator.mediaSession.metadata = new MediaMetadata({
            title: chapters[i].title, artist: "AI Radar", album: root.dataset.title,
            artwork: [{ src: new URL("static/icon-512.png", document.baseURI).href, sizes: "512x512", type: "image/png" }],
          });
        }
      }
    });
    audio.addEventListener("play", () => root.classList.add("playing"));
    audio.addEventListener("pause", () => { root.classList.remove("playing"); store.set(key, String(audio.currentTime)); });
    audio.addEventListener("ended", () => store.set(key, "0"));

    // Lock screen, Bluetooth, CarPlay / Android Auto: next/previous jump between stories.
    if ("mediaSession" in navigator) {
      const ms = navigator.mediaSession;
      ms.metadata = new MediaMetadata({ title: root.dataset.title, artist: "AI Radar",
        artwork: [{ src: new URL("static/icon-512.png", document.baseURI).href, sizes: "512x512", type: "image/png" }] });
      const set = (a, h) => { try { ms.setActionHandler(a, h); } catch { /* unsupported action */ } };
      set("play", () => audio.play());
      set("pause", () => audio.pause());
      set("nexttrack", () => goChapter(1));
      set("previoustrack", () => goChapter(-1));
      set("seekforward", () => { audio.currentTime += 30; });
      set("seekbackward", () => { audio.currentTime -= 15; });
      set("seekto", (d) => { audio.currentTime = d.seekTime; });
    }

    // Offline save: only where a service worker can run (localhost or https).
    const saveBtn = document.getElementById("save-offline");
    if (saveBtn && "caches" in window && window.isSecureContext && navigator.serviceWorker) {
      const url = new URL(audio.getAttribute("src"), location.href).href;
      caches.open("radar-audio").then((c) => c.match(url)).then((hit) => {
        saveBtn.hidden = false;
        if (hit) { saveBtn.querySelector("span").textContent = "Saved offline"; saveBtn.disabled = true; }
      });
      saveBtn.addEventListener("click", async () => {
        saveBtn.disabled = true; saveBtn.querySelector("span").textContent = "Saving…";
        try {
          const c = await caches.open("radar-audio");
          await c.add(new Request(url, { cache: "no-store" }));
          saveBtn.querySelector("span").textContent = "Saved offline";
        } catch {
          saveBtn.disabled = false; saveBtn.querySelector("span").textContent = "Retry save";
        }
      });
    }
  }

  document.addEventListener("DOMContentLoaded", initPlayer);
  document.addEventListener("htmx:afterSettle", initPlayer);
})();

// Copy-to-clipboard buttons (feed URLs on the Listen page).
document.addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-copy]");
  if (!b) return;
  const text = document.getElementById(b.dataset.copy)?.textContent?.trim() || "";
  try { await navigator.clipboard.writeText(text); b.textContent = "Copied"; }
  catch {  // clipboard API needs https/localhost; fall back to selecting the text
    const r = document.createRange(); r.selectNodeContents(document.getElementById(b.dataset.copy));
    const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r); b.textContent = "Selected";
  }
  setTimeout(() => { b.textContent = "Copy"; }, 2000);
});
