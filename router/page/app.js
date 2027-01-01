"use strict";
// How the chat page works. The router's addresses are listed in assistant\webpage.py.

const $ = (id) => document.getElementById(id);
const chatIdInAddress = () => Number(location.hash.slice(1)) || null;

let openChat = null; // the id of the chat on screen; null is a new chat
let messages = [];
let chats = [];
let waiting = null; // the request being answered: {chat, text, started}

// ---------- Small helpers ----------

/** Make an element. Text is always added as text, never as HTML. */
function make(tag, options = {}, ...children) {
  const { onclick, ...attributes } = options;
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  if (onclick) element.addEventListener("click", onclick);
  element.append(...children.filter((child) => child != null));
  return element;
}

async function request(method, path, body) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body && JSON.stringify(body),
    });
  } catch {
    throw new Error(
      "The router isn't answering. Check that the PowerShell window running " +
        "\"assistant serve\" is still open, then try again.",
    );
  }
  const reply = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(reply.error?.message || `The router sent error ${response.status}.`);
  }
  return reply;
}

function showProblem(error) {
  $("problem").textContent = error ? error.message : "";
  $("problem").hidden = !error;
}

function confirmDelete(text) {
  const dialog = $("confirm");
  $("confirm-text").textContent = text;
  dialog.returnValue = "no";
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "yes"), { once: true });
  });
}

const formatDate = (iso) =>
  new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

function dayName(iso) {
  const midnight = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const days = Math.round((midnight(new Date()) - midnight(new Date(iso))) / 86400000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  return days < 7 ? "Last 7 days" : "Older";
}

// ---------- Formatting an answer (a small part of Markdown) ----------

const INLINE =
  /(`+)([^`]|[^`].*?[^`])\1(?!`)|\*\*(?=\S)(.+?)\*\*|(?<![\w*])\*(?=[^\s*])([^*]+?)\*(?![\w*])|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|\[(\d+(?:\s*,\s*\d+)*)\]/g;

/** Turn bold, code, links and [1] into elements. onCite is called with a source's number. */
function inline(text, onCite) {
  const parts = [];
  let end = 0;
  for (const found of text.matchAll(INLINE)) {
    parts.push(text.slice(end, found.index));
    end = found.index + found[0].length;
    const [all, , code, bold, italic, label, address, numbers] = found;
    if (code) parts.push(make("code", {}, code));
    else if (bold) parts.push(make("strong", {}, ...inline(bold, onCite)));
    else if (italic) parts.push(make("em", {}, ...inline(italic, onCite)));
    else if (address) {
      parts.push(make("a", { href: address, target: "_blank", rel: "noreferrer" }, label));
    } else if (onCite) {
      for (const number of numbers.split(",").map(Number)) {
        const options = { type: "button", class: "cite", "aria-label": `Show source ${number}` };
        parts.push(make("button", { ...options, onclick: () => onCite(number) }, `[${number}]`));
      }
    } else parts.push(all);
  }
  parts.push(text.slice(end));
  return parts;
}

const FENCE = /^\s*(`{3,}|~{3,})/;
const HEADING = /^#{1,6}\s+(.*?)\s*#*$/;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const TABLE_LINE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$/;

const cells = (line) =>
  line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((cell) => cell.trim());

function prose(text, onCite) {
  const box = make("div", { class: "prose" });
  const lines = text.split("\n");
  const startsBlock = (n) =>
    FENCE.test(lines[n]) || HEADING.test(lines[n]) || ITEM.test(lines[n]) ||
    (lines[n].includes("|") && TABLE_LINE.test(lines[n + 1] ?? ""));

  let n = 0;
  while (n < lines.length) {
    const line = lines[n];
    if (!line.trim()) {
      n++;
    } else if (FENCE.test(line)) {
      const fence = line.match(FENCE)[1];
      const code = [];
      for (n++; n < lines.length && !lines[n].trim().startsWith(fence); n++) code.push(lines[n]);
      n++;
      box.append(make("pre", { tabindex: "0" }, make("code", {}, code.join("\n"))));
    } else if (HEADING.test(line)) {
      box.append(make("h3", {}, ...inline(line.match(HEADING)[1], onCite)));
      n++;
    } else if (ITEM.test(line)) {
      n = list(box, lines, n, onCite);
    } else if (startsBlock(n)) {
      const row = (tag, source) =>
        make("tr", {}, ...cells(source).map((cell) => make(tag, {}, ...inline(cell, onCite))));
      const table = make("table", {}, make("thead", {}, row("th", line)));
      const body = make("tbody");
      for (n += 2; n < lines.length && lines[n].includes("|"); n++) body.append(row("td", lines[n]));
      table.append(body);
      box.append(make("div", { class: "table" }, table));
    } else {
      const paragraph = [line];
      for (n++; n < lines.length && lines[n].trim() && !startsBlock(n); n++) paragraph.push(lines[n]);
      box.append(make("p", {}, ...inline(paragraph.join("\n"), onCite)));
    }
  }
  return box;
}

