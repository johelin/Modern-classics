// Shelf — client. No build step, no framework.

const SERIES = [
  { id: "all", label: "All series" },
  { id: "Penguin Classics", label: "Penguin Classics", short: "Classics", var: "--pc" },
  { id: "Penguin Modern Classics", label: "Modern Classics", short: "Modern", var: "--pmc" },
  { id: "Vintage Classics", label: "Vintage Classics", short: "Vintage", var: "--vc" },
];

const STATUSES = [
  { id: "all", label: "Everything" },
  { id: "owned", label: "Owned", test: b => b.owned },
  { id: "missing", label: "Missing", test: b => !b.owned },
  { id: "wishlist", label: "Wishlist", test: b => b.wishlist },
  { id: "reading", label: "Reading", test: b => b.read_state === "reading" },
  { id: "read", label: "Read", test: b => b.read_state === "read" },
  { id: "rated", label: "Rated", test: b => b.rating > 0 },
];

const ICON = {
  check: '<svg viewBox="0 0 24 24"><path d="M20 6 9 17l-5-5"/></svg>',
  plus: '<svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>',
  heart: '<svg viewBox="0 0 24 24"><path d="M12 20s-7-4.4-9.2-9A5 5 0 0 1 12 5.6 5 5 0 0 1 21.2 11c-2.2 4.6-9.2 9-9.2 9Z"/></svg>',
  star: '<svg viewBox="0 0 24 24"><path d="m12 2.8 2.8 5.8 6.3.9-4.6 4.4 1.1 6.3L12 17.2l-5.6 3 1.1-6.3L2.9 9.5l6.3-.9Z"/></svg>',
  book: '<svg viewBox="0 0 24 24"><path d="M4 19.5V5a2 2 0 0 1 2-2h14v16H6.5A2.5 2.5 0 0 0 4 21.5 2.5 2.5 0 0 0 6.5 24H20"/></svg>',
};

// ------------------------------------------------------------------ state

const prefs = JSON.parse(localStorage.getItem("shelf:prefs") || "{}");
const state = {
  books: [],
  // Selected series ids; empty means "All". Older prefs stored a single string.
  series: new Set(Array.isArray(prefs.series) ? prefs.series : prefs.series && prefs.series !== "all" ? [prefs.series] : []),
  status: prefs.status ?? "all",
  sort: prefs.sort ?? "author",
  sortDir: prefs.sortDir === "desc" ? "desc" : "asc",
  view: prefs.view ?? "grid",
  photos: prefs.photos ?? true,
  q: "",
  author: "",
};
const savePrefs = () => {
  const { status, sort, sortDir, view, photos } = state;
  const series = [...state.series];
  localStorage.setItem("shelf:prefs", JSON.stringify({ series, status, sort, sortDir, view, photos }));
};

const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const byId = id => state.books.find(b => b.id === id);
const fmtYear = y => (y == null ? "" : y < 0 ? `${-y} BC` : String(y));
const seriesVar = s => SERIES.find(x => x.id === s)?.var ?? "--muted";
const hue = str => [...str].reduce((h, c) => (h * 31 + c.charCodeAt(0)) >>> 0, 7) % 360;
const collator = new Intl.Collator("en", { sensitivity: "base", ignorePunctuation: true });
const lastName = a => a.split(" ").at(-1);
const norm = s => s.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase();

// ------------------------------------------------------------------ api

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    const msg = typeof err.detail === "string" ? err.detail : `Request failed (${res.status})`;
    throw Object.assign(new Error(msg), { status: res.status });
  }
  return res.status === 204 ? null : res.json();
}

async function patchBook(id, changes, { undoable = false, message } = {}) {
  const before = { ...byId(id) };
  try {
    const updated = await api(`/api/books/${id}`, { method: "PATCH", body: changes });
    Object.assign(byId(id), updated);
    refresh(id);
    if (message) {
      const undo = undoable ? () => {
        const revert = Object.fromEntries(Object.keys(changes).map(k => [k, before[k]]));
        if ("owned" in changes) {
          revert.wishlist = before.wishlist;
          revert.acquired_at = before.acquired_at; // keep the original "Since" date
        }
        patchBook(id, revert);
      } : null;
      toast(message, undo);
    }
    return updated;
  } catch (e) {
    toast(e.message);
  }
}

// ------------------------------------------------------------------ rendering

function coverHTML(b) {
  const imprint = { "Penguin Classics": "Classics", "Penguin Modern Classics": "Modern Classics", "Vintage Classics": "Vintage Classics" }[b.series];
  const img = state.photos && b.cover_url
    ? `<img src="${esc(b.cover_url)}" alt="" loading="lazy" decoding="async" onload="this.classList.add('loaded')" onerror="this.remove()">`
    : "";
  return `
    <div class="cover" data-series="${esc(b.series)}" style="--h:${hue(b.title + b.author)}">
      <div class="cover-type" aria-hidden="true">
        <div class="ct-art"></div>
        <div class="ct-text">
          <div class="ct-author">${esc(b.author)}</div>
          <div class="ct-title">${esc(b.title)}</div>
        </div>
        <div class="ct-imprint">${imprint}</div>
      </div>
      ${img}
    </div>`;
}

// Ratings go from 0 (not rated) to 5 in quarter stars: 4.25, 3.5, 4.75…
const RATING_STEP = 0.25;
const fmtRating = r => (r ? String(+Number(r).toFixed(2)) : "");
const STAR_ROW = '<svg viewBox="2 2 20 20"><path d="m12 2.8 2.8 5.8 6.3.9-4.6 4.4 1.1 6.3L12 17.2l-5.6 3 1.1-6.3L2.9 9.5l6.3-.9Z"/></svg>'.repeat(5);

function starsHTML(rating, { size = "", label = "" } = {}) {
  const text = rating ? `${fmtRating(rating)} out of 5` : "Not rated";
  return `<span class="rating"><span class="stars ${size}" data-stars data-rating="${rating}" style="--r:${rating}"
      role="slider" tabindex="0" aria-label="Rating${label ? ` for ${esc(label)}` : ""}"
      aria-valuemin="0" aria-valuemax="5" aria-valuenow="${rating}" aria-valuetext="${text}"
      title="${rating ? `${fmtRating(rating)} / 5 · ` : ""}Click part of a star to rate in quarters">
      <span class="stars-row stars-empty" aria-hidden="true">${STAR_ROW}</span>
      <span class="stars-row stars-full" aria-hidden="true">${STAR_ROW}</span>
    </span><span class="rating-value">${fmtRating(rating)}</span></span>`;
}

