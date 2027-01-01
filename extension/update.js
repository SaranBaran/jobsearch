// Runs on the app's own pages (Today...): loads the newest version of the extension from this computer, so a site added
// in it works the first time. Each version is tried once per tab, so it can never go round in circles.
(() => {
  async function check() {
    if (document.visibilityState !== "visible") return;
    try {
      const r = await chrome.runtime.sendMessage({type: "version"});
      if (!r || !r.update || sessionStorage.getItem("jobsearch-update") === r.update) return;
      sessionStorage.setItem("jobsearch-update", r.update);
      await chrome.runtime.sendMessage({type: "reload"});
    } catch (e) { /* this copy was replaced by a newer one */ }
  }
  check();
  document.addEventListener("visibilitychange", check);
})();