/** Add a list, with lists inside it, and return the number of the line after it. */
function list(parent, lines, n, onCite) {
  const [, first, mark] = lines[n].match(ITEM);
  const ordered = /\d/.test(mark);
  const options = ordered ? { start: String(parseInt(mark, 10)) } : {};
  const element = make(ordered ? "ol" : "ul", options);
  parent.append(element);
  while (n < lines.length) {
    const found = lines[n].match(ITEM);
    if (!found) {
      // An indented line belongs to the item above. A blank line may sit between two items.
      if (lines[n].trim() && /^\s/.test(lines[n]) && !FENCE.test(lines[n])) {
        element.lastChild.append(" ", ...inline(lines[n].trim(), onCite));
        n++;
      } else if (!lines[n].trim() && ITEM.test(lines[n + 1] ?? "")) n++;
      else break;
    } else if (found[1].length > first.length + 1) {
      n = list(element.lastChild, lines, n, onCite);
    } else if (found[1].length < first.length || /\d/.test(found[2]) !== ordered) {
      break;
    } else {
      element.append(make("li", {}, ...inline(found[3], onCite)));
      n++;
    }
  }
  return n;
}

// ---------- Showing messages ----------

function originOf(details) {
  if (details.reused) return `Saved answer from ${formatDate(details.reused.saved)}`;
  const start = details.checked ? "Checked again. " : "";
  return start + (details.sources.length ? "From your notes" : "Not from your notes");
}

function sourceList(sources) {
  const rows = sources.map((source) =>
    make("div", { class: "source" }, source.label,
      source.text ? make("div", { class: "passage" }, source.text) : null),
  );
  const count = sources.length === 1 ? "1 source" : `${sources.length} sources`;
  return make("details", { class: "sources" }, make("summary", {}, count), ...rows);
}

function answerElement(message) {
  const details = message.details;
  const sources = details.sources.length ? sourceList(details.sources) : null;
  const showSource = (number) => {
    const at = details.sources.findIndex((source) => source.label.startsWith(`[${number}]`));
    if (at < 0) return;
    sources.open = true;
    sources.querySelectorAll(".source")[at].scrollIntoView({ block: "nearest" });
  };
  const element = make("article", { class: "answer" },
    make("p", { class: "origin" }, originOf(details)),
    details.understood
      ? make("p", { class: "origin" }, `Understood as: ${details.understood}`) : null,
    details.reused && details.reused.question !== details.question
      ? make("p", { class: "origin" }, `You asked then: ${details.reused.question}`) : null,
    details.doubt
      ? make("p", { class: "doubt" }, `Treat this answer with care: ${details.doubt}.`) : null,
    prose(message.content, sources && showSource),
    sources,
  );

  const actions = make("div", { class: "actions" });
  if (details.reused) {
    actions.append(
      make("button", { type: "button", class: "check", onclick: () => checkAgain(message) },
        "Check again"),
      forgetButton(details.reused.id, "Delete saved answer"),
    );
  }
  actions.append(copyButton(message.content));
  element.append(actions);
  if (details.previous) element.append(earlierAnswer(details.previous));
  return element;
}

function earlierAnswer(old) {
  return make("section", { class: "earlier" },
    make("p", { class: "origin" },
      `Earlier answer, from ${formatDate(old.saved)}. ` +
        (old.replaced ? "The new answer replaced it." : "It is still saved.")),
    prose(old.text),
    old.replaced ? null
      : make("div", { class: "actions" }, forgetButton(old.id, "Delete earlier answer")),
  );
}

function copyButton(text) {
  const button = make("button", { type: "button" }, "Copy");
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = "Copied";
    } catch {
      button.textContent = "Couldn't copy";
    }
    setTimeout(() => (button.textContent = "Copy"), 1500);
  });
  return button;
}

function forgetButton(id, label) {
  const button = make("button", { type: "button" }, label);
  button.addEventListener("click", async () => {
    const text = "Delete this saved answer? The question will be worked out again next time.";
    if (!(await confirmDelete(text))) return;
    try {
      await request("DELETE", `/api/saved/${id}`);
      button.textContent = "Deleted";
      button.disabled = true;
    } catch (error) {
      showProblem(error);
    }
  });
  return button;
}

const questionElement = (text) => make("div", { class: "question" }, text);

function showThread() {
  const pending = waiting && waiting.chat === openChat ? waiting : null;
  const items = messages.map((m) =>
    m.role === "user" ? questionElement(m.content) : answerElement(m));
  if (pending?.text) items.push(questionElement(pending.text));
  if (pending) items.push(make("p", { class: "waiting", id: "waiting" }));
  $("thread").replaceChildren(...items);
  $("welcome").hidden = items.length > 0;
  $("delete").hidden = openChat === null;
  $("delete").disabled = Boolean(pending);
  $("send").disabled = Boolean(waiting);
  for (const button of document.querySelectorAll(".check")) button.disabled = Boolean(waiting);
  const title = chats.find((chat) => chat.id === openChat)?.title;
  $("title").textContent = title || "New chat";
  showSeconds();
}