// The rating under the pointer: each star is split into quarters.
function ratingAt(starsEl, clientX) {
  const rect = starsEl.getBoundingClientRect();
  const quarters = Math.ceil(((clientX - rect.left) / rect.width) * 5 / RATING_STEP);
  return Math.min(5, Math.max(RATING_STEP, quarters * RATING_STEP));
}

function showRating(starsEl, value) {
  starsEl.style.setProperty("--r", value);
  const label = starsEl.parentElement.querySelector(".rating-value");
  if (label) label.textContent = fmtRating(value);
}

const bookIdFor = el => Number(el.closest(".book")?.dataset.id ?? $("#detail").dataset.id);

// Clicking the current rating again clears it.
function rateFromClick(starsEl, e) {
  const id = bookIdFor(starsEl);
  const value = ratingAt(starsEl, e.clientX);
  patchBook(id, { rating: value === byId(id).rating ? 0 : value });
}

// Hover preview.
document.addEventListener("pointermove", e => {
  const s = e.target.closest?.("[data-stars]");
  if (s && e.pointerType !== "touch") showRating(s, ratingAt(s, e.clientX));
});
document.addEventListener("pointerout", e => {
  const s = e.target.closest?.("[data-stars]");
  if (s && !s.contains(e.relatedTarget)) showRating(s, Number(s.dataset.rating));
});

// Keyboard: arrows move a quarter star, Home/Delete clear, End gives 5.
const pendingRatings = new Map();
document.addEventListener("keydown", e => {
  const s = e.target.closest?.("[data-stars]");
  if (!s) return;
  const current = Number(s.style.getPropertyValue("--r")) || 0;
  const next = {
    ArrowRight: current + RATING_STEP, ArrowUp: current + RATING_STEP,
    ArrowLeft: current - RATING_STEP, ArrowDown: current - RATING_STEP,
    Home: 0, Delete: 0, Backspace: 0, End: 5,
  }[e.key];
  if (next === undefined) return;
  e.preventDefault();
  e.stopPropagation();
  const value = Math.min(5, Math.max(0, next));
  showRating(s, value);
  s.setAttribute("aria-valuenow", value);
  s.setAttribute("aria-valuetext", value ? `${fmtRating(value)} out of 5` : "Not rated");
  const id = bookIdFor(s);
  const inDetail = !!s.closest("#detail");
  clearTimeout(pendingRatings.get(id));
  pendingRatings.set(id, setTimeout(async () => {
    pendingRatings.delete(id);
    await patchBook(id, { rating: value });
    // The re-render replaced the element; keep keyboard focus on the stars.
    (inDetail ? $("#detail [data-stars]") : document.querySelector(`.book[data-id="${id}"] [data-stars]`))?.focus();
  }, 450));
}, true);

const LANGUAGES = [{ id: "sv", label: "Swedish" }, { id: "en", label: "English" }];
const languageLabel = id => LANGUAGES.find(l => l.id === id)?.label;

function bookHTML(b) {
  const badge = b.owned
    ? `<span class="badge owned">${ICON.check}${b.read_state === "read" ? "Read" : "Owned"}</span>`
    : b.read_state === "read" ? `<span class="badge read">Read</span>`
    : b.read_state === "reading" ? `<span class="badge reading">Reading</span>` : "";
  return `
    <article class="book" data-id="${b.id}" style="view-transition-name: b${b.id}">
      ${badge}
      <button class="book-open" type="button" aria-label="Open ${esc(b.title)}">
        ${coverHTML(b)}
        <div class="book-meta">
          <div class="book-title">${esc(b.title)}</div>
          <div class="book-author"><span class="author-link" role="link" tabindex="0" data-author="${esc(b.author)}" title="Show all books by ${esc(b.author)}">${esc(b.author)}</span></div>
          <div class="book-year">${fmtYear(b.year)}</div>
          ${b.language ? `<span class="lang-tag">${languageLabel(b.language)}</span>` : ""}
        </div>
      </button>
      <div class="book-foot">
        ${starsHTML(b.rating, { label: b.title })}
        <div class="quick">
          <button class="wish ${b.wishlist ? "is-wish" : ""}" data-act="wish" title="${b.wishlist ? "Remove from wishlist" : "Add to wishlist"}" aria-pressed="${b.wishlist}">${ICON.heart}</button>
          <button class="own ${b.owned ? "is-owned" : ""}" data-act="own" title="${b.owned ? "Mark as not owned" : "Mark as owned"}" aria-pressed="${b.owned}">${b.owned ? ICON.check : ICON.plus}</button>
        </div>
      </div>
    </article>`;
}

function filtered() {
  const q = norm(state.q.trim());
  const status = STATUSES.find(s => s.id === state.status);
  const list = state.books.filter(b =>
    (!state.author || b.author === state.author) &&
    (!state.series.size || state.series.has(b.series)) &&
    (!status.test || status.test(b)) &&
    (!q || norm(`${b.title} ${b.author} ${b.year ?? ""}`).includes(q))
  );
  const cmp = {
    author: (a, b) => collator.compare(lastName(a.author), lastName(b.author)) || (a.year ?? 0) - (b.year ?? 0),
    title: (a, b) => collator.compare(a.title.replace(/^(the|a|an) /i, ""), b.title.replace(/^(the|a|an) /i, "")),
    year: (a, b) => (a.year ?? 9999) - (b.year ?? 9999),
    rating: (a, b) => b.rating - a.rating || collator.compare(a.title, b.title),
    pages: (a, b) => a.pages - b.pages || collator.compare(a.title, b.title),
    acquired: (a, b) => (b.acquired_at ?? "").localeCompare(a.acquired_at ?? "") || collator.compare(a.title, b.title),
  }[state.sort];
  if (state.sort === "pages") {
    // Books without a page count always go last, in either direction.
    const known = list.filter(b => b.pages != null).sort(cmp);
    const unknown = list.filter(b => b.pages == null).sort((a, b) => collator.compare(a.title, b.title));
    return [...(state.sortDir === "desc" ? known.reverse() : known), ...unknown];
  }
  list.sort(cmp);
  return state.sortDir === "desc" ? list.reverse() : list;
}

