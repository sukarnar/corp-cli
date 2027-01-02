"use strict";

const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};

// The token arrives after "#". Keep it for reloads, and take it out of the address bar.
if (location.hash.length > 1) {
  sessionStorage.setItem("token", location.hash.slice(1));
  history.replaceState(null, "", location.pathname);
}
const token = sessionStorage.getItem("token") || "";

let skill = null;
let files = [];
let reading = 0; // documents whose text is not there yet
let sounds = []; // recordings to turn into text
let busy = false;
let recorder = null; // while the microphone is on
let voice = false; // the speech model is needed for speaking
let picture = false; // the next message describes a picture

async function api(path, body) {
  let response;
  try {
    response = await fetch(`/api/${path}`, {
      method: body ? "POST" : "GET",
      headers: { "X-Llmc-Token": token },
      body: body && JSON.stringify(body),
    });
  } catch {
    throw new Error("llmc is not running any more. Start it again in the terminal.");
  }
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}));
    throw Object.assign(new Error(problem.error || response.statusText), { hint: problem.hint });
  }
  return response;
}
const get = async (path) => (await api(path)).json();
const attempt = (action) => async (...args) => {
  try {
    await action(...args);
  } catch (error) {
    show({ type: "error", text: error.message, hint: error.hint });
  }
};

// --- Markdown. Built from DOM nodes, never HTML strings: replies are untrusted. ---

let localLink = null; // set while the documentation is drawn: its links may lead to other parts of it

function inline(text) {
  const out = [];
  const plain = /(`+)([\s\S]+?)\1|\*\*([\s\S]+?)\*\*|(?<![\w*])\*([^\s*](?:[^*\n]*[^\s*])?)\*(?!\w)|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g;
  const rule = localLink ? new RegExp(plain.source.replace("https?:\\/\\/", ""), "g") : plain;
  let at = 0;
  for (const m of text.matchAll(rule)) {
    out.push(text.slice(at, m.index));
    if (m[1]) out.push(el("code", { textContent: m[2] }));
    else if (m[3]) out.push(el("strong", {}, ...inline(m[3])));
    else if (m[4]) out.push(el("em", {}, ...inline(m[4])));
    else if (!/^https?:/.test(m[6])) out.push(localLink(m[5], m[6]));
    // The full address is shown, so a link cannot disguise where it goes.
    else out.push(m[5] === m[6] ? "" : `${m[5]} `, el("a", { href: m[6], target: "_blank", rel: "noopener noreferrer", textContent: m[6] }));
    at = m.index + m[0].length;
  }
  out.push(text.slice(at));
  return out;
}

function codeBlock(text) {
  const copy = el("button", { type: "button", textContent: "Copy" });
  copy.onclick = async () => {
    await navigator.clipboard.writeText(text);
    copy.textContent = "Copied";
    setTimeout(() => (copy.textContent = "Copy"), 1500);
  };
  return el("div", { className: "code" }, el("pre", {}, el("code", { textContent: text })), copy);
}

function list(lines) {
  const item = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
  const root = [];
  const stack = [];
  for (const line of lines) {
    const m = line.match(item);
    if (!m) {
      stack.at(-1).node.lastChild.append("\n", ...inline(line.trim()));
      continue;
    }
    const indent = m[1].length;
    while (stack.length > 1 && indent < stack.at(-1).indent) stack.pop();
    if (!stack.length || indent > stack.at(-1).indent + 1) {
      const ordered = /\d/.test(m[2]);
      const node = el(ordered ? "ol" : "ul");
      if (ordered) node.start = parseInt(m[2], 10);
      if (stack.length) stack.at(-1).node.lastChild.append(node);
      else root.push(node);
      stack.push({ indent, node });
    }
    stack.at(-1).node.append(el("li", {}, ...inline(m[3])));
  }
  return root;
}

function table(lines) {
  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map((c) => c.trim().replaceAll("\\|", "|"));
  const row = (line, tag) => el("tr", {}, ...cells(line).map((c) => el(tag, {}, ...inline(c))));
  return el("div", { className: "table" }, el("table", {},
    el("thead", {}, row(lines[0], "th")),
    el("tbody", {}, ...lines.slice(2).map((l) => row(l, "td")))));
}

function markdown(text) {
  const lines = text.replaceAll("\r\n", "\n").split("\n");
  const out = [];
  const isItem = (l) => /^\s*([-*+]|\d+[.)])\s+/.test(l);
  const isTable = (i) => lines[i]?.includes("|") && /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/.test(lines[i + 1] || "") && lines[i + 1].includes("|");
  const special = (i) => /^\s*(```|~~~)/.test(lines[i]) || /^#{1,6}\s/.test(lines[i]) || /^>/.test(lines[i]) || isItem(lines[i]) || isTable(i);
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const fence = line.match(/^(\s*)(`{3,}|~{3,})/);
    if (fence) {
      const body = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith(fence[2]); i++) {
        body.push(lines[i].startsWith(fence[1]) ? lines[i].slice(fence[1].length) : lines[i]);
      }
      i++;
      out.push(codeBlock(body.join("\n")));
    } else if (/^#{1,6}\s/.test(line)) {
      out.push(el("h3", {}, ...inline(line.replace(/^#+\s+/, ""))));
      i++;
    } else if (/^>/.test(line)) {
      const body = [];
      while (i < lines.length && /^>/.test(lines[i])) body.push(lines[i++].replace(/^>\s?/, ""));
      out.push(el("blockquote", {}, ...markdown(body.join("\n"))));
    } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
      out.push(el("hr"));
      i++;
    } else if (isTable(i)) {
      const body = [];
      while (i < lines.length && lines[i].includes("|")) body.push(lines[i++]);
      out.push(table(body));
    } else if (isItem(line)) {
      const body = [];
      while (i < lines.length && (isItem(lines[i]) || /^\s+\S/.test(lines[i]) && !/^\s*(```|~~~)/.test(lines[i]))) body.push(lines[i++]);
      out.push(...list(body));
    } else if (line.trim()) {
      const body = [line];
      for (i++; i < lines.length && lines[i].trim() && !special(i); i++) body.push(lines[i]);
      out.push(el("p", {}, ...inline(body.join("\n"))));
    } else i++;
  }
  return out;
}

// --- The conversation ---

let last = null; // the entry that streamed text is added to
let openTools = []; // tools still running; a helper agent's are inside its run_agent
let drawing = false;
let checklist = null; // of the latest question; it stays in place and changes
let turn = null; // the latest question, its answer and the tools used, to make a test of it

function follow(change) {
  const box = $("scroll");
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  change();
  if (atEnd) box.scrollTop = box.scrollHeight;
}

function draw() {
  drawing = false;
  const entry = last;
  if (!entry) return;
  follow(() => {
    if (entry.type === "text") {
      entry.node.replaceChildren(...markdown(entry.text));
      const table = Boolean(entry.node.querySelector("table"));
      entry.save.lastChild.hidden = !table;
      entry.save.hidden = !table && entry.text.length < 300; // not under every "Done."
    }
    else entry.node.lastChild.textContent = entry.text;
  });
}

function fold(title, text) {
  return el("details", { className: "fold" }, el("summary", { textContent: title }), el("pre", { textContent: text }));
}

function difference(text) {
  const code = el("pre");
  for (const line of text.split("\n")) {
    const kind = /^\+(?!\+\+)/.test(line) ? "add" : /^-(?!--)/.test(line) ? "del" : "";
    code.append(el("span", { className: kind, textContent: `${line}\n` }));
  }
  return code;
}

function approval(event) {
  const plan = event.tool === "propose_plan";
  const code = plan ? el("div", { className: "reply proposal" }, ...markdown(event.details)) : difference(event.details);
  if (plan) code.append(el("p", { className: "help", textContent: "If you agree, it can create and change files in the working folder for this request without asking again. It still asks before it runs any other command, or changes hidden files or likely secrets. You can review and undo the changes afterwards." }));
  const heading = el("h3", { textContent: plan ? "The plan" : `${event.tool} needs your approval`, tabIndex: -1 });
  const buttons = el("div", { className: "buttons" });
  const node = el("div", { className: "approval", role: "group" }, heading, code, buttons);
  const settle = (answer) => {
    const text = plan ? { yes: "You agreed to this plan.", no: "You did not agree. Write what should be different." }[answer] : { yes: "You allowed this.", always: `You allowed ${event.tool} until llmc is closed.`, no: "Not allowed." }[answer];
    buttons.replaceWith(el("p", { className: "answer", textContent: text }));
  };
  node.settle = () => buttons.isConnected && settle("no");
  if (event.answer) settle(event.answer);
  else {
    const choices = plan ? [["yes", "Start"], ["no", "Do not start"]] : [["yes", "Allow once"], ["no", "Do not allow"]];
    if (event.repeatable) choices.push(["always", `Always allow ${event.tool}`]);
    for (const [answer, label] of choices) {
      buttons.append(el("button", { type: "button", textContent: label, onclick: attempt(async () => {
        for (const b of buttons.children) b.disabled = true;
        await api("answer", { id: event.id, answer });
        settle(answer);
        status("Working…");
      }) }));
    }
    // Focus the heading, not a button, so a stray Enter cannot approve anything.
    if (busy) setTimeout(() => {
      heading.focus();
      node.scrollIntoView({ block: "nearest" });
    });
  }
  return node;
}

function download(data, type, name) {
  const bytes = Uint8Array.from(atob(data), (c) => c.charCodeAt(0));
  const href = URL.createObjectURL(new Blob([bytes], { type }));
  el("a", { href, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(href), 60000);
}
const stamped = (name, kind) => {
  const now = new Date();
  return `${name}-${new Date(now - now.getTimezoneOffset() * 60000).toISOString().slice(0, 19).replace(/\D/g, "")}.${kind}`;
};

function saving(entry) {
  const button = (kind, label) => el("button", { type: "button", textContent: label, onclick: attempt(async () => {
    const { data } = await (await api("export", { kind, text: entry.text })).json();
    download(data, "application/octet-stream", stamped("answer", kind));
  }) });
  return el("div", { className: "reuse", hidden: true }, button("docx", "Save as Word"), button("xlsx", "Save as Excel"));
}

function drawn(event) {
  const type = `image/${event.kind}`;
  const box = $("scroll");
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  const image = el("img", { alt: event.about, src: `data:${type};base64,${event.data}` });
  image.onload = () => { if (atEnd) box.scrollTop = box.scrollHeight; };
  const save = el("button", { type: "button", textContent: "Download", onclick: () => {
    download(event.data, type, stamped("picture", event.kind.replace("jpeg", "jpg")));
  } });
  return el("div", { className: "picture" }, image, save);
}

const STEP = { done: ["✓", "Done"], now: ["▸", "Working on it"], "left out": ["–", "Not needed"], open: ["○", "To do"] };

function tick(steps) {
  if (!checklist) {
    checklist = el("details", { className: "checklist live", open: true }, el("summary"), el("ol"));
    follow(() => $("log").append(checklist));
  }
  const needed = steps.filter(([state]) => state !== "left out");
  follow(() => {
    checklist.firstChild.textContent = `Checklist: ${needed.filter(([state]) => state === "done").length} of ${needed.length} done`;
    checklist.lastChild.replaceChildren(...steps.map(([state, text]) => el("li", { className: state.replace(" ", "-") },
      el("span", { className: "sign", title: STEP[state][1], role: "img", ariaLabel: STEP[state][1], textContent: STEP[state][0] }), el("span", { textContent: text }))));
  });
  // While it stays at the top, the step that is worked on has to be visible in a long list.
  const list = checklist.lastChild, now = list.querySelector(".now");
  if (now) list.scrollTop = now.offsetTop - list.offsetTop - list.clientHeight / 2;
}

function show(event) {
  if (event.type === "text" || event.type === "thinking") {
    if (last?.type !== event.type) {
      if (drawing) draw();
      const node = event.type === "text" ? el("div", { className: "reply" }) : fold("Thinking", "");
      last = { type: event.type, node, text: "" };
      if (event.type === "text") last.save = saving(last);
      follow(() => $("log").append(last.save ? el("div", { className: "answer" }, node, last.save) : node));
    }
    last.text += event.text;
    if (turn && event.type === "text") turn.answer += event.text;
    if (!drawing) {
      drawing = true;
      requestAnimationFrame(draw);
    }
    return;
  }
  if (event.type === "waiting" || event.type === "ping") return;
  if (drawing) draw();
  last = null;
  if (event.type === "tool_done") {
    const tool = openTools.pop();
    turn?.calls.push([...tool.call, event.status]);
    if (event.status !== "ok") {
      tool.firstChild.prepend(el("span", { className: "bad", textContent: `${event.status}: ` }));
    }
    tool.lastChild.textContent += `\n\n${event.text}`;
    return;
  }
  if (event.type === "checklist") {
    if (turn) turn.answer = "";
    tick(event.steps);
    return;
  }
  let node;
  if (event.type === "user") {
    checklist?.classList.remove("live");
    checklist = null;
    openTools = [];
    turn = { ask: event.text, answer: "", calls: [] };
    const extra = [event.skill && `Skill: ${event.skill}`, event.picture && `Picture by ${event.picture}`, ...event.files.map((f) => `File: ${f}`)].filter(Boolean);
    node = el("div", { className: "user" }, el("p", { textContent: event.text }), ...extra.map((t) => el("small", { textContent: t })));
    if (event.text.trim()) {
      node.append(el("div", { className: "reuse" },
        el("button", { type: "button", textContent: "Use again", onclick: () => compose(event.text) }),
        el("button", { type: "button", textContent: "Save prompt", onclick: () => namePrompt(event.text) })));
      if ($("agent").value && !extra.length) {
        const asked = turn;
        node.lastChild.append(el("button", { type: "button", textContent: "Save as test", onclick: attempt(() => testFromChat(asked)) }));
      }
    }
  } else if (event.type === "tool") {
    node = fold(`${event.agent ? `${event.agent}: ` : ""}${event.name} ${event.arguments}`, event.arguments);
    if (event.agent) node.classList.add("helper");
    node.call = [event.name, event.arguments];
    if (turn && !event.agent) turn.answer = ""; // the answer is what comes after the last tool
    openTools.push(node);
  } else if (event.type === "approval") {
    node = approval(event);
  } else if (event.type === "transcript") {
    node = el("details", { className: "fold", open: true }, el("summary", { textContent: `Transcript of ${event.name}` }), codeBlock(event.text));
  } else if (event.type === "summary") {
    node = fold("Summary: the model now remembers this instead of the chat above", event.text);
  } else if (event.type === "image") {
    node = drawn(event);
  } else if (event.type === "paused") {
    node = el("div", { className: "paused note" }, event.text,
      el("button", { type: "button", textContent: "Continue", onclick: goOn }));
  } else if (event.type === "error") {
    node = el("div", { className: "error", role: "alert" }, el("strong", { textContent: event.text }));
    if (event.hint) node.append(el("p", { textContent: event.hint }));
  } else {
    node = el("p", { className: "note", textContent: event.text });
  }
  follow(() => $("log").append(node));
}

/** Let the model go on after it reached the limit of steps. */
function goOn() {
  if (busy || recorder) return;
  if (document.querySelector("input[name=mode]:checked")?.value === "chat") status("Choose Agent or Code first, because this work needs tools");
  else talk({ text: "Continue with the work where you stopped.", continue: true }, "Working…");
}

// --- Sending ---

const status = (text) => ($("status").textContent = text);

function setBusy(value) {
  busy = value;
  document.body.classList.toggle("busy", value);
  $("send").hidden = value;
  $("stop").hidden = !value;
  $("stop").disabled = false;
  $("clear").disabled = value;
  $("agent").disabled = value;
  $("modes").disabled = value;
  $("chats").disabled = value;
  $("speak").disabled = value;
  $("compact").disabled = value;
  status(value ? "Working…" : "");
}

async function send(event) {
  event?.preventDefault();
  const text = $("text").value;
  if (recorder || reading) return; // choose Done first, or wait for the document
  if (busy || !(text.trim() || (!picture && (files.length || sounds.length || skill)))) return;
  const [maker, missing] = picture ? ["image-model", "Choose a picture model first"] : ["audio-model", "Choose a speech model first"];
  if ((picture || sounds.length) && !$(maker).value) {
    $(maker).focus();
    status(missing);
    return;
  }
  const making = picture ? "Making the picture… this can take minutes" : sounds.length ? "Transcribing… this can take minutes" : "Working…";
  await talk(picture ? { text, picture } : { text, files, skill, audio: sounds, notes: $("notes").checked }, making, () => {
    $("text").value = "";
    grow();
    files = [];
    sounds = [];
    choose(null);
  });
}

/** Send a request whose reply comes in pieces, one JSON object per line. */
async function stream(path, body, handle, accepted = () => {}) {
  const response = await api(path, body);
  accepted();
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let rest = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    const lines = (rest + value).split("\n");
    rest = lines.pop();
    for (const line of lines) handle(JSON.parse(line));
  }
}

