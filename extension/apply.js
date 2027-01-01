// The "Apply" button on a job posting. One click: the job search app on this computer saves the job, writes the CV and
// letter and opens the form filled in. The owner checks it and presses Submit. Nothing is sent to the app before the
// click except the page's address (to show "applied" on a job she already did).
(() => {
  const JOB = /greenhouse\.io\/[^/]+\/jobs\/\d+|ashbyhq\.com\/[^/]+\/[0-9a-f-]{36}|lever\.co\/[^/]+\/[0-9a-f-]{36}|myworkday(jobs|site)\.com\/.*\/job\/|amazon\.jobs\/.*\/jobs\/\d+|\.jobs\.personio\.(com|de)\/job\/\d+/i;
  // On Workday, Lever, Amazon and Personio the form itself belongs to content.js, with its own panel.
  const formPage = () => /\/(apply|application)(\/|$)/i.test(location.pathname) && !/greenhouse\.io|ashbyhq\.com/.test(location.hostname);
  const send = m => chrome.runtime.sendMessage(m);
  let panel, line, button, shownFor = "", busy = false, next = 0;

  function draw(r) {
    if (!panel || !panel.isConnected) {
      panel = document.createElement("div");
      panel.id = "jobsearch-apply";
      panel.style.cssText = "position:fixed;right:16px;bottom:16px;z-index:2147483647";
      const card = document.createElement("div");
      card.style.cssText = "font:14px/1.4 system-ui;background:#fff;color:#111;border:1px solid #888;border-radius:8px;padding:10px 12px;max-width:280px;box-shadow:0 2px 8px #0004";
      button = document.createElement("button");
      button.type = "button";
      button.style.cssText = "font:600 15px system-ui;background:#1a56db;color:#fff;border:0;border-radius:6px;padding:9px 18px;cursor:pointer";
      button.onclick = e => e.isTrusted && apply();       // her click, not a script of the page
      line = document.createElement("div");
      line.setAttribute("role", "status");
      card.append(button, line);
      panel.attachShadow({mode: "closed"}).append(card);
      document.body.append(panel);
    }
    panel.dataset.state = r.state;
    button.hidden = !r.button;
    button.textContent = r.button || "";
    line.textContent = r.text || "";
  }
  async function ask(type) {
    busy = true;
    const at = location.href;
    try {
      const r = await send({type});
      if (!r || r.error) throw new Error();
      if (at === location.href) draw(r);
      next = Date.now() + (r.state === "working" ? 3000 : 15000);
    } catch (e) {
      draw({state: "error", button: "Apply", text: "Can't reach the job search app on this computer. Is it running?"});
      next = Date.now() + 15000;
    } finally { busy = false; }
  }
  function apply() {
    draw({state: "working", text: "Saving the job…"});
    if (!busy) ask("apply");
  }
  function look() {
    if (!JOB.test(location.href) || formPage()) { if (panel) panel.remove(); panel = null; shownFor = ""; return; }
    if (busy || document.hidden || (shownFor === location.href && Date.now() < next)) return;
    shownFor = location.href;
    ask("job");
  }
  setInterval(look, 1000);
  look();
})();