function renderStats() {
  const all = state.books;
  const owned = all.filter(b => b.owned);
  const pct = all.length ? Math.round((owned.length / all.length) * 100) : 0;
  const read = all.filter(b => b.read_state === "read").length;
  const reading = all.filter(b => b.read_state === "reading").length;
  const rated = all.filter(b => b.rating > 0);
  const avg = rated.length ? String(+(rated.reduce((s, b) => s + b.rating, 0) / rated.length).toFixed(2)) : "—";
  const wish = all.filter(b => b.wishlist).length;
  const C = 2 * Math.PI * 52;

  const seriesTiles = SERIES.slice(1).map(s => {
    const inS = all.filter(b => b.series === s.id);
    const o = inS.filter(b => b.owned).length;
    const p = inS.length ? (o / inS.length) * 100 : 0;
    return `
      <button class="tile tile-series" data-series="${s.id}" aria-pressed="${state.series.has(s.id)}" title="Show ${s.label}">
        <div class="tile-row"><span class="tile-label"><span class="dot"></span>${s.label}</span><span class="tile-label">${Math.round(p)}%</span></div>
        <div class="tile-value">${o}<small>/ ${inS.length}</small></div>
        <div class="meter" style="--p:${p}%"><i></i></div>
      </button>`;
  }).join("");

  $("#stats").innerHTML = `
    <div class="tile tile-main">
      <span class="tile-label">Collection</span>
      <div class="ring">
        <svg viewBox="0 0 120 120"><circle class="track" cx="60" cy="60" r="52"/><circle class="bar" cx="60" cy="60" r="52" style="stroke-dasharray:${C};stroke-dashoffset:${C * (1 - pct / 100)}"/></svg>
        <div class="ring-label"><strong>${pct}%</strong><span>${owned.length} of ${all.length} owned</span></div>
      </div>
    </div>
    ${seriesTiles}
    <div class="tile-group">
    <button class="tile tile-small tile-accent" data-status="wishlist" aria-pressed="${state.status === "wishlist"}"><span class="tile-label">Wishlist</span><div class="tile-value">${wish}</div></button>
    <button class="tile tile-small" data-status="reading" aria-pressed="${state.status === "reading"}"><span class="tile-label">Reading</span><div class="tile-value">${reading}</div></button>
    <button class="tile tile-small" data-status="read" aria-pressed="${state.status === "read"}"><span class="tile-label">Read</span><div class="tile-value">${read}</div></button>
    <button class="tile tile-small" data-status="rated" aria-pressed="${state.status === "rated"}"><span class="tile-label">Avg. rating</span><div class="tile-value">${avg}<small>★ · ${rated.length} rated</small></div></button>
    </div>
  `;

  $("#lede").textContent = owned.length
    ? `${owned.length} on the shelf, ${all.length - owned.length} still out there. ${read} read so far.`
    : `${all.length} titles across Penguin Classics, Penguin Modern Classics and Vintage Classics. Mark what you own, rate what you've read.`;
}

function renderControls() {
  const counts = Object.fromEntries(SERIES.map(s => [s.id, s.id === "all" ? state.books.length : state.books.filter(b => b.series === s.id).length]));
  $("#series-tabs").innerHTML = SERIES.map(s =>
    `<button role="tab" data-series="${s.id}" aria-selected="${s.id === "all" ? !state.series.size : state.series.has(s.id)}">${s.label}<span class="count">${counts[s.id]}</span></button>`
  ).join("");
  $("#status-chips").innerHTML = STATUSES.map(s =>
    `<button class="chip" data-status="${s.id}" aria-pressed="${state.status === s.id}">${s.label}</button>`
  ).join("");
  $("#author-filter").innerHTML = state.author
    ? `<button type="button" class="chip" id="clear-author" aria-label="Clear author filter">Author: ${esc(state.author)} ✕</button>`
    : "";
  $("#sort").value = state.sort;
  const dir = $("#sort-dir");
  dir.textContent = state.sortDir === "desc" ? "↓" : "↑";
  dir.title = dir.ariaLabel = state.sortDir === "desc" ? "Descending (click for ascending)" : "Ascending (click for descending)";
  document.querySelectorAll(".view-toggle button").forEach(b => b.setAttribute("aria-pressed", b.dataset.view === state.view));
  $("#photo-covers").checked = state.photos;
}

function renderBooks() {
  const list = filtered();
  const grid = $("#books");
  grid.className = `books ${state.view}${state.sort === "year" ? " sort-year" : ""}`;
  grid.innerHTML = list.map(bookHTML).join("");
  $("#empty").hidden = list.length > 0;
  const owned = list.filter(b => b.owned).length;
  $("#result-count").textContent = `${list.length} book${list.length === 1 ? "" : "s"} · ${owned} owned`;
  observeCovers();
  observePages();
}

function render({ animate = false } = {}) {
  const run = () => { renderControls(); renderStats(); renderBooks(); };
  if (animate && document.startViewTransition && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
    document.startViewTransition(run);
  } else run();
}

// Re-render one book in place (keeps scroll and focus), plus stats.
function refresh(id) {
  const b = byId(id);
  const el = document.querySelector(`.book[data-id="${id}"]`);
  const stillVisible = filtered().some(x => x.id === id);
  if (el && stillVisible) {
    const tmp = document.createElement("div");
    tmp.innerHTML = bookHTML(b);
    el.replaceWith(tmp.firstElementChild);
  } else if (el && !stillVisible) {
    el.remove();
  }
  renderStats();
  renderControls();
  const list = filtered();
  $("#result-count").textContent = `${list.length} book${list.length === 1 ? "" : "s"} · ${list.filter(x => x.owned).length} owned`;
  $("#empty").hidden = list.length > 0;
  if ($("#detail").open && Number($("#detail").dataset.id) === id) renderDetail(b);
  observeCovers();
  observePages();
}

// ------------------------------------------------------------------ covers

const coverQueue = [];
let coverActive = 0;
const coverObserver = new IntersectionObserver(entries => {
  for (const e of entries) {
    if (!e.isIntersecting) continue;
    coverObserver.unobserve(e.target);
    const id = Number(e.target.dataset.id);
    if (!coverQueue.includes(id)) coverQueue.push(id);
  }
  pumpCovers();
}, { rootMargin: "400px" });