async function talk(body, making, accepted = () => {}) {
  setBusy(true);
  status(making);
  $("scroll").scrollTop = $("scroll").scrollHeight;
  try {
    await stream("chat", body, (item) => {
      if (item.type === "transcript") making = body.notes ? "Writing the notes… this can take minutes" : "Working…";
      if (item.type === "thinking") status("Thinking…");
      else if (item.type === "approval") status("Waiting for your approval");
      else if (item.type !== "ping") status(making);
      show(item);
    }, accepted);
  } catch (error) {
    show({ type: "error", text: error.message, hint: error.hint });
  } finally {
    for (const node of document.querySelectorAll(".approval")) node.settle();
    const hadFocus = document.activeElement === document.body || document.activeElement === $("stop");
    setBusy(false);
    if (hadFocus) $("text").focus();
    await loadLibrary();
  }
}

function showContext(context) {
  $("context").hidden = !context;
  if (!context) return;
  const { used, limit, full } = context;
  const share = limit && Math.round((used / limit) * 100);
  $("context-text").textContent = limit
    ? `About ${used.toLocaleString()} of ${limit.toLocaleString()} tokens (${share}%)`
    : `About ${used.toLocaleString()} tokens`;
  $("context-bar").hidden = !limit;
  $("context-bar").value = Math.min(share || 0, 100);
  $("context").classList.toggle("full", full);
}

function grow() {
  const box = $("text");
  box.style.height = "auto";
  box.style.height = `${box.scrollHeight + 2}px`;
  showClear();
}

function showClear() {
  $("empty-box").disabled = !($("text").value || (!picture && (files.length || sounds.length || skill)));
}

/** Empty the message box, as if the user deleted the text, so that Ctrl+Z brings it back. */
function emptyBox() {
  const box = $("text");
  box.focus();
  box.select();
  if (box.value) document.execCommand("delete");
  box.value &&= "";
  if (!picture) { // a picture is made from text only, so its files are out of sight
    files = [];
    sounds = [];
    choose(null);
  }
  grow();
}

function chips() {
  const remove = (label, action) => el("button", { type: "button", title: "Remove", ariaLabel: `Remove ${label}`, textContent: `${label} ✕`, onclick: action });
  $("chips").replaceChildren(
    ...(skill ? [remove(`Skill: ${skill}`, () => choose(null))] : []),
    ...files.map((f) => remove(f.name, () => { files = files.filter((x) => x !== f); chips(); })),
    ...sounds.map((f) => remove(f.name, () => { sounds = sounds.filter((x) => x !== f); chips(); })),
  );
  showSpeechModel();
  showClear();
}

const isTranscript = (file) => /\.(vtt|srt)$/i.test(file.name);

function showSpeechModel() {
  $("audio-box").hidden = !voice && (picture || !sounds.length);
  $("notes-box").hidden = picture || Boolean(skill) || !(sounds.length || files.some(isTranscript));
  if ($("notes-box").hidden) $("notes").checked = false;
  notesHint();
}

function notesHint() {
  if (!picture) $("text").placeholder = $("notes").checked ? "Optional: the date, who took part, what matters to you" : "Message";
}

function setPicture(on) {
  picture = on;
  $("picture").ariaPressed = String(on);
  $("picture-box").hidden = !on;
  $("chips").hidden = on;
  showSpeechModel();
  if (on) $("text").placeholder = "Describe the picture";
  showClear();
  if (!busy) status("");
}

function choose(name) {
  skill = name;
  if (name) setPicture(false); // a picture is made from text only
  for (const b of $("skills").querySelectorAll("button")) b.ariaPressed = String(b.dataset.name === name);
  chips();
}

const isSound = (file) => /^(audio|video)\//.test(file.type) || /\.(mp3|m4a|wav|webm|og[ga]|opus|flac|mp4|mpe?ga?)$/i.test(file.name);
const isDocument = (file) => /\.(docx?|docm|dot|rtf|xls[xmb]?|pdf)$/i.test(file.name);
const readData = (file) => new Promise((done, fail) => {
  const reader = new FileReader();
  reader.onload = () => done(reader.result.slice(reader.result.indexOf(",") + 1));
  reader.onerror = () => fail(new Error(`${file.name} cannot be read.`));
  reader.readAsDataURL(file);
});

const attach = attempt(async (chosen) => {
  if (chosen.length) setPicture(false);
  for (const file of chosen) {
    if (isSound(file)) {
      const total = sounds.reduce((sum, s) => sum + s.size, file.size);
      if (!file.size) throw new Error(`${file.name} is empty.`);
      if (total > 100_000_000) throw new Error("Recordings can be 100 MB together. Split them, or use llmc transcribe.");
      sounds.push({ name: file.name, size: file.size, data: await readData(file) });
      chips();
      continue;
    }
    if (isDocument(file)) {
      if (!file.size) throw new Error(`${file.name} is empty.`);
      if (file.size > 50_000_000) throw new Error(`${file.name} is larger than 50 MB.`);
      reading++;
      if (!busy) status(`Reading ${file.name}…`);
      try {
        const reply = await api("document", { name: file.name, data: await readData(file) });
        files.push({ name: file.name, text: (await reply.json()).text });
      } finally {
        reading--;
        if (!busy) status("");
        chips();
      }
      continue;
    }
    if (file.size > 2_000_000) throw new Error(`${file.name} is larger than 2 MB.`);
    const bytes = new Uint8Array(await file.arrayBuffer());
    const wide = { "255,254": "utf-16le", "254,255": "utf-16be" }[bytes.slice(0, 2).join()];
    try {
      files.push({ name: file.name, text: new TextDecoder(wide || "utf-8", { fatal: true }).decode(bytes) });
    } catch {
      throw new Error(`${file.name} is not a text, Word, Excel or PDF file.`);
    } finally {
      chips();
    }
  }
});

// --- Speaking ---