function showSeconds() {
  if (!$("waiting")) return;
  const seconds = Math.floor((Date.now() - waiting.started) / 1000);
  $("waiting").textContent = `Working on it${seconds ? `, ${seconds} s` : ""}`;
}

/** Scroll to the newest question, or to the newest answer if it was checked again. */
function scrollToNewest() {
  const last = $("thread").lastElementChild;
  const before = last?.previousElementSibling;
  (before?.matches(".question") ? before : last)?.scrollIntoView({ block: "start" });
}

function showChats() {
  const items = [];
  let day = "";
  for (const chat of chats) {
    if (dayName(chat.updated) !== day) {
      day = dayName(chat.updated);
      items.push(make("li", { class: "day" }, day));
    }
    const options = { type: "button", title: chat.title, onclick: () => goTo(chat.id) };
    if (chat.id === openChat) options["aria-current"] = "page";
    items.push(make("li", {}, make("button", options, chat.title)));
  }
  if (!items.length) items.push(make("li", { class: "day" }, "Your chats will be listed here."));
  $("chats").replaceChildren(...items);
}

// ---------- What the buttons do ----------

async function loadChats() {
  chats = (await request("GET", "/api/chats")).chats;
  showChats();
}

function goTo(chat) {
  closeMenu();
  if (chat === openChat) return $("text").focus();
  if (chat === null) {
    history.pushState(null, "", location.pathname);
    openFromAddress();
  } else {
    location.hash = chat; // calls openFromAddress
  }
}

async function openFromAddress() {
  const chat = chatIdInAddress();
  showProblem(null);
  openChat = chat;
  messages = [];
  try {
    const loaded = chat ? (await request("GET", `/api/chats/${chat}`)).messages : [];
    if (openChat !== chat) return; // another chat was picked meanwhile
    messages = loaded;
  } catch (error) {
    if (openChat !== chat) return;
    openChat = null;
    history.replaceState(null, "", location.pathname);
    showProblem(error);
  }
  showChats();
  showThread();
  scrollToNewest();
  $("text").focus();
}

/** Send something that takes the model a while, then show the chat it belongs to. */
async function work(path, body, text) {
  const job = { chat: openChat, text, started: Date.now() };
  waiting = job;
  showProblem(null);
  showThread();
  $("waiting").scrollIntoView({ block: "end" });
  let reply = null;
  let problem = null;
  try {
    reply = await request("POST", path, body);
  } catch (error) {
    problem = error;
  }
  waiting = null;
  const stillHere = openChat === job.chat;
  if (reply && stillHere) {
    openChat = reply.chat;
    messages = reply.messages;
    history.replaceState(null, "", `#${reply.chat}`);
  }
  await loadChats().catch(() => {});
  showThread();
  if (reply && stillHere) scrollToNewest();
  if (problem) {
    if (text && !$("text").value) setText(text); // so nothing has to be typed again
    showProblem(problem);
  }
}

function send() {
  const text = $("text").value.trim();
  if (!text || waiting) return;
  setText("");
  const body = openChat === null ? { text } : { chat: openChat, text };
  work("/api/ask", body, text);
}

function checkAgain(message) {
  if (!waiting) work("/api/check", { message: message.id }, "");
}

async function deleteChat() {
  const chat = openChat;
  const text =
    "Delete this chat? This can't be undone. Saved answers stay, so the same questions are still quick.";
  if (!(await confirmDelete(text))) return;
  try {
    await request("DELETE", `/api/chats/${chat}`);
    if (openChat === chat) goTo(null);
    await loadChats();
  } catch (error) {
    showProblem(error);
  }
}

async function showStatus() {
  const status = await request("GET", "/api/status");
  const passages = status.passages.toLocaleString();
  $("status").textContent = status.passages
    ? `${status.model}, with ${passages} passages from your notes. Paid model off.`
    : "Your notes aren't indexed yet. The router's window shows its progress.";
}

function setText(text) {
  $("text").value = text;
  fitText();
}

function fitText() {
  $("text").style.height = "auto";
  $("text").style.height = `${$("text").scrollHeight}px`;
}

function closeMenu() {
  document.body.classList.remove("menu-open");
  $("menu").setAttribute("aria-expanded", "false");
}

$("form").addEventListener("submit", (event) => {
  event.preventDefault();
  send();
});
$("text").addEventListener("input", fitText);
$("text").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    send();
  }
});
$("new").addEventListener("click", () => goTo(null));
$("delete").addEventListener("click", deleteChat);
$("menu").addEventListener("click", (event) => {
  event.stopPropagation();
  document.body.classList.add("menu-open");
  $("menu").setAttribute("aria-expanded", "true");
  $("new").focus();
});
document.addEventListener("click", (event) => {
  if (!$("sidebar").contains(event.target)) closeMenu();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeMenu();
});
window.addEventListener("popstate", openFromAddress);
setInterval(showSeconds, 1000);

loadChats().then(openFromAddress).then(showStatus).catch(showProblem);