function observeCovers() {
  if (!state.photos) return;
  document.querySelectorAll(".book").forEach(el => {
    const b = byId(Number(el.dataset.id));
    if (b && !b.cover_checked) coverObserver.observe(el);
  });
}

async function pumpCovers() {
  while (coverActive < 3 && coverQueue.length) {
    const id = coverQueue.shift();
    coverActive++;
    api(`/api/books/${id}/cover`, { method: "POST" })
      .then(updated => {
        const b = byId(id);
        if (!b || !updated.cover_checked) return;
        Object.assign(b, updated);
        showPages(b);
        if (updated.cover_url) {
          document.querySelectorAll(`.book[data-id="${id}"] .cover, #detail[data-id="${id}"] .cover`).forEach(c => {
            if (c.querySelector("img")) return;
            c.insertAdjacentHTML("beforeend", `<img src="${esc(updated.cover_url)}" alt="" decoding="async" onload="this.classList.add('loaded')" onerror="this.remove()">`);
          });
        }
      })
      .catch(() => {})
      .finally(() => { coverActive--; pumpCovers(); });
  }
}

// ------------------------------------------------------------------ page counts
// Looked up once per book, separately from covers, so books whose cover was
// found before page counts existed get one too. Typed counts are never replaced.

const pageQueue = [];
let pageActive = 0;
const needsPages = b => Boolean(b) && b.pages == null && !b.pages_checked;
const pagesHTML = b => (b.pages ? `<span class="meta-line">${b.pages} pages</span>` : "");
const pageObserver = new IntersectionObserver(entries => {
  for (const e of entries) {
    if (!e.isIntersecting) continue;
    pageObserver.unobserve(e.target);
    const id = Number(e.target.dataset.id);
    if (!pageQueue.includes(id)) pageQueue.push(id);
  }
  pumpPages();
}, { rootMargin: "400px" });

function observePages() {
  document.querySelectorAll(".book").forEach(el => {
    if (needsPages(byId(Number(el.dataset.id)))) pageObserver.observe(el);
  });
}

// Update only the page count in an open dialog, so an edit in progress is kept.
function showPages(b) {
  if (Number($("#detail").dataset.id) !== b.id) return;
  const slot = $("#detail-pages");
  if (slot) slot.innerHTML = pagesHTML(b);
  const input = $("#edit-form [name=pages]");
  if (input && b.pages && !input.value && document.activeElement !== input) input.value = b.pages;
}

async function pumpPages() {
  while (pageActive < 2 && pageQueue.length) {
    const id = pageQueue.shift();
    if (!needsPages(byId(id))) continue;
    pageActive++;
    api(`/api/books/${id}/pages`, { method: "POST" })
      .then(updated => {
        const b = byId(id);
        if (!b) return;
        b.pages = updated.pages;
        b.pages_checked = updated.pages_checked;
        showPages(b);
      })
      .catch(() => {})
      .finally(() => { pageActive--; pumpPages(); });
  }
}

// ------------------------------------------------------------------ detail

function renderDetail(b) {
  const d = $("#detail");
  d.dataset.id = b.id;
  const acquired = b.acquired_at ? new Date(b.acquired_at).toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" }) : null;
  const notes = $("#notes")?.matches(":focus") ? $("#notes").value : b.notes; // don't clobber typing
  $("#detail-body").innerHTML = `
    <div class="detail-side">
      ${coverHTML(b)}
      <button type="button" class="btn btn-ghost btn-block" id="choose-cover">${b.cover_choice ? "Change cover" : "Choose cover"}</button>
    </div>
    <div class="detail-main">
      <div>
        <span class="pill" style="--c:var(${seriesVar(b.series)})"><span class="dot"></span>${esc(b.series)}${b.year != null ? ` · ${fmtYear(b.year)}` : ""}</span>
        <h2 style="margin-top:.9rem">${esc(b.title)}</h2>
        <p class="by"><button type="button" class="author-link" data-author="${esc(b.author)}" title="Show all books by ${esc(b.author)}">${esc(b.author)}</button></p>
        <p class="by-pages"><span id="detail-pages">${pagesHTML(b)}</span></p>
      </div>

      <div class="toggles">
        <label class="toggle-card"><span><strong>In my collection</strong><small>${acquired ? `Since ${acquired}` : "Not yet"}</small></span><input class="switch" type="checkbox" data-field="owned" ${b.owned ? "checked" : ""}></label>
        <label class="toggle-card"><span><strong>Wishlist</strong><small>Keep an eye out</small></span><input class="switch" type="checkbox" data-field="wishlist" ${b.wishlist ? "checked" : ""}></label>
      </div>

      <div>
        <div class="field-label">Reading</div>
        <div class="segmented" role="tablist">
          ${["unread", "reading", "read"].map(s => `<button type="button" data-read="${s}" aria-selected="${b.read_state === s}">${s[0].toUpperCase() + s.slice(1)}</button>`).join("")}
        </div>
      </div>

      <div>
        <div class="field-label">Read in</div>
        <div class="segmented" role="group" aria-label="Language you read it in">
          ${LANGUAGES.map(l => `<button type="button" data-lang="${l.id}" aria-pressed="${b.language === l.id}">${l.label}</button>`).join("")}
        </div>
      </div>

      <div>
        <div class="field-label">Your rating</div>
        ${starsHTML(b.rating, { size: "lg", label: b.title })}
      </div>

      <div>
        <div class="field-label">Notes <span class="saved-hint" id="saved-hint">Saved</span></div>
        <textarea id="notes" maxlength="10000" placeholder="Edition, where you found it, what you thought…">${esc(notes)}</textarea>
      </div>

      <details class="edit">
        <summary>Edit details</summary>
        <form class="form" id="edit-form">
          <label>Title<input name="title" value="${esc(b.title)}" required></label>
          <label>Author<input name="author" value="${esc(b.author)}" required></label>
          <div class="form-row">
            <label>Series<select name="series">${SERIES.slice(1).map(s => `<option ${s.id === b.series ? "selected" : ""}>${s.id}</option>`).join("")}</select></label>
            <label>Year<input name="year" type="number" value="${b.year ?? ""}"></label>
          </div>
          <label>Pages<input name="pages" type="number" min="1" max="100000" value="${b.pages ?? ""}" placeholder="Unknown"></label>
          <button class="btn btn-ghost" type="submit">Save details</button>
        </form>
      </details>

      <div class="detail-actions">
        <span class="meta-line">${b.custom ? "Added by you" : "From the starter list"}</span>
        <button class="btn btn-danger" type="button" id="delete-book">Remove from list</button>
      </div>
    </div>`;

  if (state.photos && !b.cover_checked) { coverQueue.unshift(b.id); pumpCovers(); }
  if (needsPages(b) && !pageQueue.includes(b.id)) { pageQueue.unshift(b.id); pumpPages(); }
}

