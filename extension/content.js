// Fills in the questions on this page of a job application. It presses Next only when nothing required is left, after a
// countdown the owner can stop. It never presses Submit, never signs in, and never changes a box that already holds something. What it cannot answer gets an orange line.
(() => {
  const SMART = location.hostname === "jobs.smartrecruiters.com";        // its boxes are inside shadow roots
  const applying = () => (SMART ? /^\/oneclick-ui\// : /\/(apply|application)(\/|$)/i).test(location.pathname);
  // document.querySelectorAll, closest and activeElement that also see into shadow roots.
  function all(selector, root = document) {
    if (!SMART) return [...root.querySelectorAll(selector)];
    const out = [];
    for (const e of root.querySelectorAll("*")) { if (e.matches(selector)) out.push(e); if (e.shadowRoot) out.push(...all(selector, e.shadowRoot)); }
    return out;
  }
  function above(el, selector) {
    for (let e = el; e; e = e.getRootNode().host) { const hit = e.closest(selector); if (hit) return hit; }
    return null;
  }
  function active() {
    let e = document.activeElement;
    while (e && e.shadowRoot && e.shadowRoot.activeElement) e = e.shadowRoot.activeElement;
    return e;
  }
  const text = e => (e ? e.innerText || e.textContent || "" : "").replace(/\s+/g, " ").trim();
  const shown = e => e.getClientRects().length > 0;
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const BOX = "[data-automation-id^='formField-'], .application-question, fieldset, [role=group][aria-labelledby], .form-group, .field, [class*=DynamicForm_fieldWrapper], [class*=DynamicForm_halfWidth], spl-input, spl-textarea, [data-test=resume-upload]";     // (DynamicForm: Personio, the last three: SmartRecruiters)
  // Boxes where you type and then choose from a list: typed text alone counts for nothing there.
  const SEARCH = "[role=combobox], [aria-autocomplete=list], [data-automation-id=searchBox], [data-automation-id=multiSelectContainer] input, #location-input";
  // Personio's own boxes whose label alone does not say what is asked ("First", "Last", "Available from").
  const PERSONIO = {"field-first_name": "First name*", "field-last_name": "Last name*", "field-available_from": "Availability to start*"};
  // SmartRecruiters' own boxes, by id: the labels are in the language of the posting.
  const SMARTS = {"first-name-input": "First name*", "last-name-input": "Last name*", "email-input": "Email*", "confirm-email-input": "Email*",
                  "linkedin-input": "LinkedIn", "website-input": "Website", "hiring-manager-message-input": "Why do you want to join us?"};
  const NOT_CHOSEN = /^(select( one|\.\.\.| \.\.\.|…)?|choose.*|please select.*|--.*)?$/i;
  const seen = new WeakSet();                      // each question is tried once; after that it is hers
  const NEXT = /^(next|continue|save (and|&) continue)$/i;       // the whole text of the button, nothing else
  const SECONDS = 6;
  let onPage = [], countdown = null;               // this page's questions; the timer that ends in Next
  let filled = 0, left = 0, empty = 0, working = false, paused = false;

  const byIds = ids => (ids || "").split(/\s+/).map(i => text(document.getElementById(i))).filter(Boolean).join(" ");
  function question(el, box, group) {
    if (/\.jobs\.personio\.(com|de)$/.test(location.hostname) && PERSONIO[el.id]) return PERSONIO[el.id];
    if (SMART) {
      const known = SMARTS[el.id] || (el.type === "file" && "CV*") || (el.type === "tel" && "Phone*") || (above(el, "[data-test=location-autocomplete]") && "Location*");
      if (known) return known;
    }
    const own = box && box.querySelector("legend, .application-label");
    if (own && text(own)) return text(own);
    if (box && box.matches("[aria-labelledby]")) return byIds(box.getAttribute("aria-labelledby"));
    if (!group && el.labels && el.labels[0]) return text(el.labels[0]);
    const inBox = box && box.querySelector("label");
    return (inBox && !group && text(inBox)) || byIds(el.getAttribute("aria-labelledby")) || el.getAttribute("aria-label") || text(inBox);
  }

  // The questions on the page that were not tried yet: [{el, box, kind, label, ...}].
  function scan() {
    const out = [], groups = new Map();
    for (const el of all("input, textarea, select, button[aria-haspopup=listbox]")) {
      if (seen.has(el) || el.disabled || el.readOnly || el.closest("#jobsearch-panel")) continue;
      const type = el.type, box = above(el, BOX);
      // Not the box that reads a CV to fill in the form, nor the photo, nor the country list next to the phone number.
      if (SMART && (type === "file" ? !above(el, "[data-test=resume-upload]") : el.tagName === "BUTTON" && above(el, "spl-phone-field"))) continue;
      if (["hidden", "submit", "button", "password", "search", "reset", "image"].includes(type) && el.tagName !== "BUTTON") continue;
      if (type === "file" ? !(box && shown(box)) : !shown(el) && !(["radio", "checkbox"].includes(type) && box && shown(box))) continue;
      if (/^dateSection(Day|Year)/.test(el.dataset.automationId || "") && box && box.querySelector("[data-automation-id^=dateSectionMonth]")) { seen.add(el); continue; }      // filled with the month
      if (type === "radio" || type === "checkbox") {
        const key = (type === "radio" && el.name) || box || el;
        if (!groups.has(key)) { const g = {el, box: box || el.parentElement, kind: "choice", multi: type === "checkbox", all: [],
                                           label: question(el, box, true)}; groups.set(key, g); out.push(g); }
        groups.get(key).all.push(el);
        continue;
      }
      const f = {el, box: box || el.parentElement, label: question(el, box, false), max: el.maxLength > 0 ? el.maxLength : 0, tel: type === "tel", number: type === "number"};
      f.kind = type === "file" ? "file" : el.tagName === "SELECT" || el.tagName === "BUTTON" ? "menu" : el.tagName === "TEXTAREA" ? "long"
        : /^dateSection/.test(el.dataset.automationId || "") ? "date" : el.matches(SEARCH) ? "search" : "text";
      f.check = SMART && f.tel;                    // the country next to the number may be wrong: she looks at it
      if (el.tagName === "SELECT") f.options = [...el.options].map(text);
      const hint = f.box && f.box.querySelector("[id$=-description], .description");
      f.hint = text(hint);
      out.push(f);
    }
    for (const g of groups.values()) g.options = g.all.map(e => text(e.labels && e.labels[0]) || e.value);
    return out;
  }

  const parts = f => ["Month", "Day", "Year"].map(p => f.box.querySelector(`[data-automation-id^="dateSection${p}"]`));
  function holds(f) {
    if (f.kind === "file") return f.el.files.length > 0 || /\.(pdf|docx?)\b/i.test(text(f.box));
    if (f.kind === "choice") return f.all.some(e => e.checked);
    if (f.kind === "menu") return !NOT_CHOSEN.test(f.el.tagName === "SELECT" ? text(f.el.selectedOptions[0]) : text(f.el));
    if (f.kind === "search") return !!f.el.value.trim() || !!f.box.querySelector("[data-automation-id=selectedItem]");
    if (f.kind === "date") return parts(f).every(e => !e || e.value.trim());
    return !!f.el.value.trim();
  }

  // What a question holds, as text (type-to-search boxes and files are not remembered).
  function value(f) {
    if (f.kind === "file" || f.kind === "search") return "";
    if (f.kind === "choice") return f.all.filter(e => e.checked).map(e => text(e.labels && e.labels[0]) || e.value).join("; ");
    if (f.kind === "menu") return holds(f) ? (f.el.tagName === "SELECT" ? text(f.el.selectedOptions[0]) : text(f.el)) : "";
    if (f.kind === "date" && parts(f).some(Boolean)) return holds(f) ? parts(f).map(e => e ? e.value.trim() : "").join("/") : "";
    return f.el.value.trim();
  }

  // The site's own scripts only notice a value set the way a keyboard sets it.
  function type(el, value) {
    const kind = el.tagName === "TEXTAREA" ? HTMLTextAreaElement : el.tagName === "SELECT" ? HTMLSelectElement : HTMLInputElement;
    el.focus();
    Object.getOwnPropertyDescriptor(kind.prototype, "value").set.call(el, value);
    for (const e of ["input", "change"]) el.dispatchEvent(new Event(e, {bubbles: true}));
    el.blur();
  }

  // A SmartRecruiters form has a code in its address, not the posting's number. The posting's own page has both: note them there.
  const code = address => (/\/oneclick-ui\/company\/[^/]+\/publication\/([0-9a-f-]{36})/i.exec(address) || [])[1];
  if (SMART && /^\/[^/]+\/\d+/.test(location.pathname)) {
    const codes = new Set([...document.querySelectorAll("a[href*='/oneclick-ui/']")].map(a => code(a.href)).filter(Boolean));
    if (codes.size === 1) localStorage.setItem("jobsearch-" + [...codes][0], location.pathname.split("/")[2].match(/^\d+/)[0]);
  }
  const posting = () => SMART && code(location.pathname) ? localStorage.getItem("jobsearch-" + code(location.pathname)) || "" : "";
  const send = m => chrome.runtime.sendMessage({...m, at: location.href, posting: posting()});
  const ask = async fields => {
    const r = await send({type: "answers", text: (document.body.innerText || "").slice(0, 200000),
      fields: fields.map(f => ({label: f.label, kind: f.kind, hint: f.hint || "", max: f.max || 0, multi: !!f.multi, required: required(f), tel: !!f.tel, number: !!f.number, searched: !!f.searched, options: f.options}))});
    if (!r || r.error) throw new Error((r && r.error) || "no answer");
    return r;
  };

  async function menu(f) {                         // a menu made of a button: its options exist only while it is open
    f.el.click();
    let offered = [];
    for (let i = 0; i < 20 && !offered.length; i++) { await wait(100); offered = all("[role=option]").filter(shown); }
    f.options = offered.map(text);
    const a = offered.length ? (await ask([f])).answers[0] : null;
    if (a && a.pick) offered[a.pick[0]].click();
    else { (document.activeElement || f.el).dispatchEvent(new KeyboardEvent("keydown", {key: "Escape", bubbles: true}));
           if (offered.some(o => o.isConnected && shown(o))) f.el.click(); }
    await wait(200);
  }

  // Type (when there is something to type), press Enter in the box, choose from the list that comes. Some lists open a
  // second one ("Company Website" > "Careers page"): at most three levels.
  async function search(f, words) {
    f.el.focus();
    f.el.click();
    const set = v => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(f.el, v);
                       f.el.dispatchEvent(new Event("input", {bubbles: true})); };
    const key = k => f.el.dispatchEvent(new KeyboardEvent("keydown", {key: k, code: k, bubbles: true}));
    const chosen = () => !!f.box.querySelector("[data-automation-id=selectedItem]");
    if (words) { set(words); key("Enter"); }
    let offered = [], picked = false;
    for (let level = 0; level < 3 && !chosen(); level++) {
      let a = null;
      for (let i = 0; i < 15 && !(a && a.pick) && !chosen(); i++) {        // the first list can still be the unfiltered one
        await wait(200);
        const now = all("[role=option], .dropdown-results > div").filter(shown);     // (the second: Lever)
        if (!now.length) { if (picked) break; continue; }
        if (now.map(text).join() === offered.map(text).join()) continue;
        offered = now;
        a = (await ask([{...f, kind: "menu", searched: true, options: offered.map(text)}])).answers[0];
      }
      if (!a || !a.pick) break;
      offered[a.pick[0]].click();
      picked = true;
      await wait(200);
    }
    if (!chosen() && (!picked || f.el.closest("[data-automation-id=multiSelectContainer]"))) { set(""); key("Escape"); }
    f.el.blur();
  }

  async function put(f, a) {
    if (a.search !== undefined) return search(f, a.search);
    if (a.open) return menu(f);
    if (a.file) {
      const r = await send({type: "file", which: a.file});
      if (!r || r.error) return;
      const box = new DataTransfer();
      box.items.add(new File([Uint8Array.from(atob(r.data), c => c.charCodeAt(0))], r.name, {type: r.mime}));
      f.el.files = box.files;
      for (const e of ["input", "change"]) f.el.dispatchEvent(new Event(e, {bubbles: true}));
      f.sent = true;                               // the site may empty the box once it has taken the file
      return;
    }
    if (a.pick && f.kind === "choice") { for (const i of a.pick) if (!f.all[i].checked) f.all[i].click(); return; }
    if (a.pick) return type(f.el, f.el.options[a.pick[0]].value);
    if (f.kind === "date") {
      const [m, d, y] = a.text.split("/");
      parts(f).forEach((e, i) => e && type(e, [m, d, y][i] || ""));
      return;
    }
    type(f.el, a.text);
  }

  // ---- her own answers: what she typed or changed is sent to the app when a page is finished, for the next form
  addEventListener("click", e => {
    const b = e.target.closest && e.target.closest("button, input[type=submit], a[role=button], spl-button");
    if (!b || !applying() || !/\b(next|continue|submit|save|review|apply|send|suivant|envoyer)\b/i.test(text(b) || b.value || "")) return;
    const mine = onPage.filter(f => f.el.isConnected && f.was !== undefined && value(f) && value(f) !== f.was);
    if (!mine.length) return;
    send({type: "typed", fields: mine.map(f => ({label: f.label, kind: f.kind, value: value(f)}))});
    for (const f of mine) f.was = value(f);
  }, true);

  // ---- she pressed Submit and the site says it arrived: the tracker says applied
  const SENT = "jobsearch-submitted";
  addEventListener("click", e => {
    const b = e.isTrusted && applying() && e.target.closest && e.target.closest("button, input[type=submit], a[role=button], spl-button");
    if (b && /\bsubmit\b/i.test(text(b) || b.value || "")) sessionStorage.setItem(SENT, Date.now());
  }, true);
  setInterval(async () => {
    const at = Number(sessionStorage.getItem(SENT));
    if (!at || Date.now() - at > 10 * 60000) return;
    const page = text(document.body);
    if (!/thank(s| you) for (applying|your application|submitting)|application (has been |was )?(successfully )?(submitted|received)/i.test(page)) return;
    if ([...document.querySelectorAll("input[type=file], input[name=email]")].some(shown)) return;      // still the form
    sessionStorage.removeItem(SENT);
    const r = await send({type: "submitted", text: page.slice(0, 20000)});
    if (r && r.applied) say("done", "Applied. It is in your tracker.");
  }, 1000);

  // ---- Next
  const buttons = () => [...document.querySelectorAll("button, input[type=submit], a[role=button]")]
    .filter(b => shown(b) && !b.disabled).map(b => ({b, name: (text(b) || b.value || "").trim()}));
  const required = f => (f.all || [f.el]).some(e => e.required || e.getAttribute("aria-required") === "true") || /[*✱]|\(required\)/i.test(f.label || "")
    || !!f.box && f.box.getAttribute("aria-required") === "true";
  function nextButton() {
    onPage = onPage.filter(f => f.el.isConnected);
    if (onPage.some(f => required(f) && !f.sent && !holds(f))) return null;
    const all = buttons();
    if (all.some(x => /\bsubmit\b/i.test(x.name))) return null;                         // the last page is hers
    const next = all.filter(x => NEXT.test(x.name));
    return next.length === 1 ? next[0].b : null;
  }
  function stopCountdown(message) {
    if (!countdown) return;
    clearInterval(countdown);
    countdown = null;
    if (message) line.textContent = message;
  }
  function startCountdown(summary) {
    if (!nextButton()) return;
    let left = SECONDS;
    const tick = () => {
      if (left > 0) { line.textContent = `${summary} Pressing Next in ${left--} s. Click anywhere to stop.`; return; }
      stopCountdown();
      const b = !paused && applying() && nextButton();
      line.textContent = b ? "Next pressed." : summary;
      if (b) b.click();                            // once: a page that stays (an error on it) is hers
    };
    tick();
    countdown = setInterval(tick, 1000);
  }
  for (const e of ["pointerdown", "keydown", "wheel"])
    addEventListener(e, x => x.isTrusted && stopCountdown("Stopped. Press Next yourself when you're ready."), true);

  // ---- the small panel in the corner
  let panel, line;
  function say(state, message) {
    if (!panel || !panel.isConnected) {
      panel = document.createElement("div");
      panel.id = "jobsearch-panel";
      panel.style.cssText = "position:fixed;right:16px;bottom:16px;z-index:2147483647";
      const root = panel.attachShadow({mode: "closed"});
      const card = document.createElement("div");
      card.style.cssText = "font:14px/1.4 system-ui;background:#fff;color:#111;border:1px solid #888;border-radius:8px;padding:10px 12px;max-width:280px;box-shadow:0 2px 8px #0004";
      line = document.createElement("div");
      line.setAttribute("role", "status");
      const stop = document.createElement("button");
      stop.type = "button";
      stop.textContent = "Pause";
      stop.onclick = () => { paused = !paused; stop.textContent = paused ? "Go on" : "Pause"; };
      card.append(line, stop);
      root.append(card);
      document.body.append(panel);
    }
    panel.dataset.state = state;
    line.textContent = message;
  }

  // A newer version on this computer: load it and open this page again, before anything is filled in. Each version is
  // tried once per tab, so it can never go round in circles.
  let checking = true;
  (async () => {
    try {
      const r = await send({type: "version"});
      if (r && r.update && sessionStorage.getItem("jobsearch-update") !== r.update) {
        sessionStorage.setItem("jobsearch-update", r.update);
        await send({type: "reload"});
        setTimeout(() => location.reload(), 2000);
        return;
      }
    } catch (e) { /* the app is off: look() says so when there is something to fill in */ }
    checking = false;
  })();

  async function look() {
    if (checking || working || paused || !applying()) return;
    if ([...document.querySelectorAll("input[type=password]")].some(shown)) return;      // signing in is hers
    const fields = scan();
    if (!fields.length) return;
    stopCountdown();
    working = true;
    try {
      say("busy", "Filling in this page…");
      const r = await ask(fields);
      for (const f of fields) for (const e of f.all || [f.el]) seen.add(e);
      const put_in = [];
      for (const [i, f] of fields.entries()) {
        if (holds(f) || f.el === active()) continue;                          // hers, or she is typing
        if (r.answers[i]) { try { await put(f, r.answers[i]); } catch (e) { /* one odd field must not stop the others */ } }
        put_in.push(f);
      }
      await wait(800);
      for (const f of put_in) {
        if ((f.sent || holds(f)) && !f.check) filled++;
        else if (f.box && (required(f) || f.check)) { left++; f.box.style.outline = "3px solid orange"; }
        else if (f.box) empty++;                                              // not required: it may stay empty
      }
      for (const f of fields) f.was = f.el === active() ? "" : value(f);
      onPage.push(...fields);
      // Boxes the app is still writing an answer for: look at them again in a while.
      const later = (r.writing || []).map(i => fields[i]).filter(f => f && !holds(f));
      if (later.length) setTimeout(() => {
        for (const f of later) if (!holds(f)) { if (required(f) || f.check) left--; else empty--; if (f.box) f.box.style.outline = ""; onPage.splice(onPage.indexOf(f), 1); for (const e of f.all || [f.el]) seen.delete(e); }
        look();
      }, 20000);
      const summary = (r.note ? r.note + " " : "") + (r.job ? r.job + ": " : "") + `${filled} filled in, ` + (left ? `${left} left for you (orange).` : "nothing required is empty.")
        + (empty ? ` ${empty} empty, not marked as required: you can go on without them.` : "");
      say("done", summary + " Check the page, then press Next yourself.");
      if (!r.note) startCountdown(summary);        // a note (no AI, job not ready) means she should look
    } catch (e) {
      say("error", "Can't reach the job search app on this computer. Is it running?");
      await wait(8000);
    } finally { working = false; }
  }
  setInterval(look, 1000);
})();
