"use strict";

// The browser keeps downloading while the question is open. Only when chunkdl is
// running and ready does the browser let go of the download, so nothing gets lost
// when the answer is no, or when something goes wrong.

const HOST = "chunkdl";
const KEEP = 500;              // how many recent addresses to remember
const requests = new Map();    // request id -> { urls, form }
const recent = new Map();      // address that a request ended at -> the same

const sleep = ms => new Promise(done => setTimeout(done, ms));
const withoutHash = url => url.split("#")[0];

function remember(map, key, value) {
  map.delete(key);
  map.set(key, value);
  if (map.size > KEEP) map.delete(map.keys().next().value);
}

// A download only tells where it ended up. Links behind a redirect often expire,
// so find out where it began: chunkdl can then ask for a new one.
browser.webRequest.onBeforeRequest.addListener(details => {
  const before = requests.get(details.requestId);
  const url = withoutHash(details.url);
  const form = details.method !== "GET";
  const now = { form, urls: before && !before.form && !form ? [...before.urls, url] : [url] };
  remember(requests, details.requestId, now);
  remember(recent, url, now);
}, { urls: ["http://*/*", "https://*/*"], types: ["main_frame", "sub_frame", "other"] });

async function find(id) {
  const [item] = await browser.downloads.search({ id });
  return item;
}

async function tell(message) {
  let answer;
  try {
    answer = await browser.runtime.sendNativeMessage(HOST, message);
  } catch (error) {
    throw new Error("The browser cannot reach chunkdl. Run “python3 chunkdl_firefox.py” " +
                    `in the chunkdl folder, then try again. (${error.message})`);
  }
  if (answer.error) throw new Error(answer.error);
  return answer;
}

async function cookiesFor(urls, storeId) {
  const found = new Map();
  for (const url of urls) {
    for (const cookie of await browser.cookies.getAll({ url, storeId, firstPartyDomain: null })) {
      const { name, value, domain, path, secure, hostOnly } = cookie;
      found.set(JSON.stringify([name, domain, path]), { name, value, domain, path, secure, hostOnly });
    }
  }
  return [...found.values()];
}

async function handOver(id) {
  let item = await find(id);
  if (!item || item.state !== "in_progress") throw new Error("The browser is not downloading this any more.");
  await tell({ type: "open" });

  item = await find(id);
  if (!item || item.state !== "in_progress") throw new Error("The browser finished this file in the meantime.");
  const urls = recent.get(withoutHash(item.url))?.urls ?? [item.url];
  const request = {
    type: "add", url: urls[0], filename: item.filename, mime: item.mime || "",
    size: item.totalBytes,
    referrer: item.referrer || "", agent: navigator.userAgent,
    cookies: await cookiesFor(new Set([...urls, item.url]), item.cookieStoreId),
  };
  // The browser deletes its own part of the file here, so this has to come first.
  await browser.downloads.cancel(id);
  try {
    await tell(request);
  } catch (error) {
    await browser.downloads.download({ url: urls[0] });
    throw new Error(`${error.message} The browser downloads the file after all.`);
  }
  await browser.downloads.erase({ id });
}

function ask(id, problem = "") {
  const page = new URLSearchParams({ id, problem });
  return browser.windows.create({ type: "popup", url: `ask.html?${page}`, width: 540, height: 310 });
}

async function whatToDo() {
  return (await browser.storage.local.get({ mode: "ask" })).mode;
}

browser.downloads.onCreated.addListener(async item => {
  const url = withoutHash(item.url);
  if (!/^https?:/.test(url) || item.byExtensionId) return;   // also the ones started above
  if (/^text\/html\b/.test(item.mime || "")) return;    // a page that is being saved
  const mode = await whatToDo();
  if (mode === "browser") return;
  // The browser reports the download first, and the request that it came from after that.
  for (let turn = 0; turn < 6 || (turn < 30 && !recent.has(url)); turn++) await sleep(50);
  if (recent.get(url)?.form) return;                    // chunkdl cannot send the form again
  const now = await find(item.id);
  if (!now || now.state !== "in_progress") return;      // too small to bother
  if (mode === "ask") {
    await ask(item.id);
    return;
  }
  try {
    await handOver(item.id);
  } catch (error) {
    await ask(item.id, error.message);
  }
});

browser.runtime.onMessage.addListener(async message => {
  try {
    if (message.type === "hand over") await handOver(message.id);
    if (message.type === "hello") return await tell({ type: "hello" });
    return {};
  } catch (error) {
    return { error: error.message };
  }
});