function openDetail(id) {
  renderDetail(byId(id));
  rememberScroll();
  $("#detail").showModal();
}

let notesTimer;
$("#detail").addEventListener("input", e => {
  if (e.target.id !== "notes") return;
  clearTimeout(notesTimer);
  const id = Number($("#detail").dataset.id);
  const value = e.target.value;
  notesTimer = setTimeout(async () => {
    const updated = await api(`/api/books/${id}`, { method: "PATCH", body: { notes: value } }).catch(err => toast(err.message));
    if (!updated) return;
    Object.assign(byId(id), updated);
    const hint = $("#saved-hint");
    hint?.classList.add("show");
    setTimeout(() => hint?.classList.remove("show"), 1200);
  }, 500);
});

$("#detail").addEventListener("change", e => {
  const id = Number($("#detail").dataset.id);
  const field = e.target.dataset.field;
  if (field) patchBook(id, { [field]: e.target.checked });
});

$("#detail").addEventListener("click", async e => {
  const id = Number($("#detail").dataset.id);
  const b = byId(id);
  const stars = e.target.closest("[data-stars]");
  const read = e.target.closest("[data-read]");
  const lang = e.target.closest("[data-lang]");
  if (lang) {
    // Clicking the selected language again clears the tag.
    patchBook(id, { language: lang.dataset.lang === b.language ? null : lang.dataset.lang });
  } else if (stars) {
    rateFromClick(stars, e);
  } else if (read) {
    patchBook(id, { read_state: read.dataset.read });
  } else if (e.target.closest("#choose-cover")) {
    openCoverPicker(b);
  } else if (e.target.closest("#delete-book")) {
    if (!confirm(`Remove “${b.title}” from your list? Your rating and notes for it will be lost.`)) return;
    try {
      await api(`/api/books/${id}`, { method: "DELETE" });
    } catch (err) {
      toast(err.message);
      return;
    }
    state.books = state.books.filter(x => x.id !== id);
    $("#detail").close();
    render();
    toast(`Removed “${b.title}”`);
  }
});

$("#detail").addEventListener("submit", e => {
  if (e.target.id !== "edit-form") return;
  e.preventDefault();
  const f = new FormData(e.target);
  const id = Number($("#detail").dataset.id);
  patchBook(id, {
    title: f.get("title").trim(),
    author: f.get("author").trim(),
    series: f.get("series"),
    year: f.get("year") === "" ? null : Number(f.get("year")),
    pages: f.get("pages") === "" ? null : Number(f.get("pages")),
  }, { message: "Details saved" }).then(() => render());
});

// Keep the page where it was when a dialog closes (re-renders and focus changes
// otherwise make the list jump up).
let savedScrollY = 0;
function rememberScroll() { savedScrollY = window.scrollY; }
function restoreScroll() {
  const y = savedScrollY;
  window.scrollTo({ top: y, behavior: "instant" });
  requestAnimationFrame(() => window.scrollTo({ top: y, behavior: "instant" }));
}
document.querySelectorAll("dialog").forEach(d => d.addEventListener("close", restoreScroll));

// Close dialogs on backdrop click.
document.querySelectorAll("dialog").forEach(d => d.addEventListener("click", e => { if (e.target === d) d.close(); }));

// ------------------------------------------------------------------ events

$("#books").addEventListener("click", e => {
  const card = e.target.closest(".book");
  if (!card) return;
  const id = Number(card.dataset.id);
  const b = byId(id);
  const act = e.target.closest("[data-act]")?.dataset.act;
  const stars = e.target.closest("[data-stars]");
  if (act === "own") {
    patchBook(id, { owned: !b.owned }, { undoable: true, message: b.owned ? `“${b.title}” marked as not owned` : `Added “${b.title}” to your collection` });
  } else if (act === "wish") {
    patchBook(id, { wishlist: !b.wishlist }, { undoable: true, message: b.wishlist ? "Removed from wishlist" : "Added to wishlist" });
  } else if (stars) {
    rateFromClick(stars, e);
  } else if (e.target.closest(".book-open")) {
    openDetail(id);
  }
});

function setAuthor(name) {
  state.author = name;
  render({ animate: true });
}

// Author names (on cards and in the detail dialog) filter the list to that author.
function onAuthorActivate(e) {
  if (e.type === "keydown" && e.key !== "Enter" && e.key !== " ") return false;
  const a = e.target.closest("[data-author]");
  if (!a) return false;
  e.preventDefault();
  e.stopPropagation();
  $("#detail").close();
  setAuthor(a.dataset.author);
  document.querySelector(".controls").scrollIntoView({ behavior: "smooth" });
  return true;
}
$("#books").addEventListener("click", onAuthorActivate, true);
$("#books").addEventListener("keydown", onAuthorActivate, true);
$("#detail").addEventListener("click", e => { if (e.target.closest("[data-author]")) onAuthorActivate(e); }, true);
$("#author-filter").addEventListener("click", e => { if (e.target.closest("#clear-author")) setAuthor(""); });

// Click toggles one series on/off; "All" clears the selection.
function toggleSeries(id) {
  if (id === "all") state.series.clear();
  else if (state.series.has(id)) state.series.delete(id);
  else state.series.add(id);
  savePrefs();
  render({ animate: true });
}

function setFilter(key, value) {
  if (state[key] === value) return;
  state[key] = value;
  savePrefs();
  render({ animate: true });
}

