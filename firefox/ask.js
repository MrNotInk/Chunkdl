"use strict";

const query = new URLSearchParams(location.search);
const id = Number(query.get("id"));
const [name, about, status, yes, no] = ["name", "about", "status", "yes", "no"]
  .map(key => document.getElementById(key));
let busy = false;

function size(bytes) {
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let unit = 0;
  for (; bytes >= 1024 && unit < units.length - 1; unit++) bytes /= 1024;
  return `${bytes.toFixed(unit ? 1 : 0)} ${units[unit]}`;
}

function say(text, problem = false) {
  status.textContent = text;
  status.className = problem ? "problem" : "";
}

function finish(text, problem = false) {
  say(text, problem);
  yes.remove();
  no.textContent = "Close";
  no.disabled = false;
  no.focus();
}

async function look() {
  const [item] = await browser.downloads.search({ id });
  if (busy || !yes.isConnected) return;
  if (!item || item.state !== "in_progress") {
    if (!query.get("problem") && !status.textContent) window.close();  // nothing left to ask
    finish(item?.state === "complete" ? "The browser has already finished this file." : "This download was stopped.");
    return;
  }
  name.textContent = item.filename.split("/").pop();
  about.textContent = [item.totalBytes > 0 ? size(item.totalBytes) : "", `from ${new URL(item.url).host}`]
    .filter(Boolean).join(" ");
}

yes.addEventListener("click", async () => {
  busy = yes.disabled = no.disabled = true;
  say("Opening chunkdl…");
  const answer = await browser.runtime.sendMessage({ type: "hand over", id });
  if (!answer.error) {
    window.close();
    return;
  }
  busy = yes.disabled = no.disabled = false;
  const [item] = await browser.downloads.search({ id });
  if (item?.state === "in_progress") {
    say(answer.error, true);
    yes.textContent = "Try again";
  } else {
    finish(answer.error, true);
  }
});
no.addEventListener("click", () => window.close());
addEventListener("keydown", event => { if (event.key === "Escape") window.close(); });

look().then(() => {
  if (query.get("problem") && yes.isConnected) {
    say(query.get("problem"), true);
    yes.textContent = "Try again";
  } else if (query.get("problem")) {
    finish(query.get("problem"), true);
  }
});
setInterval(look, 500);
yes.focus();
