// The only part that talks to the app, and only to the app on this computer. A web page cannot reach it: messages come
// from content.js alone (no externally_connectable).
const APP = "http://127.0.0.1:8001/ext/";

async function ask(path, body) {
  const r = await fetch(APP + path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  if (!r.ok) throw new Error("HTTP " + r.status);
  return r;
}

chrome.runtime.onMessage.addListener((m, sender, send) => {
  (async () => {
    // Chrome says which site the page is on. Its address can be an old one: many job sites go from the list to a job
    // without loading a new page, so the address itself comes from our script on that page.
    let url = sender.url;
    if (m.at && new URL(m.at).origin === new URL(url).origin) url = m.at;
    const form = /^(https:\/\/jobs\.smartrecruiters\.com\/)oneclick-ui\/company\/([^/]+)\//.exec(url);
    if (form && /^\d+$/.test(m.posting || "")) url = `${form[1]}${form[2]}/${m.posting}/apply`;       // see content.js
    if (m.type === "version") {                    // did the files on this computer change since Chrome loaded them?
      const v = (await (await ask("version", {})).json()).version;
      return {update: v !== chrome.runtime.getManifest().version ? v : null};
    }
    if (m.type === "reload") return setTimeout(() => chrome.runtime.reload(), 200) && {};
    if (m.type === "answers") return (await ask("answers", {url, text: m.text, fields: m.fields})).json();
    if (m.type === "job" || m.type === "apply" || m.type === "skip") return (await ask(m.type, {url})).json();
    if (m.type === "submitted") return (await ask("submitted", {url, text: m.text})).json();
    if (m.type === "typed") return (await ask("typed", {url, fields: m.fields})).json();
    const r = await ask("file", {url, which: m.which});
    const bytes = new Uint8Array(await r.arrayBuffer());
    let raw = "";
    for (let i = 0; i < bytes.length; i += 0x8000) raw += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    const name = /filename="([^"]+)"/.exec(r.headers.get("content-disposition") || "");
    return {name: name ? name[1] : m.which + ".pdf", mime: r.headers.get("content-type"), data: btoa(raw)};
  })().then(send, e => send({error: String(e.message || e)}));
  return true;                                     // the answer comes later
});