$("#series-tabs").addEventListener("click", e => { const b = e.target.closest("[data-series]"); if (b) toggleSeries(b.dataset.series); });
$("#status-chips").addEventListener("click", e => { const b = e.target.closest("[data-status]"); if (b) setFilter("status", b.dataset.status); });
$("#stats").addEventListener("click", e => {
  const s = e.target.closest("[data-series]");
  const st = e.target.closest("[data-status]");
  if (s) toggleSeries(s.dataset.series);
  if (st) setFilter("status", state.status === st.dataset.status ? "all" : st.dataset.status);
  if (s || st) document.querySelector(".controls").scrollIntoView({ behavior: "smooth" });
});
$("#sort").addEventListener("change", e => setFilter("sort", e.target.value));
$("#sort-dir").addEventListener("click", () => setFilter("sortDir", state.sortDir === "desc" ? "asc" : "desc"));
document.querySelector(".view-toggle").addEventListener("click", e => { const b = e.target.closest("[data-view]"); if (b) setFilter("view", b.dataset.view); });
$("#photo-covers").addEventListener("change", e => { state.photos = e.target.checked; savePrefs(); render(); });

// ---- search autocomplete (built from the already-loaded books)
let suggestions = [];
let suggestIdx = -1;
function closeSuggest() {
  suggestions = []; suggestIdx = -1;
  $("#suggest").hidden = true;
  $("#search").setAttribute("aria-expanded", "false");
}
function openSuggest(text) {
  const q = norm(text.trim());
  if (q.length < 2) return closeSuggest();
  const seen = new Set();
  const out = [];
  for (const b of state.books) {
    if (norm(b.title).includes(q) && !seen.has(b.title)) { seen.add(b.title); out.push({ text: b.title, hint: b.author }); }
  }
  for (const b of state.books) {
    if (norm(b.author).includes(q) && !seen.has(b.author)) { seen.add(b.author); out.push({ text: b.author, hint: "author" }); }
  }
  suggestions = out.slice(0, 8);
  suggestIdx = -1;
  if (!suggestions.length) return closeSuggest();
  $("#suggest").innerHTML = suggestions.map((x, i) =>
    `<li role="option" data-i="${i}" aria-selected="false"><span>${esc(x.text)}</span><small>${esc(x.hint)}</small></li>`).join("");
  $("#suggest").hidden = false;
  $("#search").setAttribute("aria-expanded", "true");
}
function markSuggest() {
  document.querySelectorAll("#suggest li").forEach((li, i) => li.setAttribute("aria-selected", i === suggestIdx));
}
function pickSuggest(i) {
  const x = suggestions[i];
  if (!x) return;
  $("#search").value = x.text;
  state.q = x.text;
  closeSuggest();
  renderBooks();
}

let searchTimer;
$("#search").addEventListener("input", e => {
  clearTimeout(searchTimer);
  openSuggest(e.target.value);
  searchTimer = setTimeout(() => { state.q = e.target.value; renderBooks(); }, 120);
});
$("#search").addEventListener("keydown", e => {
  if ($("#suggest").hidden) return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    const n = suggestions.length;
    suggestIdx = e.key === "ArrowDown" ? (suggestIdx + 1) % n : (suggestIdx - 1 + n) % n;
    markSuggest();
  } else if (e.key === "Enter" && suggestIdx >= 0) {
    e.preventDefault();
    pickSuggest(suggestIdx);
  } else if (e.key === "Escape") {
    e.stopPropagation();
    closeSuggest();
  }
});
$("#search").addEventListener("blur", () => setTimeout(closeSuggest, 150));
$("#suggest").addEventListener("mousedown", e => {
  const li = e.target.closest("li");
  if (li) { e.preventDefault(); pickSuggest(+li.dataset.i); }
});

document.addEventListener("keydown", e => {
  const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName);
  if ((e.key === "k" && (e.metaKey || e.ctrlKey)) || (e.key === "/" && !typing)) {
    e.preventDefault();
    $("#search").focus();
    $("#search").select();
  } else if (e.key === "Escape" && document.activeElement === $("#search")) {
    $("#search").value = ""; state.q = ""; renderBooks(); $("#search").blur();
  }
});

// theme: system → light → dark → system
const themeOrder = ["system", "light", "dark"];
const applyTheme = t => { t === "system" ? delete document.documentElement.dataset.theme : (document.documentElement.dataset.theme = t); };
applyTheme(localStorage.getItem("shelf:theme") || "system");
$("#theme-toggle").addEventListener("click", () => {
  const cur = localStorage.getItem("shelf:theme") || "system";
  const next = themeOrder[(themeOrder.indexOf(cur) + 1) % 3];
  localStorage.setItem("shelf:theme", next);
  const swap = () => applyTheme(next);
  document.startViewTransition ? document.startViewTransition(swap) : swap();
  toast(`Theme: ${next}`);
});

// add book
$("#add-btn").addEventListener("click", () => {
  $("#add-form").reset();
  clearLookup();
  if (state.series.size === 1) $("#add-form").series.value = [...state.series][0];
  $("#add-dialog").showModal();
});
// While typing, show books already on the shelf (and Open Library matches) so a
// book is not added twice.
let lookupTimer = 0;
let lookupSeq = 0;
function clearLookup() {
  clearTimeout(lookupTimer);
  lookupSeq++;
  const box = $("#add-lookup");
  box.hidden = true;
  box.innerHTML = "";
}
function scheduleLookup() {
  clearTimeout(lookupTimer);
  const f = $("#add-form");
  const q = `${f.elements.title.value} ${f.elements.author.value}`.trim();
  if (q.length < 3) return clearLookup();
  const seq = ++lookupSeq;
  lookupTimer = setTimeout(async () => {
    let res;
    try { res = await api(`/api/books/lookup?q=${encodeURIComponent(q)}`); } catch { return; }
    if (seq !== lookupSeq) return; // a newer search replaced this one
    renderLookup(res);
  }, 350);
}
function renderLookup({ local, open_library: found }) {
  const box = $("#add-lookup");
  const parts = [];
  if (local.length) {
    parts.push(`<h3 class="lookup-warn">Already on your shelf</h3>${local.map(b =>
      `<button type="button" data-open="${b.id}">${esc(b.title)} — ${esc(b.author)} (${esc(b.series)})</button>`).join("")}`);
  }
  if (found.length) {
    parts.push(`<h3>Found in Open Library · click to fill the form</h3>${found.map((s, i) =>
      `<button type="button" data-fill="${i}">${esc(s.title)} — ${esc(s.author)}${s.year ? ` (${s.year})` : ""}</button>`).join("")}`);
  }
  box.innerHTML = parts.join("");
  box.hidden = !parts.length;
  box._found = found;
}
$("#add-form").addEventListener("input", e => {
  if (e.target.name === "title" || e.target.name === "author") scheduleLookup();
});
$("#add-lookup").addEventListener("click", e => {
  const open = e.target.closest("[data-open]");
  const fill = e.target.closest("[data-fill]");
  if (open) {
    clearLookup();
    $("#add-dialog").close();
    openDetail(Number(open.dataset.open));
  } else if (fill) {
    const s = $("#add-lookup")._found[Number(fill.dataset.fill)];
    const f = $("#add-form");
    f.elements.title.value = s.title;
    f.elements.author.value = s.author;
    if (s.year) f.year.value = s.year;
    clearLookup();
  }
});
$("#add-dialog").addEventListener("close", clearLookup);
$("#add-form").addEventListener("submit", async e => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    let book = await api("/api/books", {
      method: "POST",
      body: { title: f.get("title"), author: f.get("author"), series: f.get("series"), year: f.get("year") ? Number(f.get("year")) : null },
    });
    if (f.get("owned")) book = await api(`/api/books/${book.id}`, { method: "PATCH", body: { owned: true } });
    state.books.push(book);
    $("#add-dialog").close();
    render();
    toast(`Added “${book.title}”`);
  } catch (err) {
    toast(err.message);
  }
});

