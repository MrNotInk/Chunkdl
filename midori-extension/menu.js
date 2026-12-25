"use strict";

const status = document.getElementById("status");

browser.storage.local.get({ mode: "ask" }).then(({ mode }) => {
  for (const choice of document.querySelectorAll("input")) {
    choice.checked = choice.value === mode;
    choice.addEventListener("change", () => browser.storage.local.set({ mode: choice.value }));
  }
});

browser.runtime.sendMessage({ type: "hello" }).then(answer => {
  status.textContent = answer.error ?? `Connected to chunkdl ${answer.version}.`;
  status.className = answer.error ? "problem" : "muted";
});
