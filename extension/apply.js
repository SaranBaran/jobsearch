// The "Apply" button on a job posting. One click: the job search app on this computer saves the job, writes the CV and
// letter and opens the form filled in. The owner checks it and presses Submit. "Not interested": the job is never shown again. Nothing is sent to the app before the
// click except the page's address (to show "applied" on a job she already did).
(() => {
  const JOB = /greenhouse\.io\/[^/]+\/jobs\/\d+|ashbyhq\.com\/[^/]+\/[0-9a-f-]{36}|lever\.co\/[^/]+\/[0-9a-f-]{36}|myworkday(jobs|site)\.com\/.*\/job\/|amazon\.jobs\/.*\/jobs\/\d+|atoz\.amazon\/.*\/job\/\d+|\.jobs\.personio\.(com|de)\/job\/\d+|jobs\.smartrecruiters\.com\/[^/]+\/\d+|ycombinator\.com\/companies\/[^/]+\/jobs\/\w+/i;
  // On Workday, Lever, Amazon and Personio the form itself belongs to content.js, with its own panel.
  const formPage = () => /\/(apply|application)(\/|$)/i.test(location.pathname) && !/greenhouse\.io|ashbyhq\.com/.test(location.hostname);
  const send = m => chrome.runtime.sendMessage({...m, at: location.href});
  let panel, line, button, no, shownFor = "", busy = false, next = 0;
  let formNow = false, wanted = "";                       // the app says: open the form on this page; the page she pressed Apply on

  // The form of this posting, for the sites where the extension fills it in.
  function formLink() {
    const at = location.origin + location.pathname.replace(/\/$/, "");
    if (/lever\.co$|\.jobs\.personio\.(com|de)$/.test(location.hostname)) return at + "/apply";
    if (/\.myworkday(jobs|site)\.com$/.test(location.hostname)) return at + "/apply/applyManually";
    const links = [...document.querySelectorAll("a[href]")].filter(a => a.protocol === "https:");
    const a = location.hostname === "jobs.smartrecruiters.com"
      ? links.find(a => a.hostname === location.hostname && /^\/oneclick-ui\//.test(a.pathname))
      : links.find(a => /(^|\.)amazon\.(jobs|com)$/.test(a.hostname) && /^apply( now)?$/i.test(a.textContent.trim()));
    return a ? a.href : "";
  }
  function openForm() {
    wanted = "";
    const to = formLink();
    // Amazon's own "Apply now" is a button without a link: it goes to the sign-in, then to the form.
    const own = location.hostname === "atoz.amazon" ? [...document.querySelectorAll("button")].filter(b => /^apply now$/i.test(b.textContent.trim())) : [];
    if (to) location.href = to;
    else if (own.length) own[0].click();
    else line.textContent = "CV and letter are ready. Press Apply on this page: the extension fills in the form.";
  }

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
      button.onclick = e => e.isTrusted && (formNow ? openForm() : apply());       // her click, not a script of the page
      no = document.createElement("button");
      no.type = "button";
      no.textContent = "Not interested";
      no.style.cssText = "font:15px system-ui;background:none;color:#111;border:1px solid #888;border-radius:6px;padding:8px 12px;margin-left:8px;cursor:pointer";
      no.onclick = e => e.isTrusted && start("skip", "Noting it…");
      line = document.createElement("div");
      line.setAttribute("role", "status");
      card.append(button, no, line);
      panel.attachShadow({mode: "closed"}).append(card);
      document.body.append(panel);
    }
    panel.dataset.state = r.state;
    button.hidden = !r.button;
    button.textContent = r.button || "";
    no.hidden = !r.no;
    formNow = !!r.form;
    line.textContent = r.text || "";
  }
  async function ask(type) {
    busy = true;
    const at = location.href;
    try {
      const r = await send({type});
      if (!r || r.error) throw new Error();
      if (at === location.href) {
        draw(r);
        if (r.form && wanted === at) openForm();             // she pressed Apply here: go on to the form
      }
      next = Date.now() + (r.state === "working" ? 3000 : 15000);
    } catch (e) {
      draw({state: "error", button: "Apply", text: "Can't reach the job search app on this computer. Is it running?"});
      next = Date.now() + 15000;
    } finally { busy = false; }
  }
  function start(type, text) {
    if (busy) return;
    draw({state: "working", text});
    ask(type);
  }
  function apply() {
    wanted = location.href;
    start("apply", "Saving the job…");
  }
  function look() {
    if (!JOB.test(location.href) || formPage()) { if (panel) panel.remove(); panel = null; shownFor = ""; return; }
    if (busy || (document.hidden && wanted !== location.href) || (shownFor === location.href && Date.now() < next)) return;
    shownFor = location.href;
    ask("job");
  }
  setInterval(look, 1000);
  look();
})();