// export / import
$("#export-btn").addEventListener("click", async () => {
  const data = await api("/api/export");
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: `shelf-backup-${new Date().toISOString().slice(0, 10)}.json` });
  a.click();
  URL.revokeObjectURL(a.href);
  toast(`Exported ${data.books.length} books`);
});
$("#import-file").addEventListener("change", async e => {
  const file = e.target.files[0];
  if (!file) return;
  try {
    const data = JSON.parse(await file.text());
    const res = await api("/api/import", { method: "POST", body: data.books ?? data });
    state.books = await api("/api/books");
    render();
    toast(`Imported ${res.imported} books`);
  } catch (err) {
    toast(`Import failed: ${err.message}`);
  }
  e.target.value = "";
});

// ------------------------------------------------------------------ goodreads

// Goodreads has no API any more: the user exports their library as a CSV,
// the server matches it against the shelf, and nothing changes until they
// confirm the ticked books.
const gr = { csv: "", preview: null };
const SHELF_LABEL = { read: "Read", "currently-reading": "Reading", "to-read": "Want to read" };

function grIntro(error = "") {
  $("#gr-body").innerHTML = `
    <h2>From Goodreads</h2>
    <p class="muted">Find the classics you've read, rated or want to read on Goodreads, and update your shelf to match.</p>
    <ol class="gr-steps">
      <li>On <strong>goodreads.com</strong>, go to <strong>My Books</strong>, then <strong>Import and export</strong> (in the left column).</li>
      <li>Click <strong>Export Library</strong>, wait for the link, and download the file.</li>
      <li>Choose that file here.</li>
    </ol>
    ${error ? `<p class="gr-error" role="alert">${esc(error)}</p>` : ""}
    <label class="btn btn-primary btn-block gr-pick">Choose Goodreads file
      <input type="file" id="gr-file" accept=".csv,text/csv" hidden></label>
    <p class="muted gr-note">Nothing changes until you confirm. Shelf never lowers what you've already set: read stays read, and your ratings and notes are kept.</p>`;
}

function grPreview() {
  const { total, matched, unmatched } = gr.preview;
  const todo = matched.filter(m => m.changes.length);
  const done = matched.length - todo.length;
  $("#gr-body").innerHTML = `
    <h2>Found ${matched.length} classic${matched.length === 1 ? "" : "s"}</h2>
    <p class="muted">${matched.length} of the ${total} books in your Goodreads library are on the list.
      ${todo.length ? "Untick anything you don't want to update." : "Your shelf already matches Goodreads."}
      ${done ? `${done} already up to date.` : ""}</p>
    ${todo.length ? `
      <label class="check gr-all"><input type="checkbox" id="gr-all" checked> Select all</label>
      <ul class="gr-list">${todo.map(m => `
        <li><label class="check">
          <input type="checkbox" value="${m.book_id}" checked>
          <span class="gr-item">
            <span class="gr-title">${esc(m.title)} <span class="muted">· ${esc(m.author)}</span></span>
            <span class="gr-changes">${m.changes.map(esc).join(" · ")}</span>
            ${m.goodreads_title !== m.title ? `<span class="gr-from">Goodreads: “${esc(m.goodreads_title)}”</span>` : ""}
          </span>
        </label></li>`).join("")}
      </ul>` : ""}
    ${unmatched.length ? `
      <details class="gr-unmatched">
        <summary>${unmatched.length} Goodreads book${unmatched.length === 1 ? " isn't" : "s aren't"} on the classics list</summary>
        <ul>${unmatched.map(u => `<li>${esc(u.title)} <span class="muted">· ${esc(u.author)}${SHELF_LABEL[u.shelf] ? ` · ${SHELF_LABEL[u.shelf]}` : ""}</span></li>`).join("")}</ul>
        <p class="muted">Add any of these yourself with <strong>Add book</strong> if they belong on your shelf.</p>
      </details>` : ""}
    <div class="gr-actions">
      <button type="button" class="btn btn-ghost" id="gr-again">Choose another file</button>
      ${todo.length ? '<button type="button" class="btn btn-primary" id="gr-apply"></button>' : '<button type="button" class="btn btn-primary" id="gr-close">Done</button>'}
    </div>`;
  grCount();
}

const grTicked = () => [...$("#gr-body").querySelectorAll(".gr-list input:checked")].map(i => Number(i.value));
function grCount() {
  const btn = $("#gr-apply");
  if (!btn) return;
  const n = grTicked().length;
  btn.textContent = `Update ${n} book${n === 1 ? "" : "s"}`;
  btn.disabled = n === 0;
}

$("#goodreads-btn").addEventListener("click", () => { grIntro(); $("#goodreads-dialog").showModal(); });