// Every speech server reads WAV, but not every one reads what browsers record.
async function toWav(blob) {
  const rate = 16000;
  const sound = await new OfflineAudioContext(1, 1, rate).decodeAudioData(await blob.arrayBuffer());
  const tracks = Array.from({ length: sound.numberOfChannels }, (_, i) => sound.getChannelData(i));
  const view = new DataView(new ArrayBuffer(44 + sound.length * 2));
  const word = (at, text) => [...text].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
  word(0, "RIFF");
  view.setUint32(4, 36 + sound.length * 2, true);
  word(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  word(36, "data");
  view.setUint32(40, sound.length * 2, true);
  for (let i = 0; i < sound.length; i++) {
    const level = tracks.reduce((sum, t) => sum + t[i], 0) / tracks.length;
    view.setInt16(44 + i * 2, Math.max(-1, Math.min(1, level)) * 32767, true);
  }
  return new File([view], "speech.wav");
}

async function record() {
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (error) {
    const reason = { NotAllowedError: "The browser may not use the microphone. Allow it for this page, or ask IT if it is blocked.", NotFoundError: "No microphone was found." }[error.name];
    throw new Error(reason || `The microphone cannot be used: ${error.message}`);
  }
  try {
    const parts = [];
    recorder = new MediaRecorder(stream);
    recorder.ondataavailable = (e) => parts.push(e.data);
    const ended = new Promise((done) => (recorder.onstop = done));
    recorder.start();
    const began = Date.now();
    const tick = () => {
      const seconds = Math.floor((Date.now() - began) / 1000);
      status(`Listening… ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`);
      if (seconds >= 600 && recorder.state === "recording") recorder.stop();
    };
    tick();
    const timer = setInterval(tick, 500);
    await ended;
    clearInterval(timer);
    return new Blob(parts, { type: recorder.mimeType });
  } finally {
    for (const track of stream.getTracks()) track.stop(); // turns the microphone off
    recorder = null;
  }
}

function insert(text) {
  const box = $("text");
  const before = box.value.slice(0, box.selectionStart);
  box.setRangeText((/\S$/.test(before) ? " " : "") + text, box.selectionStart, box.selectionEnd, "end");
  grow();
  box.focus();
}

const speak = attempt(async () => {
  const button = $("speak");
  if (recorder) {
    if (recorder.state === "recording") recorder.stop();
    return;
  }
  if (!$("audio-model").value) {
    voice = true;
    showSpeechModel();
    $("audio-model").focus();
    status("Choose a speech model first");
    return;
  }
  let problem = "";
  try {
    button.disabled = true; // until the browser allows the microphone
    const recording = record();
    const ready = setInterval(() => {
      if (!recorder) return;
      clearInterval(ready);
      button.disabled = false;
      button.textContent = "Done";
      button.ariaPressed = "true";
    }, 50);
    const blob = await recording.finally(() => clearInterval(ready));
    button.disabled = true;
    button.textContent = "Speak";
    button.ariaPressed = "false";
    status("Turning speech into text…");
    const file = await toWav(blob);
    const { text } = await (await api("dictate", { name: file.name, data: await readData(file) })).json();
    if (text) insert(text);
    else problem = "No speech was heard";
  } finally {
    button.disabled = busy;
    if (!busy) status(problem);
  }
});

// --- Saved chats and prompts ---

function compose(text) {
  const box = $("text");
  box.value = box.value.trim() ? `${text}\n\n${box.value}` : text;
  grow();
  box.focus();
}

function namePrompt(text) {
  $("prompt-name").value = "";
  $("prompt-text").textContent = text;
  $("naming-error").textContent = "";
  $("naming").showModal();
}

function savedRow(label, detail, open, remove) {
  const main = el("button", { type: "button", className: "open", title: label, onclick: open },
    el("span", { textContent: label }), el("small", { textContent: detail }));
  return el("div", { className: "row" }, main,
    el("button", { type: "button", className: "remove", title: "Delete", ariaLabel: `Delete ${label}`, textContent: "✕", onclick: remove }));
}

const regions = [...document.querySelectorAll(".region")];
let foldsKnown = false; // which regions the user folded the last time
const count = (name, number) => {
  document.querySelector(`[data-region=${name}] .count`).textContent = number ? `(${number})` : "";
};
for (const r of regions) {
  // A click, also by keyboard, but not the page itself; it takes effect only afterwards.
  r.firstElementChild.onclick = () => setTimeout(attempt(() =>
    api("regions", { closed: regions.filter((x) => !x.open).map((x) => x.dataset.region) })));
}

async function openChat(id) {
  const { notes, folder } = await (await api("open", { id })).json();
  await start();
  for (const text of notes) show({ type: "error", text });
  if (folder) {
    const go = el("button", { type: "button", textContent: "Work there", onclick: attempt(async () => {
      go.parentElement.remove();
      await moveTo(folder);
    }) });
    $("log").append(el("div", { className: "moved" }, el("span", { textContent: `This chat was held in the folder ${folder}. ` }), go));
  }
  $("scroll").scrollTop = $("scroll").scrollHeight;
  $("text").focus();
}

const loadLibrary = attempt(async () => {
  const { history: on, current, context, changed, tests, chats, prompts, closed } = await get("library");
  if (!foldsKnown) {
    foldsKnown = true;
    for (const r of regions) r.open = !closed.includes(r.dataset.region);
  }
  count("chats", chats.length);
  count("prompts", prompts.length);
  showContext(context);
  $("changed").hidden = !changed;
  $("changed-text").textContent = `${changed} file${changed === 1 ? "" : "s"} changed in Code mode${tests ? `. Tests: ${tests}` : ""}`;
  $("history-off").hidden = on;
  chatNow = current;
  if ($("chat-search").value.trim()) await findChats();
  else drawChats(chats);
  $("prompts").replaceChildren(...prompts.map((p) => savedRow(p.name, p.text.slice(0, 200), () => compose(p.text), attempt(async () => {
    if (!confirm(`Delete the prompt "${p.name}"? This cannot be undone.`)) return;
    await api("delete-prompt", { name: p.name });
    await loadLibrary();
  }))));
  if (!prompts.length) $("prompts").textContent = "None yet. Choose Save prompt under one of your messages.";
});

// --- The list of chats ---

let chatNow = ""; // the ID of the open chat
let searches = 0;

function drawChats(chats, words = []) {
  $("chat-found").textContent = "";
  $("chats").replaceChildren(...chats.map((c) => {
    const when = new Date(c.updated * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    const row = savedRow(c.title, c.agent ? `${when}, ${c.agent}` : when, attempt(async () => {
      await openChat(c.id);
      if (words.length) seek(words);
    }), attempt(async () => {
      if (!confirm(`Delete the chat "${c.title}"? This cannot be undone.`)) return;
      await api("forget", { id: c.id });
      await (c.id === chatNow ? start() : loadLibrary());
    }));
    if (c.id === chatNow) row.firstChild.ariaCurrent = "true";
    if (c.place) row.firstChild.append(el("small", {}, c.place[0], el("mark", { textContent: c.place[1] }), c.place[2]));
    return row;
  }));
  if (!chats.length && !words.length) $("chats").textContent = "None yet.";
}

const findChats = attempt(async () => {
  const text = $("chat-search").value.trim(), mine = ++searches;
  if (!text) return loadLibrary();
  const { chats, words, most } = await (await api("search", { text })).json();
  if (mine !== searches) return; // more was typed meanwhile
  drawChats(chats, words);
  $("chat-found").textContent = !chats.length ? "No chat contains all of these words." : chats.length === most ? `The latest ${most} that match` : `${chats.length} found`;
});

function seek(words) {
  // The message with most of the words, as in the list.
  const score = (node) => { const text = node.textContent.replace(/\s+/g, " ").toLowerCase(); return words.filter((w) => text.includes(w)).length; };
  if (drawing) draw();
  let best = null, most = 0;
  for (const node of $("log").querySelectorAll(":scope > .user, :scope > .answer, :scope > .fold[open]")) {
    if (score(node) > most) [best, most] = [node, score(node)];
  }
  if (!best) return;
  best.classList.add("sought");
  best.scrollIntoView({ block: "center" });
  setTimeout(() => best.classList.remove("sought"), 4000);
}

let typing;
$("chat-search").oninput = () => {
  clearTimeout(typing);
  searches++;
  typing = setTimeout(findChats, 300);
};

// --- Changes in Code mode ---

const TESTED = {
  passed: "The tests passed after the last change.",
  failed: "The tests fail.",
  "not run": "The tests did not run since the last change.",
};

function drawChanges({ files, folder, tests }) {
  $("review-tests").textContent = files.length && TESTED[tests] || "";
  $("review-tests").classList.toggle("warning", tests !== "passed");
  $("review-about").textContent = files.length
    ? `In ${folder}. Undo puts a file back as it was before the first change. Keep accepts the change, and then it cannot be undone here. This list is lost when llmc is closed; the files stay as they are.`
    : "There are no changes to review.";
  $("review-undo").hidden = $("review-keep").hidden = !files.length;
  const open = new Set([...$("review-list").querySelectorAll("details[open]")].map((d) => d.dataset.name));
  $("review-list").replaceChildren(...files.map((f) => {
    const kind = { new: "new", deleted: "deleted" }[f.kind];
    const node = el("details", { open: files.length === 1 || open.has(f.name) },
      el("summary", {}, el("strong", { textContent: f.name }), kind ? ` ${kind} ` : " ",
        el("span", { className: "add", textContent: `+${f.added}` }), " ", el("span", { className: "del", textContent: `−${f.removed}` })),
      ...(f.test ? [el("p", { className: "help warning", textContent: "This changes an existing test. Check that it still tests the same." })] : []),
      ...(f.others ? [el("p", { className: "help warning", textContent: "You or a command also changed this file." })] : []),
      difference(f.diff),
      el("div", { className: "choices" },
        el("button", { type: "button", textContent: "Undo", ariaLabel: `Undo ${f.name}`, onclick: () => review("undo", [f.name]) }),
        el("button", { type: "button", textContent: "Keep", ariaLabel: `Keep ${f.name}`, onclick: () => review("keep", [f.name]) })));
    node.dataset.name = f.name;
    return node;
  }));
}

async function review(action, names, force = false) {
  $("review-error").textContent = "";
  try {
    if (action === "undo" && !names && !confirm("Undo all changes in this list?")) return;
    const found = await (await api("review", { action, files: names, force })).json();
    if (found.others) {
      if (confirm(`You or a command also changed: ${found.others.join(", ")}. Undo removes those changes too. Undo anyway?`)) {
        drawChanges(await (await api("review", { action, files: names, force: true })).json());
      }
    } else drawChanges(found);
  } catch (error) {
    $("review-error").textContent = [error.message, error.hint].filter(Boolean).join(". ");
    drawChanges(await get("changes"));
  }
  await loadLibrary();
}

const openReview = attempt(async () => {
  $("review-error").textContent = "";
  $("review-list").replaceChildren();
  drawChanges(await get("changes"));
  $("review").showModal();
});

// --- Side panel ---

const loadModels = attempt(async () => {
  const box = $("model");
  try {
    const { models, model, image_model, audio_model } = await get("models");
    const names = model && !models.includes(model) ? [model, ...models] : models;
    box.replaceChildren(...names.map((n) => new Option(n, n, false, n === model)));
    if (!model) {
      box.prepend(new Option(names.length ? "Choose a model" : "No models on this server", ""));
      box.value = "";
    }
    for (const [id, chosen] of [["image-model", image_model], ["audio-model", audio_model]]) {
      const known = chosen && !models.includes(chosen) ? [chosen, ...models] : models;
      $(id).replaceChildren(...known.map((n) => new Option(n, n, false, n === chosen)));
      if (!chosen) {
        $(id).prepend(new Option("Choose a model", ""));
        $(id).value = "";
      }
    }
  } catch (error) {
    box.replaceChildren(new Option("Not available", ""));
    throw error;
  }
});

const activity = attempt(async () => {
  const { on, entries } = await get("activity");
  const items = entries.map((e) => el("li", { className: e.status === "ok" ? "" : "problem" },
    el("strong", { textContent: (e.agent ? `${e.agent}: ` : "") + e.tool }),
    el("span", { textContent: [e.time, e.status, e.approval, `${e.seconds} s`].filter(Boolean).join(" · ") }),
    ...[e.arguments, e.detail].filter(Boolean).map((text) => el("p", { className: "path", textContent: text }))));
  const about = on
    ? "The latest 200 tool calls of the last 30 days. llmc activity shows and exports more."
    : "Recording is off. Only older calls are shown.";
  $("report-title").textContent = "Activity";
  $("report-body").replaceChildren(el("p", { textContent: about }),
    items.length ? el("ol", { className: "activity" }, ...items) : el("p", { textContent: "No tool was used yet." }));
  $("report").showModal();
});

// --- Schedules ---

const DAYS = [["mon", "Mon"], ["tue", "Tue"], ["wed", "Wed"], ["thu", "Thu"], ["fri", "Fri"], ["sat", "Sat"], ["sun", "Sun"]];
let plans = { agents: [], schedules: [] };
let editing = null; // the schedule in the form, if it is not a new one
let polling = 0;

/** Problems are shown in the dialog, because it covers the chat. */
const reporting = (id) => (action) => async (...args) => {
  $(id).textContent = "";
  try {
    await action(...args);
  } catch (error) {
    $(id).textContent = [error.message, error.hint].filter(Boolean).map((text) => text.replace(/\.$/, "")).join(". ");
    $(id).scrollIntoView({ block: "nearest" });
  }
};
const planned = reporting("planner-error");
const runTime = (run) => new Date(run.time * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
const small = (label, action) => el("button", { type: "button", textContent: label, onclick: planned(action) });

function when(plan) {
  const days = plan.days.length === 7 ? "Daily" : plan.days.join() === "mon,tue,wed,thu,fri" ? "Workdays"
    : DAYS.filter(([d]) => plan.days.includes(d)).map(([, label]) => label).join(", ");
  return `${days} at ${plan.times.join(", ")}`;
}

function outcome(run) {
  const text = { ok: "done", nothing: "nothing to report", failed: "failed" }[run.status];
  const node = el("span", {}, `${runTime(run)}: `, el("span", { className: run.status === "failed" ? "warning" : "", textContent: text }), " ");
  if (run.chat) node.append(small("Open answer", async () => {
    await openChat(run.chat);
    closePlanner();
  }));
  return node;
}

function card(plan) {
  const act = (label, action) => small(label, async () => {
    await api("schedule", { action, name: plan.name });
    await loadPlans();
  });
  const [latest, ...older] = plan.runs;
  const state = plan.running ? "Running now…" : plan.paused ? "Paused"
    : plan.missing ? "Does not run: Windows no longer has this task. Choose Repair to add it again." : "";
  const node = el("div", { className: "plan" },
    el("h3", {}, plan.name, el("small", { textContent: ` · ${plan.agent} · ${when(plan)}` })),
    el("p", { className: "task", textContent: plan.task }));
  node.dataset.name = plan.name;
  if (state) node.append(el("p", { className: "help state", textContent: state }));
  node.append(el("p", { className: "help" }, ...(latest ? ["Last run ", outcome(latest)] : ["Has not run yet."])));
  if (latest?.status === "failed") node.append(el("p", { className: "help warning", textContent: latest.text }));
  if (latest?.denied.length) {
    node.append(el("p", { className: "help warning", textContent: `Not allowed, because nobody was there to approve it: ${latest.denied.join(", ")}. Choose Edit to allow it.` }));
  }
  if (older.length) {
    node.append(el("details", {}, el("summary", { textContent: "Earlier runs" }), el("ul", {}, ...older.map((r) => el("li", {}, outcome(r))))));
  }
  const buttons = plan.running ? [act("Stop", "stop")] : [
    act("Try now", "run"), small("Edit", () => openForm(plan)),
    plan.paused ? act("Resume", "resume") : plan.missing ? act("Repair", "resume") : act("Pause", "pause"),
    small("Remove", async () => {
      if (!confirm(`Remove the schedule "${plan.name}"? Its answers stay in your chats.`)) return;
      await api("schedule", { action: "remove", name: plan.name });
      await loadPlans();
    })];
  node.append(el("div", { className: "choices" }, ...buttons));
  return node;
}

async function loadPlans() {
  clearTimeout(polling);
  const before = JSON.stringify(plans.schedules);
  plans = await get("schedules");
  $("planner-about").textContent = plans.problem
    || `An agent works at these times while you are signed in to Windows. New ones work in ${plans.folder}. Answers are deleted after ${plans.keep_days} days, unless you continue the chat.`;
  $("plan-new").disabled = Boolean(plans.problem) || !plans.agents.length;
  if (JSON.stringify(plans.schedules) !== before || !$("plans").children.length) { // or the focus would get lost
    const focused = document.activeElement?.closest?.(".plan")?.dataset.name;
    $("plans").replaceChildren(...plans.schedules.map(card));
    if (focused) $("plans").querySelector(`[data-name="${focused}"] .choices button`)?.focus();
    if (!plans.schedules.length) {
      $("plans").append(el("p", { className: "plan", textContent: plans.agents.length ? "No schedules yet." : "You have no agents yet. Install one with llmc add." }));
    }
  }
  if ($("planner").open && plans.schedules.some((p) => p.running)) polling = setTimeout(planned(loadPlans), 2000);
}

function closePlanner() {
  clearTimeout(polling);
  $("planner").close();
  loadLibrary(); // runs add chats
}

function timeField(value) {
  const field = el("input", { type: "time", required: true, value, ariaLabel: "Time" });
  const row = el("span", {}, field);
  if ($("plan-times").children.length) {
    row.append(" ", el("button", { type: "button", title: "Remove", ariaLabel: "Remove this time", textContent: "✕", onclick: () => row.remove() }));
  }
  $("plan-times").append(row);
  return field;
}

function showForm(on) {
  $("plan-form").hidden = !on;
  $("planner-list").hidden = on;
  $("planner-title").textContent = !on ? "Schedules" : editing ? `Edit ${editing.name}` : "New schedule";
}

const toolBox = (name, about, checked) => {
  const box = el("input", { type: "checkbox", value: name, checked });
  return el("label", {}, box, el("div", {}, name, " ", el("span", { textContent: about })));
};

async function showTools(allowed) {
  const agent = $("plan-agent").value;
  $("plan-agent-about").textContent = plans.agents.find((a) => a.name === agent)?.about || "";
  $("plan-save").disabled = true; // until it is known what the agent may use
  const found = await (await api("schedule-tools", { agent, name: editing?.name })).json();
  if (agent !== $("plan-agent").value) return; // another one was chosen meanwhile
  const help = (text, more = "") => el("p", { className: `help ${more}`, textContent: text });
  const gone = allowed.filter((name) => !found.free.includes(name) && !found.blocked.some((t) => t.name === name));
  const boxes = [...found.blocked.map((t) => toolBox(t.name, t.about, allowed.includes(t.name))),
    ...gone.map((name) => toolBox(name, "is not available now. Untick it, or check its server with llmc mcp.", true))];
  $("plan-tools").replaceChildren(el("legend", { textContent: "Tools" }),
    help(`It works in ${found.folder} and always uses: ${found.free.join(", ") || "nothing"}.`));
  if (boxes.length) {
    $("plan-tools").append(help("It can use these only if you tick them, because nobody is there to approve. A document, email or web page it reads can mislead it, so tick only what you would accept without looking:"),
      el("div", { className: "list" }, ...boxes));
  }
  if (found.never.length) $("plan-tools").append(help(`Never in a schedule, because they need your approval every time: ${found.never.join(", ")}.`));
  if (found.project) $("plan-tools").append(help("This agent's file is in the project folder. Whoever can change that folder can change what it does.", "warning"));
  $("plan-save").disabled = false;
}

async function openForm(plan) {
  if (plans.problem) throw new Error(plans.problem);
  editing = plan;
  $("plan-name").value = plan?.name || "";
  $("plan-name").readOnly = Boolean(plan);
  const names = plans.agents.map((a) => a.name);
  if (plan && !names.includes(plan.agent)) names.unshift(plan.agent);
  $("plan-agent").replaceChildren(...names.map((n) => new Option(n, n)));
  const wanted = plan?.agent || $("agent").value;
  if (names.includes(wanted)) $("plan-agent").value = wanted;
  $("plan-task").value = plan?.task || "";
  const days = plan?.days || ["mon", "tue", "wed", "thu", "fri"];
  $("plan-days").replaceChildren(...DAYS.map(([d, label]) => el("label", {}, el("input", { type: "checkbox", value: d, checked: days.includes(d) }), label)));
  $("plan-times").replaceChildren();
  for (const time of plan?.times || ["08:30"]) timeField(time);
  $("plan-notify").value = plan?.notify || "always";
  const models = [...$("model").options].map((o) => o.value).filter(Boolean);
  if (plan?.model && !models.includes(plan.model)) models.unshift(plan.model);
  $("plan-model").replaceChildren(new Option("The agent's own, or the default", ""), ...models.map((n) => new Option(n, n)));
  $("plan-model").value = plan?.model || "";
  $("plan-tools").replaceChildren();
  showForm(true);
  $(plan ? "plan-task" : "plan-name").focus();
  await showTools(plan?.allow || []);
}

const ticked = (id) => [...$(id).querySelectorAll("input:checked")].map((box) => box.value);

const savePlan = planned(async () => {
  $("plan-save").disabled = true;
  try {
    const reply = await api("schedule", {
      action: "save", replace: Boolean(editing), name: $("plan-name").value, agent: $("plan-agent").value,
      task: $("plan-task").value, days: ticked("plan-days"), times: [...$("plan-times").querySelectorAll("input")].map((t) => t.value),
      allow: ticked("plan-tools"), notify: $("plan-notify").value, model: $("plan-model").value,
    });
    const { note } = await reply.json();
    showForm(false);
    await loadPlans();
    if (note) $("planner-error").textContent = note;
  } finally {
    $("plan-save").disabled = false;
  }
});

const openPlanner = attempt(async () => {
  $("planner-error").textContent = "";
  $("plans").replaceChildren();
  showForm(false);
  await loadPlans();
  $("planner").showModal();
  if (plans.schedules.some((p) => p.running)) await loadPlans(); // goes on asking now that it is open
});

// --- Agents ---

let crew = { agents: [], tools: [] };
let member = null; // the agent in the form, if it is not a new one
let crewChanged = false;
let untouched = ""; // the form as it was opened
const guarded = reporting("crew-error");
const press = (label, action) => el("button", { type: "button", textContent: label, onclick: guarded(action) });

function memberCard(a) {
  const node = el("div", { className: "plan" },
    el("h3", {}, a.name, el("small", { textContent: a.name === crew.current && a.used ? " · in use" : "" })));
  if (a.about) node.append(el("p", { className: "task", textContent: a.about }));
  if (a.replaced_by) {
    node.append(el("p", { className: "help state", textContent: `Not used, because the ${{ user: "one in your own folder", managed: "one from IT" }[a.replaced_by] || a.replaced_by} has the same name. Remove one of them.` }));
  } else if (a.problem) {
    node.append(el("p", { className: "help warning", textContent: `Does not work: ${a.problem}` }));
  }
  if (a.used) node.append(el("p", { className: "help", textContent: `Works in ${a.works_in}${a.folder ? "" : ", the working folder"}` }));
  if (a.schedules.length) node.append(el("p", { className: "help", textContent: `Used by the schedule${a.schedules.length > 1 ? "s" : ""} ${a.schedules.join(", ")}` }));
  if (a.tests) node.append(el("p", { className: /failed|mistake/.test(a.tests) ? "help warning" : "help", textContent: a.tests }));
  const origin = { project: " (in the project folder)", managed: " (from IT, cannot be changed)" }[a.source] || "";
  node.append(el("p", { className: "path", textContent: a.path + origin }));
  const buttons = [];
  if (a.used && !a.problem && a.name !== crew.current) {
    buttons.push(press("Use", async () => {
      await api("settings", { agent: a.name });
      crewChanged = true;
      closeCrew();
    }));
  }
  if (a.editable) buttons.push(press("Edit", () => openMember(a)));
  if (a.body) buttons.push(press("Copy", () => openMember(a, true)));
  if (a.used) buttons.push(press("Tests", () => openTests(a.name)));
  if (a.ready_made && a.used) buttons.push(press("Set up", () => setUp(a.name)));
  if (a.editable) {
    buttons.push(press("Remove", async () => {
      const plans = a.schedules.length ? ` The schedules that use it will fail: ${a.schedules.join(", ")}.` : "";
      if (!confirm(`Remove the agent "${a.name}"?${plans} Its file is kept as ${a.name}.md.old, which llmc does not read.`)) return;
      await api("agent", { action: "remove", path: a.path, stamp: a.stamp });
      crewChanged = true;
      await loadCrew();
    }));
  }
  if (buttons.length) node.append(el("div", { className: "choices" }, ...buttons));
  return node;
}

async function loadCrew() {
  crew = await get("agents");
  $("crew-about").textContent = `Your own agents are files in ${crew.place}.`;
  $("members").replaceChildren(...crew.agents.map(memberCard));
  if (!crew.agents.length) $("members").append(el("p", { className: "plan", textContent: "You have no agents yet. Choose Ready-made agents to install one." }));
}

function showView(id, title) {
  for (const view of ["crew-list", "member-form", "ready-view", "setup-view", "share-view", "import-view", "tests-view", "test-form"]) $(view).hidden = view !== id;
  $("crew").scrollTop = 0;
  $("crew-title").textContent = title;
}
const showMember = (on) => showView(on ? "member-form" : "crew-list", !on ? "Agents" : member ? `Edit ${member.name}` : "New agent");
const toCrew = guarded(async () => {
  await loadCrew();
  showView("crew-list", "Agents");
});

function memberTools(chosen) {
  const asks = { no: "", yes: " Asks first.", "every time": " Asks every time." };
  const groups = new Map([["Not available now", chosen.filter((n) => !crew.tools.some((t) => t.name === n))
    .map((name) => ({ name, about: "", asks: "no" }))]]);
  for (const tool of crew.tools) groups.set(tool.group, [...(groups.get(tool.group) || []), tool]);
  const boxes = [...groups].filter(([, tools]) => tools.length).map(([name, tools]) => {
    const total = el("span", { className: "help" });
    const node = el("details", { open: tools.some((t) => chosen.includes(t.name)) }, el("summary", {}, name, " ", total),
      el("div", { className: "list" }, ...tools.map((t) => toolBox(t.name, t.about + asks[t.asks], chosen.includes(t.name)))));
    const recount = () => (total.textContent = `${node.querySelectorAll("input:checked").length} of ${tools.length}`);
    node.onchange = recount;
    recount();
    return node;
  });
  $("member-tools").replaceChildren(el("legend", { textContent: "Tools it may use" }),
    el("p", { className: "help", textContent: "Tick only what it needs: with fewer tools, a model makes fewer mistakes. Tools from servers and your own tools come from config.toml." }), ...boxes);
}

const memberValues = () => ({
  name: $("member-name").value, description: $("member-about").value, body: $("member-body").value, tools: ticked("member-tools"),
  folder: $("member-folder").value, model: $("member-model").value,
});

function openMember(a, copy = false) {
  member = copy ? null : a;
  $("member-name").value = !a ? "" : copy ? `${a.name}-copy` : a.name;
  $("member-name").readOnly = Boolean(member);
  $("member-about").value = a?.about || "";
  $("member-body").value = a?.body || "";
  memberTools(a ? a.tools : ["read_file", "list_files", "search_files"]);
  $("member-folder").value = a?.folder || "";
  $("member-folder-about").textContent = a?.source === "project" && member
    ? `A folder inside the project ${crew.folder}. Leave it empty for the working folder.`
    : "Leave it empty for the working folder. It cannot reach files outside its folder.";
  const models = [...$("model").options].map((o) => o.value).filter(Boolean);
  if (a?.model && !models.includes(a.model)) models.unshift(a.model);
  $("member-model").replaceChildren(new Option("The one chosen in llmc", ""), ...models.map((n) => new Option(n, n)));
  $("member-model").value = a?.model || "";
  $("member-path").textContent = member ? a.path : "";
  untouched = JSON.stringify(memberValues());
  showMember(true);
  $(member ? "member-body" : "member-name").focus();
}

const saveMember = guarded(async () => {
  $("member-save").disabled = true;
  try {
    await api("agent", { action: "save", path: member?.path, stamp: member?.stamp, ...memberValues() });
    crewChanged = true;
    showMember(false);
    await loadCrew();
  } finally {
    $("member-save").disabled = false;
  }
});

function leaveMember() {
  if (JSON.stringify(memberValues()) !== untouched && !confirm("Close without saving your changes?")) return;
  $("crew-error").textContent = "";
  showMember(false);
}

function closeCrew() {
  $("crew").close();
  if (crewChanged && !busy) start();
  crewChanged = false;
}

const openCrew = attempt(async () => {
  $("crew-error").textContent = "";
  crewChanged = (await (await api("agent", { action: "reload" })).json()).changed;
  showMember(false);
  await loadCrew();
  $("crew").showModal();
});

// --- Ready-made agents ---

const ask = async (path, body) => (await api(path, body)).json();
const helpText = (text, more = "") => el("p", { className: `help ${more}`, textContent: text });

function readyCard(a) {
  const states = { installed: " · installed", update: " · update available", changed: " · yours differs from this version" };
  const install = (label, replace) => press(label, async () => {
    if (replace && !confirm(`Replace your files of "${a.name}" with the ready-made ones? The folder and model of the agent and the first section of a skill stay. Files with other changes are kept as .old files.`)) return;
    showSetup(a.name, await ask("agent", { action: "install", names: [a.name], replace }));
  });
  const buttons = a.state === "" ? [install("Install", false)] : [press("Set up", () => setUp(a.name, true))];
  if (a.state === "update") buttons.unshift(install("Update", false));
  if (a.state === "changed") buttons.unshift(install("Replace", true));
  return el("div", { className: "plan" }, el("h3", {}, a.name, el("small", { textContent: states[a.state] || "" })),
    el("p", { className: "task", textContent: a.about }), el("div", { className: "choices" }, ...buttons));
}

async function openReady() {
  const { agents } = await ask("agent", { action: "ready" });
  $("ready").replaceChildren(...agents.map(readyCard));
  $("ready-update").hidden = !agents.some((a) => a.state === "update");
  showView("ready-view", "Ready-made agents");
}

let setupBack = null; // where Done leads to

async function setUp(name, ready = false) {
  showSetup(name, await ask("agent", { action: "setup", names: [name] }), ready);
}

/** What was installed, and what is left to do by hand. */
function showSetup(name, found, ready = true) {
  setupBack = ready ? guarded(openReady) : toCrew;
  const { files, sections, steps, config, problem } = found;
  const body = $("setup");
  body.replaceChildren();
  if (files) {
    crewChanged = true;
    const words = { new: "installed", updated: "updated", merged: "updated, with your changes", replaced: "replaced", kept: "not changed, because you changed it too" };
    if (files.length) {
      body.append(el("details", { open: files.some((f) => f.state === "kept") }, el("summary", { textContent: `Files (${files.length})` }),
        el("ul", {}, ...files.map((f) => el("li", { textContent: `${f.path}: ${words[f.state]}${f.backup ? ` (the old one is ${f.backup})` : ""}` })))));
    } else body.append(el("p", { textContent: "Everything was up to date." }));
  }
  if (problem) body.append(helpText(problem, "warning"));
  const links = sections.map((text) => text.match(/^\[mcp\.(\w+)\]/)?.[1]).filter(Boolean);
  for (const kind of links) {
    body.append(el("p", {}, "It needs a connection. ", press(`Set up ${{ web: "websites", git: "repositories", outlook: "Outlook", oracle: "a database" }[kind] || kind}`, async () => {
      closeCrew();
      await openSettings(kind);
    })));
  }
  if (sections.length) {
    body.append(el("details", { open: links.length < sections.length }, el("summary", { textContent: "Add it to config.toml by hand" }),
      el("p", { textContent: `Add this at the end of ${config}, and replace what is in CAPITALS. Then choose Settings, and Restart connections.` }),
      ...sections.map((text) => codeBlock(text.trim()))));
  }
  if (steps.length) {
    body.append(el("p", { textContent: sections.length ? "Also do this:" : "Do this, if you have not yet:" }),
      el("ul", {}, ...steps.map((text) => el("li", { textContent: text }))));
  }
  if (!sections.length && !steps.length && !problem) body.append(el("p", { textContent: "Nothing is left to do. You can use it now." }));
  showView("setup-view", name ? `Set up ${name}` : "Updated");
}

// --- Sharing ---

const sharing = () => ({ agents: ticked("share-agents"), skills: ticked("share-skills") });
const bullets = (texts) => el("ul", {}, ...texts.map((text) => el("li", { textContent: text })));
let checksOfShare = 0;

async function openShare() {
  const found = await ask("share", { action: "list" });
  for (const [kind, label] of [["agents", "Agents"], ["skills", "Skills"]]) {
    $(`share-${kind}`).replaceChildren(el("legend", { textContent: label }),
      found[kind].length ? el("div", { className: "list" }, ...found[kind].map((x) => toolBox(x.name, x.about, false))) : helpText("None yet."));
  }
  await checkShare();
  showView("share-view", "Share agents and skills");
}

async function checkShare() {
  const chosen = sharing(), mine = ++checksOfShare;
  $("share-save").disabled = true;
  $("share-notes").replaceChildren();
  if (!chosen.agents.length && !chosen.skills.length) return;
  const { private: found, needs } = await ask("share", { action: "check", ...chosen });
  if (mine !== checksOfShare) return; // another box was ticked meanwhile
  if (found.length) $("share-notes").append(helpText("Look at these before you share them. This check cannot find everything:", "warning"), bullets(found));
  if (needs.length) $("share-notes").append(helpText("Good to know:"), bullets(needs));
  $("share-save").disabled = false;
}

async function saveShare() {
  const made = await ask("share", { action: "pack", ...sharing() });
  if (made.private.length && !confirm(`This may hold something private:\n\n${made.private.slice(0, 10).join("\n")}${made.private.length > 10 ? "\nand more" : ""}\n\nSave the file anyway?`)) return;
  download(made.data, "application/zip", made.name);
}

let shared = ""; // the file that is being looked at

function importCard(item) {
  const states = { same: " · you have it already", different: " · you have another version", managed: " · comes from IT here" };
  const box = el("input", { type: "checkbox", value: `${item.kind}/${item.name}`, disabled: ["same", "managed"].includes(item.state) });
  box.dataset.token = item.token;
  const node = el("div", { className: "plan" },
    el("h3", {}, el("label", {}, box, " ", `${item.name} `, el("small", { textContent: `${item.kind}${states[item.state] || ""}` }))),
    el("p", { className: "task", textContent: item.about }));
  if (item.state === "different") node.append(helpText("If you tick it, it replaces yours. Your old files are kept as .old files."));
  if (item.kind === "agent") {
    const asks = { yes: " (asks first)", "every time": " (asks every time)", no: " (does not ask)", "": " (not available here now)" };
    node.append(helpText(item.tools.length ? `It may use: ${item.tools.map((t) => t.name + asks[t.asks]).join(", ")}` : "It uses no tools."));
  }
  for (const text of item.notes) node.append(helpText(text, "warning"));
  for (const file of item.files) {
    node.append(el("details", {}, el("summary", { textContent: file.name }),
      file.text === null ? helpText(`Not a text file, ${file.size.toLocaleString()} bytes`) : codeBlock(file.text + (file.cut ? "\n… (cut)" : ""))));
  }
  return node;
}

async function showImport() {
  const { items } = await ask("share", { action: "read", data: shared });
  $("imports").replaceChildren(...items.map(importCard));
  $("import-save").disabled = !$("imports").querySelector("input:not(:disabled)");
  showView("import-view", "Look at what you were sent");
}

async function openImport() {
  const [file] = $("import-file").files;
  $("import-file").value = "";
  if (!file) return;
  if (file.size > 20_000_000) throw new Error(`${file.name} is larger than 20 MB.`);
  shared = await readData(file);
  await showImport();
}

async function saveImport() {
  const chosen = Object.fromEntries([...$("imports").querySelectorAll("input:checked")].map((box) => [box.value, box.dataset.token]));
  if (!Object.keys(chosen).length) throw new Error("Tick what you want to install");
  const { files } = await ask("share", { action: "install", data: shared, chosen });
  crewChanged = true;
  shared = "";
  setupBack = toCrew;
  $("setup").replaceChildren(el("p", { textContent: "Installed:" }), bullets(files.map((f) => f.path + (f.backup ? ` (the old one is ${f.backup})` : ""))));
  showView("setup-view", "Installed");
}

// --- Skills ---

let crafts = { skills: [], limit: 0 };
let craft = null; // the skill in the form, or the one it is a copy of
let craftCopy = false;
let craftChanged = false;
const crafted = reporting("craft-error");
const craftButton = (label, action) => el("button", { type: "button", textContent: label, onclick: crafted(action) });

function craftCard(s) {
  const node = el("div", { className: "plan" }, el("h3", { textContent: s.name }));
  if (s.about) node.append(el("p", { className: "task", textContent: s.about }));
  if (s.replaced_by) {
    node.append(helpText(`Not used, because the ${{ user: "one in your own folder", managed: "one from IT" }[s.replaced_by] || s.replaced_by} has the same name. Remove one of them.`, "state"));
  } else if (s.problem) node.append(helpText(`Does not work: ${s.problem}. Correct the file by hand.`, "warning"));
  if (s.agents.length) node.append(helpText(`Named in the instructions of the agent${s.agents.length > 1 ? "s" : ""} ${s.agents.join(", ")}`));
  if (s.used && s.size > crafts.limit) node.append(helpText("Too long: the model gets only the first part. Shorten it, or move details to other files in its folder.", "warning"));
  const others = s.files.filter((f) => !f.startsWith("evals/")); // those have their own line
  if (others.length) node.append(helpText(`Other files: ${others.slice(0, 5).join(", ")}${others.length > 5 ? " and more" : ""}`));
  if (s.ready_made) node.append(helpText(`Comes with the ready-made agent ${s.ready_made}. An update keeps your changes.`));
  if (s.evals) node.append(helpText(`Evaluation: ${s.evals}`));
  const origin = { project: " (in the project folder)", managed: " (from IT, cannot be changed)" }[s.source] || "";
  node.append(el("p", { className: "path", textContent: s.path + origin }));
  const buttons = [];
  if (s.used) {
    buttons.push(craftButton("Use", async () => {
      await closeCraft();
      choose(s.name);
      $("text").focus();
    }));
  }
  if (s.used) buttons.push(craftButton("Evaluate", () => openEvals(s.name)));
  if (s.editable) buttons.push(craftButton("Edit", () => openCraft(s)));
  if (s.body) buttons.push(craftButton("Copy", () => openCraft(s, true)));
  if (s.editable) {
    buttons.push(craftButton("Remove", async () => {
      const needed = s.agents.length ? ` These agents need it: ${s.agents.join(", ")}.` : "";
      if (!confirm(`Remove the skill "${s.name}"?${needed} Its file is kept as SKILL.md.old, which llmc does not read.`)) return;
      await api("skill", { action: "remove", path: s.path, stamp: s.stamp });
      craftChanged = true;
      await loadCrafts();
    }));
  }
  if (buttons.length) node.append(el("div", { className: "choices" }, ...buttons));
  return node;
}

async function loadCrafts() {
  crafts = await ask("skill", { action: "show" });
  craftChanged ||= crafts.changed;
  $("craft-about").textContent = `Instructions for a kind of task, which the model loads when it needs them. Your own are in ${crafts.place}.`;
  $("crafts").replaceChildren(...crafts.skills.map(craftCard));
  if (!crafts.skills.length) $("crafts").append(el("p", { className: "plan", textContent: "You have no skills yet. Choose New skill to write one." }));
}

function showCraft(on) {
  $("craft-form").hidden = !on;
  $("craft-list").hidden = on;
  $("evals-view").hidden = $("eval-form").hidden = true;
  $("craft").scrollTop = 0;
  $("craft-title").textContent = !on ? "Skills" : craft && !craftCopy ? `Edit ${craft.name}` : "New skill";
}

const craftValues = () => ({ name: $("craft-name").value, description: $("craft-for").value, body: $("craft-body").value });

function craftSize() {
  const size = $("craft-body").value.length;
  const long = size > crafts.limit - 500; // llmc adds a few words
  $("craft-size").textContent = `${size.toLocaleString()} of about ${(crafts.limit - 500).toLocaleString()} characters.${long ? " Too long: the model would get only the first part." : ""}`;
  $("craft-size").classList.toggle("warning", long);
}

function openCraft(s, copy = false) {
  craft = s;
  craftCopy = copy;
  $("craft-name").value = !s ? "" : copy ? `${s.name}-copy` : s.name;
  $("craft-name").readOnly = Boolean(s) && !copy;
  $("craft-for").value = s?.about || "";
  $("craft-body").value = s?.body || "";
  $("craft-files").textContent = s?.files.length ? `${copy ? "These files are copied too" : "Other files in its folder"}: ${s.files.join(", ")}` : "";
  $("craft-path").textContent = s && !copy ? s.path : "";
  craftSize();
  untouched = JSON.stringify(craftValues());
  showCraft(true);
  $(s && !copy ? "craft-body" : "craft-name").focus();
}

const saveCraft = crafted(async () => {
  $("craft-save").disabled = true;
  try {
    await api("skill", { action: "save", path: craft?.path, stamp: craft?.stamp, copy: craftCopy, ...craftValues() });
    craftChanged = true;
    showCraft(false);
    await loadCrafts();
  } finally {
    $("craft-save").disabled = false;
  }
});

function leaveCraft() {
  if (JSON.stringify(craftValues()) !== untouched && !confirm("Close without saving your changes?")) return;
  $("craft-error").textContent = "";
  showCraft(false);
}

async function closeCraft() {
  $("craft").close();
  if (craftChanged && !busy) await start();
  craftChanged = false;
}

const openCrafts = attempt(async () => {
  $("craft-error").textContent = "";
  showCraft(false);
  await loadCrafts();
  $("craft").showModal();
});

// --- What a skill adds ---

const SIDES = { with_skill: "With the skill", without_skill: "Without it", old_skill: "As it was before" };
let judged = { evals: [], agents: [] }; // the evals of one skill
let judgements = {}; // of this session, by eval: a list of runs
let evalOld = null; // the one in the form, if it is not new
let uploads = [];
let judgedWith = "without_skill"; // the other side of these runs
let judging = false;
let judgingStopped = false;

function showEvals(form, title) {
  for (const id of ["craft-list", "craft-form", "evals-view", "eval-form"]) $(id).hidden = id !== (form ? "eval-form" : "evals-view");
  $("craft-title").textContent = title;
  $("craft").scrollTop = 0;
}

// With an earlier version on the other side, "with the skill" would not tell them apart
const sideName = (side, other) => (side === "with_skill" && other === "old_skill" ? "As it is now" : SIDES[side]);

function runNode(run, several, other) {
  const side = sideName(run.side, other) + (several ? `, ${run.number}` : "");
  if (!run.grades) return helpText(`${side}: working…`, "state");
  const passed = run.grades.filter((g) => g.passed).length;
  const good = passed === run.grades.length;
  const facts = [`${Math.round(run.seconds)} s`, run.tokens && `${run.tokens.toLocaleString()} tokens`,
    $("evals-find").checked && run.side !== "without_skill" && (run.loaded ? "loaded the skill" : "did not load the skill"), run.note].filter(Boolean);
  const summary = el("summary", {}, `${side}: `, el("span", { className: good ? "good" : "warning", textContent: `${passed} of ${run.grades.length} passed` }), `, ${facts.join(", ")}`);
  const list = el("ul", {}, ...run.grades.map((g) => el("li", { className: "help" },
    el("span", { className: g.passed ? "good" : "warning", textContent: g.passed ? "Passed: " : "Failed: " }), g.text,
    el("br"), g.evidence, g.doubtful ? el("span", { className: "warning", textContent: " Check this yourself: the quote is not in the result." }) : "")));
  return el("details", {}, summary, list, el("pre", { textContent: run.answer || "(no answer)" }),
    run.made.length ? helpText(`New or changed files: ${run.made.join(", ")}`) : "");
}

function evalCard(item) {
  const node = el("div", { className: "plan" }, el("h3", { textContent: item.id }), el("p", { className: "task", textContent: item.prompt }));
  const number = item.assertions.length;
  node.append(helpText([number ? `${number} statement${number > 1 ? "s" : ""} to check` : "Checked against the description of a good result", item.files.length && `files: ${item.files.map((f) => f.split("/").pop()).join(", ")}`].filter(Boolean).join(", ")));
  const runs = judgements[item.id] || [];
  node.append(...runs.map((run) => runNode(run, runs.some((r) => r.number > 1), judgedWith)));
  const buttons = [craftButton("Run", () => runEvals(item.id))];
  if (judged.editable) {
    buttons.push(craftButton("Edit", () => openEval(item)));
    buttons.push(craftButton("Remove", async () => {
      if (!confirm(`Remove the task "${item.id}"? Its files stay in the folder of the skill.`)) return;
      await api("evals", { action: "remove", skill: judged.skill, stamp: judged.stamp, old: item.id });
      delete judgements[item.id];
      await loadEvals(judged.skill);
    }));
  }
  node.append(el("div", { className: "choices" }, ...buttons));
  return node;
}

function drawEvals() {
  const open = [...$("evals").querySelectorAll("details")].map((d) => d.open);
  $("evals").replaceChildren(...judged.evals.map(evalCard));
  [...$("evals").querySelectorAll("details")].forEach((d, i) => { d.open = Boolean(open[i]); });
  if (!judged.evals.length) $("evals").append(el("p", { className: "plan", textContent: "No tasks yet. Choose New task, and start with two or three that you really have." }));
  for (const b of $("evals-view").querySelectorAll("button, select, input")) b.disabled = judging;
  $("eval-new").disabled ||= !judged.editable;
  $("evals-run").disabled ||= !judged.evals.length;
  $("evals-run").hidden = judging;
  $("evals-stop").hidden = !judging;
  $("evals-stop").disabled = judgingStopped;
}

async function loadEvals(name, agent = $("evals-agent").value) {
  if (name !== judged.skill) {
    judgements = {};
    agent = "";
    $("evals-result").replaceChildren();
    $("evals-find").checked = false;
    $("evals-allow").replaceChildren();
  }
  const same = name === judged.skill;
  const against = same ? $("evals-against").value : "", grader = same ? $("evals-grader").value : "";
  judged = await ask("evals", { action: "show", skill: name, agent });
  $("evals-about").textContent = `Each task is done with the skill and without it, by ${judged.model || "the model you choose"}. Then a model checks both results. The tools really run. Files can be written without asking, but only in a temporary folder.`;
  $("evals-against").replaceChildren(new Option("No skill", ""), ...(judged.previous ? [new Option(`The skill before your changes (from evaluation ${judged.previous})`, "previous")] : []));
  $("evals-against").value = judged.previous ? against : "";
  $("evals-agent").replaceChildren(new Option("The model, with the built-in tools", ""), ...judged.agents.map((a) => new Option(`Agent ${a}`, a)));
  $("evals-agent").value = agent || "";
  const models = [...$("model").options].map((o) => o.value).filter(Boolean);
  $("evals-grader").replaceChildren(new Option("The same model", ""), ...models.map((m) => new Option(m, m)));
  $("evals-grader").value = models.includes(grader) ? grader : "";
  const allowed = ticked("evals-allow");
  $("evals-allow").hidden = !judged.ask.length;
  $("evals-allow").replaceChildren(el("summary", { textContent: "Tools that need approval" }),
    helpText("Nobody is asked during an evaluation, so these are refused. Tick those that may be used without asking until you leave this page."),
    el("div", { className: "list" }, ...judged.ask.map((t) => toolBox(t.name, t.about, allowed.includes(t.name)))));
  if (judged.never.length) $("evals-allow").append(helpText(`Always refused here: ${judged.never.join(", ")}.`));
  $("evals-status").textContent = judged.path;
  drawEvals();
}

async function openEvals(name) {
  judged = { evals: [], agents: [] };
  await loadEvals(name);
  showEvals(false, `Evaluate ${name}`);
  if (judged.problem) throw new Error(judged.problem);
}

function showBenchmark(b) {
  if (!b.summary.delta) return;
  const now = b.summary.with_skill, old = b.summary[b.other], delta = b.summary.delta;
  const plus = (n, digits) => `${n > 0 ? "+" : ""}${n.toLocaleString([], { maximumFractionDigits: digits })}`;
  const percent = (n) => `${Math.round(n * 100)}%`;
  const row = (kind, ...cells) => el("tr", {}, ...cells.map((c) => el(kind, { textContent: c })));
  const rows = [row("td", "Passed", percent(now.pass_rate.mean), percent(old.pass_rate.mean), `${plus(delta.pass_rate * 100, 0)} points`),
    row("td", "Seconds", now.time_seconds.mean.toLocaleString(), old.time_seconds.mean.toLocaleString(), plus(delta.time_seconds, 1))];
  if (now.tokens.mean || old.tokens.mean) rows.push(row("td", "Tokens", now.tokens.mean.toLocaleString(), old.tokens.mean.toLocaleString(), plus(delta.tokens, 0)));
  const items = (title, list) => (list.length ? [helpText(title), el("ul", {}, ...list.map(([name, text]) => el("li", { className: "help", textContent: `${name}: ${text}` })))] : []);
  $("evals-result").replaceChildren(
    el("div", { className: "table" }, el("table", {}, el("thead", {}, row("th", "", sideName("with_skill", b.other), SIDES[b.other], "Difference")), el("tbody", {}, ...rows))),
    ...items("Always passed on both sides, so these do not show what the skill adds:", b.always),
    ...items("Never passed on either side. Are they clear, and possible?", b.never),
    helpText(`Checked by ${b.grader}. Small differences can be chance; do each task 3 times to be more certain.`),
    el("p", { className: "path", textContent: b.folder }));
}

async function runEvals(only) {
  judging = true;
  judgingStopped = false;
  judgements = {};
  judgedWith = $("evals-against").value === "previous" ? "old_skill" : "without_skill";
  $("evals-result").replaceChildren();
  const before = document.activeElement;
  drawEvals();
  $("evals-stop").focus();
  const times = Number($("evals-times").value);
  const total = (only ? 1 : judged.evals.length) * times * 2;
  let done = 0, problem = null;
  const progress = () => { if (!judgingStopped) $("evals-status").textContent = `${done} of ${total} done…`; };
  try {
    progress();
    await stream("run-evals", {
      skill: judged.skill, only, times, agent: judged.agent, previous: $("evals-against").value === "previous",
      grader: $("evals-grader").value, find: $("evals-find").checked, allow: ticked("evals-allow"),
    }, (item) => {
      if (item.type === "evaluating") (judgements[item.case] ||= []).push(item);
      else if (item.type === "evaluated") {
        judgements[item.case].splice(-1, 1, item);
        done++;
        progress();
      } else if (item.type === "benchmark") showBenchmark(item);
      else if (item.type === "error") problem = Object.assign(new Error(item.text), { hint: item.hint });
      if (item.type !== "ping") drawEvals();
    });
  } finally {
    judging = false;
    for (const id of Object.keys(judgements)) judgements[id] = judgements[id].filter((run) => run.grades);
    drawEvals();
    await loadEvals(judged.skill).catch(() => {}); // now there may be an earlier version to compare with
    $("evals-status").textContent = judgingStopped ? `Stopped after ${done} of ${total}.` : problem ? "" : "Done.";
    if (before?.isConnected) before.focus();
  }
  if (problem) throw problem;
}

const stopEvals = crafted(async () => {
  $("evals-stop").disabled = judgingStopped = true;
  $("evals-status").textContent = "Stopping…";
  await api("stop", {});
});

const evalValues = () => ({
  id: $("eval-id").value, prompt: $("eval-prompt").value, assertions: $("eval-assertions").value, expected: $("eval-expected").value,
  files: ticked("eval-files"), uploads: uploads.map((u) => u.name),
});

function drawFiles(chosen) {
  const names = [...new Set([...judged.files, ...chosen])];
  $("eval-files").replaceChildren(...names.map((name) => toolBox(name, "", chosen.includes(name))),
    ...uploads.map((u) => el("div", { className: "choices" }, `${u.name} (new)`, craftButton("Leave out", () => {
      uploads = uploads.filter((other) => other !== u);
      drawFiles(ticked("eval-files"));
    }))));
  if (!names.length && !uploads.length) $("eval-files").append(helpText("None"));
}

function openEval(item) {
  evalOld = item;
  uploads = [];
  $("eval-id").value = item?.id || "";
  $("eval-prompt").value = item?.prompt || "";
  $("eval-assertions").value = (item?.assertions || []).join("\n");
  $("eval-expected").value = item?.expected || "";
  drawFiles(item?.files || []);
  untouched = JSON.stringify(evalValues());
  showEvals(true, item ? `Edit task of ${judged.skill}` : `New task of ${judged.skill}`);
  $(item ? "eval-prompt" : "eval-id").focus();
}

const saveEval = crafted(async () => {
  $("eval-save").disabled = true;
  try {
    await api("evals", { action: "save", skill: judged.skill, stamp: judged.stamp, old: evalOld?.id, ...evalValues(), uploads });
    if (evalOld) delete judgements[evalOld.id];
    await loadEvals(judged.skill);
    showEvals(false, `Evaluate ${judged.skill}`);
    $("evals-status").textContent = "Saved.";
  } finally {
    $("eval-save").disabled = false;
  }
});

function leaveEval() {
  if (JSON.stringify(evalValues()) !== untouched && !confirm("Close without saving your changes?")) return;
  $("craft-error").textContent = "";
  showEvals(false, `Evaluate ${judged.skill}`);
}

const leaveEvals = crafted(async () => {
  await loadCrafts();
  showCraft(false);
});

// --- The working folder ---

const placed = reporting("place-error");
let place = null;

async function moveTo(path) {
  const { note } = await (await api("folder", { action: "use", path })).json();
  await start();
  if (note) show({ type: "error", text: note });
}

function folderRow(label, path) {
  return el("button", { type: "button", className: "folder", textContent: label, title: path, onclick: placed(() => lookIn(path)) });
}

async function lookIn(path) {
  place = await (await api("folder", { action: "show", path })).json();
  $("place-path").value = place.path;
  $("place-broad").hidden = !place.broad;
  $("place-jump").replaceChildren(...(place.parent ? [folderRow("↑ One up", place.parent)] : []), ...place.places.filter((p) => p !== place.path).map((p) => folderRow(p, p)));
  $("place-list").replaceChildren(...place.folders.map((f) => folderRow(f.name, f.path)));
  if (place.more) $("place-list").append(helpText(`And ${place.more} more. Type the path of the one you want.`));
  if (!place.folders.length) $("place-list").append(helpText("None"));
  $("place-list").scrollTop = 0;
  $("place-recent").replaceChildren(...(place.recent.length ? [el("h3", { textContent: "Used lately" }), ...place.recent.map((p) => folderRow(p, p))] : []));
}

const openPlace = attempt(async () => {
  $("place-error").textContent = "";
  await lookIn("");
  $("place").showModal();
  $("place-path").focus();
});

const usePlace = placed(async () => {
  await moveTo($("place-path").value);
  $("place").close();
  $("text").focus();
});

// --- Settings ---

let links = { servers: [], kinds: [] };
let link = null; // in the form: { kind, name, values }; without a name it is a new one
let reviewed = null;
let linking = false; // a connection is being started
const setting = reporting("setting-error");
const linkButton = (label, action) => el("button", { type: "button", textContent: label, onclick: setting(action) });

function showSetting(id, title) {
  for (const view of ["setting-list", "link-form", "link-review"]) $(view).hidden = view !== id;
  $("setting").scrollTop = 0;
  $("setting-title").textContent = title;
}

/** Starting a program can take a minute, so say so and lock the buttons. */
async function waiting(button, text, action) {
  const before = button.textContent;
  const locked = [...$("setting").querySelectorAll("button")].filter((b) => !b.disabled);
  linking = true;
  button.textContent = text;
  for (const b of locked) b.disabled = true;
  try {
    return await action();
  } finally {
    linking = false;
    button.textContent = before;
    for (const b of locked) b.disabled = false;
  }
}

function linkCard(server) {
  const kind = links.kinds.find((k) => k.kind === server.kind);
  const node = el("div", { className: "plan" }, el("h3", {}, kind?.title || server.name, el("small", { textContent: ` · ${server.name}${server.read_only ? " · read-only" : ""}` })));
  for (const f of kind && server.values ? kind.fields : []) {
    const value = server.values[f.key];
    if (f.form === "tick" ? value : value.length) node.append(el("p", { className: "help", textContent: f.form === "tick" ? f.label : `${f.label}: ${[value].flat().join(", ")}` }));
  }
  if (server.kind === "oracle" && !server.read_only) node.append(helpText("Not read-only: agents can ask to change data. To limit it, add read_only = true by hand.", "warning"));
  if (server.all_connections) node.append(helpText("Agents can use every connection saved in SQLcl.", "warning"));
  if (links.locked && !server.from_it) node.append(helpText("Not used.", "state"));
  else if (server.stale) node.append(helpText("Changed in the file, but not used yet. Choose Restart connections.", "state"));
  else if (server.failed) node.append(helpText(`Does not work: ${server.failed}`, "warning"));
  else if (server.running) {
    node.append(el("p", { className: "help" }, el("span", { className: "good", textContent: "Works" }), `, with ${server.tools.length} tools.${server.trust.length ? ` These run without asking: ${server.trust.join(", ")}` : ""}`));
  }
  if (server.from_it) node.append(helpText("From IT, cannot be changed."));
  const buttons = [];
  if (server.editable) {
    if (server.values) buttons.push(linkButton("Edit", () => openLink(kind, server)));
    else node.append(helpText("It has settings that this page does not know. Change it in the file."));
    const remove = linkButton("Remove", async () => {
      if (!confirm(`Remove the connection "${server.name}"? Agents that need it stop working. A copy of config.toml is kept.`)) return;
      await waiting(remove, "Removing…", () => api("connections", { action: "remove", name: server.name, stamp: links.stamp }));
      await loadLinks("Removed.");
    });
    buttons.push(remove);
  }
  if (buttons.length) node.append(el("div", { className: "choices" }, ...buttons));
  return node;
}

function groupCard(group) {
  const node = el("div", { className: "plan" }, el("h3", { textContent: group.title }));
  for (const f of group.fields) {
    const value = group.values[f.key];
    if (f.form === "tick" ? value : value.length) node.append(helpText(f.form === "tick" ? f.label : `${f.label}: ${[value].flat().join(", ")}`));
    if (group.over[f.key]) node.append(helpText(`${f.label}: ${group.over[f.key]}`, "warning"));
  }
  if (node.childElementCount === 1) node.append(helpText(group.about));
  for (const text of group.notes) node.append(helpText(text));
  if (group.stale) node.append(helpText("Changed in the file, but not used yet. Choose Restart connections.", "state"));
  if (group.editable) node.append(el("div", { className: "choices" }, linkButton("Edit", () => openLink({ ...group, start: group.values }))));
  return node;
}

async function loadLinks(said = "") {
  links = await ask("connections", { action: "show" });
  $("setting-about").textContent = `The model server, and what agents may reach outside their folder. It is stored in ${links.path}.`;
  $("setting-locked").textContent = links.locked;
  const missing = links.kinds.filter((k) => k.usable && !links.servers.some((s) => s.kind === k.kind || s.name === k.kind));
  $("links").replaceChildren(...links.groups.map(groupCard), ...links.servers.map(linkCard), ...(links.locked || links.problem ? [] : missing.map((k) =>
    el("div", { className: "plan" }, el("h3", {}, k.title, el("small", { textContent: " · not set up" })), helpText(k.about),
      el("div", { className: "choices" }, linkButton("Set up", () => openLink(k)))))));
  $("setting-status").textContent = said;
  $("setting-error").textContent = links.problem;
}

function openLink(kind, server = null) {
  link = { kind, name: server?.name };
  const shown = server ? server.values : kind.start;
  $("link-about").textContent = kind.about;
  $("link-fields").replaceChildren(...kind.fields.flatMap((f) => {
    const value = shown[f.key];
    const id = `link-${f.key}`;
    if (f.form === "tick") {
      if (!f.add && !value) return [];
      return [el("label", { className: "switch" }, el("input", { type: "checkbox", id, checked: Boolean(value) }), el("span", { textContent: f.label }))];
    }
    const box = f.form === "text" ? el("input", { type: "text", id, autocomplete: "off" }) : el("textarea", { id, rows: Math.max(3, (value?.length || 0) + 1) });
    box.value = [value || []].flat().join("\n");
    box.placeholder = f.example;
    return [el("label", { htmlFor: id, textContent: f.label }), box, ...(f.about ? [helpText(f.about)] : []), ...(kind.over?.[f.key] ? [helpText(kind.over[f.key], "warning")] : [])];
  }));
  $("link-more").replaceChildren();
  if (kind.kind === "outlook") {
    const list = linkButton("Show the names in my Outlook", async () => {
      const { text } = await waiting(list, "Asking Outlook…", () => ask("connections", { action: "outlook-folders", name: link.name }));
      $("link-more").replaceChildren(el("pre", { tabIndex: 0, textContent: text }));
    });
    $("link-more").append(list);
  }
  if (kind.kind === "models") {
    const list = linkButton("Show the models on the server", async () => {
      const { text } = await waiting(list, "Asking the server…", () => ask("connections", { action: "models" }));
      $("link-more").replaceChildren(el("pre", { tabIndex: 0, textContent: text }));
    });
    $("link-more").append(list);
  }
  untouched = JSON.stringify(linkValues());
  showSetting("link-form", server || kind.values ? `Edit ${server?.name || kind.title}` : `Set up ${kind.title}`);
  $("link-fields").querySelector("input, textarea").focus();
}

const linkValues = () => Object.fromEntries(link.kind.fields.map((f) => {
  const box = $(`link-${f.key}`);
  return [f.key, !box ? false : f.form === "tick" ? box.checked : box.value];
}));

const checkLink = setting(async () => {
  reviewed = await waiting($("link-check"), "Trying it… this can take a minute", () =>
    ask("connections", { action: "check", kind: link.kind.kind, name: link.name, stamp: links.stamp, values: linkValues() }));
  const { problem, works, notes, lines, diff, path } = reviewed;
  const code = el("pre", { tabIndex: 0 });
  for (const line of diff) code.append(el("span", { className: line[0] === "+" ? "add" : "del", textContent: `${line}\n` }));
  $("link-result").replaceChildren(
    ...(problem ? [helpText(`It does not work: ${problem}`, "warning")] : works.map((text) => helpText(text, "good"))),
    ...notes.map((text) => helpText(text, "warning")), ...lines.map(([name, text]) => helpText(`${name}: ${text}`)),
    el("p", { textContent: diff.length ? `This changes in ${path}:` : "Nothing changes in the file." }), ...(diff.length ? [code] : []));
  $("link-save").textContent = problem ? "Save anyway" : "Save";
  showSetting("link-review", "Check the change");
  $("link-save").focus();
});

const saveLink = setting(async () => {
  try {
    await waiting($("link-save"), "Saving…", () => api("connections", { action: "save", id: reviewed.id }));
  } catch (error) {
    showSetting("link-form", $("setting-title").textContent); // it must be checked again
    throw error;
  }
  showSetting("setting-list", "Settings");
  await loadLinks("Saved. A copy of the earlier file is in the folder config-backups next to it.");
});

function leaveLink() {
  if (JSON.stringify(linkValues()) !== untouched && !confirm("Close without saving your changes?")) return;
  $("setting-error").textContent = "";
  showSetting("setting-list", "Settings");
}

function closeSettings() {
  $("setting").close();
  if (!busy) start(); // agents and tools may have changed
}

const openSettings = attempt(async (kind) => {
  $("setting-error").textContent = "";
  showSetting("setting-list", "Settings");
  await loadLinks();
  $("setting").showModal();
  const found = links.kinds.find((k) => k.kind === kind);
  if (found?.usable && !links.locked && !links.problem && !links.servers.some((s) => s.kind === kind || s.name === kind)) openLink(found);
});

// --- Tests ---

let testing = { tests: [] };
let results = {}; // of this session, with the answers, by name
let testOld = null; // the test in the form, if it is not a new one
let testChat = null; // where a new test comes from
let running = false;
let stopped = false;

function testState(test) {
  const result = results[test.name];
  const last = result || test.last;
  if (result?.running) return helpText("Asking…", "state");
  if (!last) return helpText("Not run yet.");
  const ok = last.passed === last.tries;
  const text = ok ? "Passed" : last.tries > 1 ? `Failed ${last.tries - last.passed} of ${last.tries} times` : "Failed";
  const node = el("p", { className: "help" }, el("span", { className: ok ? "good" : "warning", textContent: text }));
  if (result) node.append(result.was === null || result.was === ok ? "" : ok ? ", failed last time" : ", passed last time");
  else node.append(`, ${runTime(last)} with ${last.model}${last.changed ? ". The agent was changed since then" : ""}`);
  return node;
}

function testCard(test) {
  const node = el("div", { className: "plan" }, el("h3", { textContent: test.name }));
  if (test.ask !== test.name) node.append(el("p", { className: "task", textContent: test.ask }));
  node.append(testState(test));
  const answers = results[test.name]?.answers || [];
  answers.forEach((one, i) => {
    const title = answers.length > 1 ? `Answer ${i + 1}` : "Answer";
    if (one.problems.length) node.append(el("ul", {}, ...one.problems.map((text) => el("li", { className: "help warning", textContent: answers.length > 1 ? `${title}: ${text}` : text }))));
    const tools = one.tools.map(([name, status]) => (status === "ok" ? name : `${name} (${status})`)).join(", ");
    node.append(el("details", {}, el("summary", { textContent: title }), helpText(`Tools: ${tools || "none"}`), el("pre", { textContent: one.answer || "(none)" })));
  });
  const buttons = [press("Run", () => runTests(test.name))];
  if (testing.editable) {
    if (test.simple) buttons.push(press("Edit", () => openTest(test)));
    buttons.push(press("Remove", async () => {
      if (!confirm(`Remove the test "${test.name}"?`)) return;
      await api("tests", { action: "remove", agent: testing.agent, stamp: testing.stamp, old: test.name });
      await loadTests(testing.agent);
    }));
  }
  node.append(el("div", { className: "choices" }, ...buttons));
  return node;
}

function drawTests() {
  $("tests").replaceChildren(...testing.tests.map(testCard));
  if (!testing.tests.length) {
    $("tests").append(el("p", { className: "plan", textContent: "No tests yet. Choose New test, or choose Save as test under a question in a chat with this agent." }));
  }
  for (const b of $("tests-view").querySelectorAll("button, select, input")) b.disabled = running;
  $("test-new").disabled ||= !testing.editable;
  $("tests-run").disabled ||= !testing.tests.length;
  $("tests-run").hidden = running;
  $("tests-stop").hidden = !running;
  $("tests-stop").disabled = stopped;
}

async function loadTests(name) {
  if (name !== testing.agent) {
    results = {};
    $("tests-allow").replaceChildren();
  }
  testing = await ask("tests", { action: "show", agent: name });
  $("tests-about").textContent = `Questions whose answers you know. They go to ${testing.model || "the model you choose"}, and the tools really run in ${testing.works_in}, so ask only what looks something up.`;
  const allowed = ticked("tests-allow");
  $("tests-allow").hidden = !testing.ask.length;
  $("tests-allow").replaceChildren(el("summary", { textContent: "Tools that need approval" }),
    helpText("In a test, nobody is asked, so these are refused. Tick those it may use without asking until you leave this page."),
    el("div", { className: "list" }, ...testing.ask.map((t) => toolBox(t.name, t.about, allowed.includes(t.name)))));
  if (testing.never.length) $("tests-allow").append(helpText(`Always refused in a test: ${testing.never.join(", ")}.`));
  $("tests-status").textContent = testing.path;
  drawTests();
}

async function openTests(name) {
  testing = { tests: [] };
  await loadTests(name);
  showView("tests-view", `Tests of ${name}`);
  if (testing.problem) throw new Error(testing.problem);
}

async function runTests(only) {
  running = true;
  stopped = false;
  if (only) delete results[only];
  else results = {};
  const before = document.activeElement;
  drawTests();
  $("tests-stop").focus();
  let passed = 0, total = 0, problem = null;
  try {
    $("tests-status").textContent = "Asking…";
    await stream("run-tests", { agent: testing.agent, only, times: Number($("tests-times").value), allow: ticked("tests-allow") }, (item) => {
      if (item.type === "testing") results[item.name] = { running: true };
      else if (item.type === "tested") {
        results[item.name] = item;
        total++;
        passed += item.passed === item.tries;
      } else if (item.type === "error") problem = Object.assign(new Error(item.text), { hint: item.hint });
      if (item.type !== "ping") drawTests();
    });
  } finally {
    running = false;
    for (const [name, result] of Object.entries(results)) if (result.running) delete results[name];
    drawTests();
    await loadTests(testing.agent).catch(() => {}); // the saved results
    $("tests-status").textContent = [stopped && "Stopped.", total && `${passed} of ${total} passed`].filter(Boolean).join(" ");
    if (before?.isConnected) before.focus();
  }
  if (problem) throw problem;
}

const stopTests = guarded(async () => {
  $("tests-stop").disabled = stopped = true;
  $("tests-status").textContent = "Stopping…";
  await api("stop", {});
});

const testValues = () => ({
  name: $("test-name").value, ask: $("test-ask").value, contains: $("test-contains").value, uses: $("test-uses").value,
  lacks: $("test-lacks").value, never_uses: $("test-never").value,
});

function openTest(test, chat = null) {
  testOld = test;
  testChat = chat;
  const used = chat ? [...new Set(chat.calls.filter((c) => c[2] === "ok").map((c) => c[0]))] : [];
  $("test-ask").value = test?.ask || chat?.ask || "";
  $("test-answer").textContent = chat?.answer.trim() || "";
  $("test-answer-box").hidden = !chat?.answer.trim();
  $("test-contains").value = (test?.contains || []).map((options) => options.join(" | ")).join("\n");
  $("test-uses").value = (test?.uses || used).join("\n");
  $("test-lacks").value = (test?.lacks || []).join("\n");
  $("test-never").value = (test?.never_uses || []).join("\n");
  $("test-name").value = test && test.name !== test.ask ? test.name : "";
  untouched = JSON.stringify(testValues());
  showView("test-form", test ? `Edit test of ${testing.agent}` : `New test of ${testing.agent}`);
  $(chat ? "test-contains" : "test-ask").focus();
}

async function testFromChat(asked) {
  $("crew-error").textContent = "";
  testing = { tests: [] };
  await loadTests($("agent").value);
  if (!testing.editable) throw new Error(testing.problem || "The tests of this agent come from IT and cannot be changed here.");
  openTest(null, asked);
  $("crew").showModal();
  $("test-contains").focus();
}

const saveTest = guarded(async () => {
  $("test-save").disabled = true;
  try {
    const { problems } = await ask("tests", {
      action: "save", agent: testing.agent, stamp: testing.stamp, old: testOld?.name, ...testValues(),
      answer: testChat?.answer || undefined, calls: testChat?.calls,
    });
    if (testOld) delete results[testOld.name];
    await loadTests(testing.agent);
    showView("tests-view", `Tests of ${testing.agent}`);
    $("tests-status").textContent = problems.length ? `Saved. The answer in the chat would not pass: ${problems.join("; ")}.` : "Saved.";
  } finally {
    $("test-save").disabled = false;
  }
});

function leaveTest() {
  if (JSON.stringify(testValues()) !== untouched && !confirm("Close without saving your changes?")) return;
  $("crew-error").textContent = "";
  showView("tests-view", `Tests of ${testing.agent}`);
}

// --- Documentation ---

let manual = { page: null, sections: [] };
let trail = []; // the pages to go back to, each with its place
const manually = reporting("manual-error");
const manualNode = (slug) => manual.sections.find((s) => s.slug === slug);

function manualLink(text, target) {
  // No href: in a new tab, the page would take the part after "#" for its key.
  const node = el("a", { tabIndex: 0, role: "link", className: "inside" }, ...inline(text));
  node.onclick = manually(() => (target.startsWith("#") ? goTo(target.slice(1)) : openPage(target)));
  node.onkeydown = (e) => e.key === "Enter" && node.onclick();
  return node;
}

function goTo(slug) {
  const section = manualNode(slug);
  if (!section) throw new Error("This part is not in the documentation.");
  if (section.node.hidden) {
    $("manual-search").value = "";
    seekManual();
  }
  section.node.scrollIntoView();
  section.node.querySelector("h3")?.focus({ preventScroll: true });
}

function drawManual(found) {
  const page = { page: found.page, sections: found.sections };
  localLink = manualLink;
  try {
    for (const s of page.sections) {
      s.node = el("section", {}, ...(s.title ? [el("h3", { textContent: s.title, tabIndex: -1, className: `level${s.level}` })] : []), ...markdown(s.text));
      s.link = el("button", { type: "button", textContent: s.title, className: `level${s.level}`, hidden: !s.title, onclick: manually(() => goTo(s.slug)) });
      s.words = `${s.title}\n${s.text}`.toLowerCase();
    }
  } finally {
    localLink = null;
  }
  manual = page;
  $("manual-title").textContent = page.page || "Documentation";
  $("manual-list").replaceChildren(...page.sections.map((s) => s.link));
  $("manual-text").replaceChildren(...page.sections.map((s) => s.node));
  $("manual-text").scrollTop = 0;
  $("manual-back").hidden = !trail.length;
  $("manual-search").value = "";
  seekManual();
}

function seekManual() {
  const words = $("manual-search").value.toLowerCase().split(/\s+/).filter(Boolean);
  let hits = 0;
  for (const s of manual.sections) {
    const hit = words.every((w) => s.words.includes(w));
    s.node.hidden = !hit;
    s.link.hidden = !hit || !s.title;
    hits += hit;
  }
  $("manual-found").textContent = !words.length ? "" : hits ? `${hits} ${hits === 1 ? "part contains" : "parts contain"} this.` : "Nothing found. Try fewer or other words.";
  if (words.length) $("manual-text").scrollTop = 0;
}

async function openPage(target) {
  const found = await (await api("manual", { page: target, from: manual.page })).json();
  trail.push({ ...manual, top: $("manual-text").scrollTop, search: $("manual-search").value });
  drawManual(found);
}

function backPage() {
  const { top, search, ...page } = trail.pop();
  drawManual(page);
  $("manual-search").value = search;
  seekManual();
  $("manual-text").scrollTop = top;
}

const openManual = attempt(async () => {
  // Opened again, it is where you left it.
  if (manual.page === null) drawManual(await (await api("manual", {})).json());
  const top = manual.top || 0;
  $("manual").showModal();
  $("manual-text").scrollTop = top;
  $("manual-search").focus();
});

const check = attempt(async () => {
  $("check").disabled = true;
  $("check").textContent = "Checking…";
  try {
    const { lines, error } = await get("check");
    const body = $("report-body");
    body.replaceChildren(el("dl", {}, ...lines.flatMap(([k, v]) => [el("dt", { textContent: k }), el("dd", { textContent: v })])));
    if (error) body.append(el("div", { className: "error" }, el("strong", { textContent: error.text }), el("p", { textContent: error.hint || "" })));
    $("report-title").textContent = error ? "There is a connection problem" : "Connection works";
    $("report").showModal();
    if (!error && !$("model").value) await loadModels();
  } finally {
    $("check").disabled = false;
    $("check").textContent = "Check connection";
  }
});

const start = attempt(async () => {
  const state = await get("state");
  $("folder").textContent = state.folder;
  $("move").hidden = state.own_folder;
  $("about-open").hidden = $("about-used").hidden = state.mode === "chat";
  $("about-used").textContent = state.project_notes;
  $("testing-open").hidden = state.mode !== "code" || state.tests_off;
  $("testing-command").defaultValue = state.test_command;
  $("testing-about").textContent = `After its changes in ${state.folder}, Code mode runs this command by itself. If tests fail, it tries up to 3 times to correct its work.`;
  $("server").textContent = state.server;
  const agent = state.agents.find((a) => a.name === state.agent);
  $("agent-warnings").replaceChildren(...state.warnings.map((w) => el("p", { className: "help warning", textContent: w })));
  $("agent").replaceChildren(new Option("None", ""), ...state.agents.map((a) => new Option(a.name, a.name)));
  $("agent").value = state.agent || "";
  $("agent-about").textContent = agent ? agent.about : "";
  for (const m of document.getElementsByName("mode")) m.checked = m.value === state.mode;
  $("mode-about").textContent = {
    chat: "Answers only. It cannot read files or use tools.",
    agent: `${agent ? `${agent.name} uses its own tools` : "Uses tools"}, and asks before it changes or runs anything.`,
    code: `Shows you a plan, then changes files in the working folder.${state.code_agents.length ? ` It can ask: ${state.code_agents.join(", ")}.` : ""}${state.test_command && !state.tests_off ? ` Then it runs: ${state.test_command}` : ""}`,
  }[state.mode];
  $("tool-box").hidden = state.mode === "chat";
  $("tool-list").replaceChildren(...state.tools.flatMap((t) => [el("dt", { textContent: t.name }), el("dd", { textContent: t.about })]));
  $("skills").replaceChildren(...state.skills.map((s) => {
    const b = el("button", { type: "button", ariaPressed: "false", onclick: () => { choose(skill === s.name ? null : s.name); $("text").focus(); } },
      el("strong", { textContent: s.name }), s.about);
    b.dataset.name = s.name;
    return b;
  }));
  count("skills", state.skills.length);
  if (!state.skills.length) $("skills").textContent = "None yet.";
  if (skill) choose(state.skills.some((s) => s.name === skill) ? skill : null);
  $("log").replaceChildren();
  last = null;
  state.log.forEach(show);
  if (state.busy) {
    setBusy(true);
    status("A reply is being written in another window");
  } else setBusy(false);
  await loadLibrary();
  await loadModels();
});

$("composer").onsubmit = send;
$("theme").value = document.documentElement.dataset.theme || "";
$("theme").onchange = attempt(async () => {
  const theme = $("theme").value;
  if (theme) document.documentElement.dataset.theme = theme;
  else delete document.documentElement.dataset.theme;
  await api("theme", { theme });
});
$("text").oninput = grow;
$("empty-box").onclick = emptyBox;
$("text").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) send(e);
};
$("stop").onclick = attempt(async () => {
  const other = $("status").textContent.includes("another window");
  $("stop").disabled = true;
  status("Stopping…");
  await api("stop", {});
  if (other) setTimeout(start, 1000);
});
$("clear").onclick = attempt(async () => {
  await api("clear", {});
  $("log").replaceChildren();
  last = null;
  $("text").focus();
  await loadLibrary();
});
$("naming-cancel").onclick = () => $("naming").close();
$("naming-form").onsubmit = async (e) => {
  e.preventDefault();
  try {
    await api("save-prompt", { name: $("prompt-name").value, text: $("prompt-text").textContent });
  } catch (error) {
    $("naming-error").textContent = [error.message, error.hint].filter(Boolean).join(". ");
    return;
  }
  $("naming").close();
  await loadLibrary();
};
$("model").onchange = attempt(async (e) => {
  await api("settings", { model: e.target.value });
  if (!busy) await loadLibrary(); // another model can have another limit
});
$("image-model").onchange = attempt(async (e) => {
  await api("settings", { image_model: e.target.value });
  if (!busy) status("");
});
$("audio-model").onchange = attempt(async (e) => {
  await api("settings", { audio_model: e.target.value });
  if (!busy) status("");
});
$("notes").onchange = notesHint;
$("speak").onclick = speak;
$("compact").onclick = () => busy || recorder || talk({ compact: true }, "Writing a summary…");
$("picture").onclick = () => {
  setPicture(!picture);
  $("text").focus();
};
$("modes").onchange = attempt(async (e) => {
  try {
    await api("settings", { mode: e.target.value });
  } finally {
    await start();
  }
  document.querySelector("[name=mode]:checked").focus(); // so that the arrow keys go on
});
$("changed-open").onclick = openReview;
$("review-close").onclick = () => $("review").close();
$("review-undo").onclick = () => review("undo");
$("review-keep").onclick = () => review("keep");
$("agent").onchange = attempt(async (e) => {
  try {
    await api("settings", { agent: e.target.value || null });
  } catch (error) {
    await start();
    throw error;
  }
  await start();
});
$("check").onclick = check;
$("activity").onclick = activity;
$("schedules").onclick = openPlanner;
$("agents").onclick = openCrew;
$("settings").onclick = () => openSettings();
$("move").onclick = openPlace;
$("manual-open").onclick = openManual;
$("manual-back").onclick = backPage;
$("manual-close").onclick = () => $("manual").close();
$("manual-text").onscroll = () => (manual.top = $("manual-text").scrollTop);
$("manual-search").oninput = seekManual;
let aboutFile = {};
const aboutSize = () => {
  const size = $("about-text").value.length;
  $("about-size").textContent = `${size.toLocaleString()} of ${aboutFile.limit.toLocaleString()} characters.${size > aboutFile.limit ? " Too long: the model gets only the first part." : " Short notes work best."}`;
};
$("about-text").oninput = aboutSize;
$("about-open").onclick = attempt(async () => {
  aboutFile = await (await api("project-notes", { action: "show" })).json();
  $("about-path").textContent = aboutFile.path;
  $("about-text").value = aboutFile.text;
  $("about-error").textContent = "";
  aboutSize();
  $("about").showModal();
});
const leaveAbout = () => $("about-text").value === aboutFile.text || confirm("Close without saving your changes?");
$("about-close").onclick = () => leaveAbout() && $("about").close();
$("about").oncancel = (e) => leaveAbout() || e.preventDefault();
$("about-form").onsubmit = async (e) => {
  e.preventDefault();
  try {
    await api("project-notes", { action: "save", text: $("about-text").value, stamp: aboutFile.stamp, path: aboutFile.path });
    $("about").close();
    await start();
  } catch (error) {
    $("about-error").textContent = [error.message, error.hint].filter(Boolean).join(". ");
  }
};
$("testing-open").onclick = () => {
  $("testing-form").reset();
  $("testing-error").textContent = "";
  $("testing").showModal();
};
$("testing-close").onclick = () => $("testing").close();
$("testing-form").onsubmit = async (e) => {
  e.preventDefault();
  try {
    await api("test-command", { command: $("testing-command").value });
    $("testing").close();
    await start();
  } catch (error) {
    $("testing-error").textContent = [error.message, error.hint].filter(Boolean).join(". ");
  }
};
$("skills-open").onclick = openCrafts;
$("craft-close").onclick = closeCraft;
$("craft-new").onclick = crafted(() => openCraft(null));
$("craft-cancel").onclick = leaveCraft;
$("craft-body").oninput = craftSize;
$("craft-form").onsubmit = (e) => {
  e.preventDefault();
  saveCraft();
};
$("craft").oncancel = (e) => {
  e.preventDefault();
  const back = { "craft-form": leaveCraft, "eval-form": leaveEval, "evals-view": judging ? stopEvals : leaveEvals };
  const view = Object.keys(back).find((id) => !$(id).hidden);
  (view ? back[view] : closeCraft)();
};
$("evals-back").onclick = leaveEvals;
$("evals-run").onclick = crafted(() => runEvals());
$("evals-stop").onclick = stopEvals;
$("evals-agent").onchange = crafted(() => loadEvals(judged.skill));
$("eval-new").onclick = crafted(() => openEval(null));
$("eval-cancel").onclick = leaveEval;
$("eval-add").onclick = () => $("eval-upload").click();
$("eval-upload").onchange = crafted(async () => {
  const chosen = [...$("eval-upload").files];
  $("eval-upload").value = "";
  for (const file of chosen) {
    if (file.size > 20_000_000) throw new Error(`${file.name} is larger than 20 MB.`);
    const data = await readData(file);
    uploads = [...uploads.filter((u) => u.name !== file.name), { name: file.name, data }];
  }
  drawFiles(ticked("eval-files"));
});
$("eval-form").onsubmit = (e) => {
  e.preventDefault();
  saveEval();
};
$("place-cancel").onclick = () => $("place").close();
$("place-use").onclick = usePlace;
$("place-form").onsubmit = (e) => {
  e.preventDefault();
  placed(() => lookIn($("place-path").value))();
};
$("setting-close").onclick = closeSettings;
$("setting").oncancel = (e) => {
  e.preventDefault();
  if (linking) return;
  if (!$("link-form").hidden) leaveLink();
  else if (!$("link-review").hidden) $("link-back").click();
  else closeSettings();
};
$("setting-restart").onclick = setting(async () => {
  await waiting($("setting-restart"), "Restarting…", () => api("connections", { action: "restart" }));
  await loadLinks("Restarted.");
});
$("link-cancel").onclick = leaveLink;
$("link-back").onclick = () => showSetting("link-form", link.name ? `Edit ${link.name}` : `Set up ${link.kind.title}`);
$("link-save").onclick = saveLink;
$("link-form").onsubmit = (e) => {
  e.preventDefault();
  checkLink();
};
$("crew-close").onclick = closeCrew;
$("crew").oncancel = (e) => {
  e.preventDefault();
  const back = { "member-form": leaveMember, "ready-view": toCrew, "share-view": toCrew, "import-view": toCrew, "setup-view": () => setupBack(), "test-form": leaveTest, "tests-view": running ? stopTests : toCrew };
  const view = Object.keys(back).find((id) => !$(id).hidden);
  (view ? back[view] : closeCrew)();
};
$("share-open").onclick = guarded(openShare);
$("share-back").onclick = $("import-back").onclick = toCrew;
$("share-view").onchange = guarded(checkShare);
$("share-save").onclick = guarded(saveShare);
$("import-open").onclick = () => $("import-file").click();
$("import-file").onchange = guarded(openImport);
$("import-save").onclick = guarded(saveImport);
$("craft-share").onclick = crafted(async () => {
  await closeCraft();
  await openCrew();
  await openShare();
});
$("ready-open").onclick = guarded(openReady);
$("ready-back").onclick = toCrew;
$("ready-update").onclick = guarded(async () => showSetup("", await ask("agent", { action: "install", all: true })));
$("setup-back").onclick = () => setupBack();
$("tests-back").onclick = toCrew;
$("tests-run").onclick = guarded(() => runTests());
$("tests-stop").onclick = stopTests;
$("test-new").onclick = guarded(() => openTest(null));
$("test-cancel").onclick = leaveTest;
$("test-pick").onmousedown = (e) => e.preventDefault(); // keeps the selection
$("test-pick").onclick = guarded(() => {
  const chosen = getSelection();
  const texts = $("test-answer").contains(chosen.anchorNode) && $("test-answer").contains(chosen.focusNode)
    ? chosen.toString().split(/[|\n]/).map((text) => text.trim()).filter(Boolean) : [];
  if (!texts.length) throw new Error("Select a few words of the answer first");
  $("test-contains").value = [$("test-contains").value.trimEnd(), ...texts].filter(Boolean).join("\n");
});
$("test-form").onsubmit = (e) => {
  e.preventDefault();
  saveTest();
};
$("member-new").onclick = guarded(() => openMember(null));
$("member-cancel").onclick = leaveMember;
$("member-form").onsubmit = (e) => {
  e.preventDefault();
  saveMember();
};
$("planner-close").onclick = closePlanner;
$("planner").oncancel = (e) => { // Escape: leave the form first, without losing the list
  e.preventDefault();
  if ($("plan-form").hidden) closePlanner();
  else $("plan-cancel").click();
};
$("plan-new").onclick = planned(() => openForm(null));
$("plan-cancel").onclick = planned(async () => {
  showForm(false);
  await loadPlans();
});
$("plan-agent").onchange = planned(() => showTools([]));
$("plan-time").onclick = () => timeField("").focus();
$("plan-form").onsubmit = (e) => {
  e.preventDefault();
  savePlan();
};
$("attach").onclick = () => $("files").click();
$("files").onchange = async (e) => {
  await attach([...e.target.files]);
  e.target.value = "";
};
document.ondragover = (e) => e.preventDefault();
document.ondrop = (e) => {
  e.preventDefault();
  attach([...e.dataTransfer.files]);
};
start();
$("text").focus();