$("#gr-body").addEventListener("change", async e => {
  if (e.target.id === "gr-file") {
    const file = e.target.files[0];
    if (!file) return;
    $("#gr-body").innerHTML = '<h2>From Goodreads</h2><p class="muted">Matching your books…</p>';
    try {
      gr.csv = await file.text();
      gr.preview = await api("/api/goodreads/preview", { method: "POST", body: { csv: gr.csv } });
      grPreview();
    } catch (err) {
      grIntro(err.message);
    }
  } else if (e.target.id === "gr-all") {
    $("#gr-body").querySelectorAll(".gr-list input").forEach(i => { i.checked = e.target.checked; });
    grCount();
  } else if (e.target.closest(".gr-list")) {
    const boxes = [...$("#gr-body").querySelectorAll(".gr-list input")];
    $("#gr-all").checked = boxes.every(i => i.checked);
    grCount();
  }
});

$("#gr-body").addEventListener("click", async e => {
  if (e.target.id === "gr-again") grIntro();
  if (e.target.id === "gr-close") $("#goodreads-dialog").close();
  if (e.target.id === "gr-apply") {
    e.target.disabled = true;
    try {
      const res = await api("/api/goodreads/apply", { method: "POST", body: { csv: gr.csv, book_ids: grTicked() } });
      state.books = await api("/api/books");
      render({ animate: true });
      $("#goodreads-dialog").close();
      toast(`Updated ${res.updated} book${res.updated === 1 ? "" : "s"} from Goodreads`);
    } catch (err) {
      toast(`Goodreads import failed: ${err.message}`);
      e.target.disabled = false;
    }
  }
});
$("#goodreads-dialog").addEventListener("close", () => { gr.csv = ""; gr.preview = null; });

// ------------------------------------------------------------------ cover picker

// Every edition cover Open Library has for the book; the user's pick is kept
// (and included in backups) instead of the automatic one.
const thumb = id => `https://covers.openlibrary.org/b/id/${id}-M.jpg?default=false`;

function coverOptionHTML(c, current) {
  const caption = [c.publisher, c.year].filter(Boolean).join(" · ") || (c.cover_id === current ? "Current cover" : "Edition unknown");
  return `<button type="button" class="cover-option" data-cover-id="${c.cover_id}" aria-pressed="${c.cover_id === current}" title="${esc(caption)}">
      <span class="cover-option-img"><img src="${thumb(c.cover_id)}" alt="" loading="lazy" decoding="async"
        onload="this.classList.add('loaded')" onerror="this.closest('.cover-option').remove()"></span>
      <small>${esc(caption)}</small>
    </button>`;
}

async function openCoverPicker(b) {
  const body = $("#covers-body");
  body.dataset.id = b.id;
  body.innerHTML = `<h2>Choose a cover</h2><p class="muted">Finding every edition of <em>${esc(b.title)}</em> on Open Library…</p>`;
  rememberScroll();
  $("#covers-dialog").showModal();
  let data;
  try {
    data = await api(`/api/books/${b.id}/covers`);
  } catch (err) {
    body.innerHTML = `<h2>Choose a cover</h2><p class="gr-error" role="alert">${esc(err.message)}</p>`;
    return;
  }
  if (body.dataset.id !== String(b.id) || !$("#covers-dialog").open) return; // closed meanwhile
  const own = data.covers.filter(c => c.series_edition);
  const other = data.covers.filter(c => !c.series_edition);
  const publisher = b.series === "Vintage Classics" ? "Vintage" : "Penguin";
  const section = (title, list) => list.length ? `
    <section><h3>${title} <span class="muted">${list.length}</span></h3>
      <div class="covers-grid">${list.map(c => coverOptionHTML(c, data.current)).join("")}</div></section>` : "";
  body.innerHTML = `
    <h2>Choose a cover</h2>
    <p class="muted">${data.covers.length ? `${data.covers.length} cover${data.covers.length === 1 ? "" : "s"} for <em>${esc(b.title)}</em> from Open Library. Click the one you like.` : `Open Library has no covers for <em>${esc(b.title)}</em> yet.`}</p>
    ${section(`${publisher} editions`, own)}
    ${section(own.length ? "Other editions" : "Editions", other)}
    ${data.chosen ? '<div class="covers-actions"><button type="button" class="btn btn-ghost" id="cover-auto">Go back to the automatic cover</button></div>' : ""}`;
}

async function setCover(id, coverId) {
  try {
    const updated = await api(`/api/books/${id}/cover`, { method: "PUT", body: { cover_id: coverId } });
    Object.assign(byId(id), updated);
    $("#covers-dialog").close();
    render();
    if ($("#detail").open && Number($("#detail").dataset.id) === id) renderDetail(byId(id));
    toast(coverId ? "Cover updated" : "Back to the automatic cover");
  } catch (err) {
    toast(err.message);
  }
}

$("#covers-body").addEventListener("click", e => {
  const id = Number($("#covers-body").dataset.id);
  const option = e.target.closest("[data-cover-id]");
  if (option) setCover(id, Number(option.dataset.coverId));
  else if (e.target.id === "cover-auto") setCover(id, null);
});

// ------------------------------------------------------------------ toast

let toastTimer;
function toast(msg, undo) {
  const t = $("#toast");
  t.innerHTML = `<span>${esc(msg)}</span>${undo ? '<button type="button">Undo</button>' : ""}`;
  if (undo) t.querySelector("button").onclick = () => { undo(); t.classList.remove("show"); };
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), undo ? 5000 : 2600);
}

// ------------------------------------------------------------------ boot

$("#books").innerHTML = Array.from({ length: 12 }, () => '<div class="skeleton"></div>').join("");
api("/api/books")
  .then(books => { state.books = books; render(); })
  .catch(err => {
    $("#books").innerHTML = "";
    if (err.status === 401) return showAccessForm(err.message);
    $("#lede").textContent = `Couldn't load your shelf: ${err.message}`;
  });

// Guests (and, when the owner has set a token, the owner) start with a code.
function showAccessForm(message) {
  $("#lede").textContent = message;
  $("#books").innerHTML = `<form id="access-form" class="access-form">
    <label for="access-code">Access code</label>
    <input id="access-code" autocomplete="off" autocapitalize="characters" required>
    <button type="submit" class="btn">Open Shelf</button>
    <p id="access-error" role="alert"></p>
  </form>`;
  $("#access-form").addEventListener("submit", async e => {
    e.preventDefault();
    try {
      await api("/api/session", { method: "POST", body: { code: $("#access-code").value } });
      location.reload();
    } catch (err) {
      $("#access-error").textContent = err.message;
    }
  });
}
