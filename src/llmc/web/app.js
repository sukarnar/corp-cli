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

function inline(text) {
  const out = [];
  const rule = /(`+)([\s\S]+?)\1|\*\*([\s\S]+?)\*\*|(?<![\w*])\*([^\s*](?:[^*\n]*[^\s*])?)\*(?!\w)|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g;
  let at = 0;
  for (const m of text.matchAll(rule)) {
    out.push(text.slice(at, m.index));
    if (m[1]) out.push(el("code", { textContent: m[2] }));
    else if (m[3]) out.push(el("strong", {}, ...inline(m[3])));
    else if (m[4]) out.push(el("em", {}, ...inline(m[4])));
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

function approval(event) {
  const code = el("pre");
  for (const line of event.details.split("\n")) {
    const kind = /^\+(?!\+\+)/.test(line) ? "add" : /^-(?!--)/.test(line) ? "del" : "";
    code.append(el("span", { className: kind, textContent: `${line}\n` }));
  }
  const heading = el("h3", { textContent: `${event.tool} needs your approval`, tabIndex: -1 });
  const buttons = el("div", { className: "buttons" });
  const node = el("div", { className: "approval", role: "group" }, heading, code, buttons);
  const settle = (answer) => {
    const text = { yes: "You allowed this.", always: `You allowed ${event.tool} until llmc is closed.`, no: "Not allowed." }[answer];
    buttons.replaceWith(el("p", { className: "answer", textContent: text }));
  };
  node.settle = () => buttons.isConnected && settle("no");
  if (event.answer) settle(event.answer);
  else {
    const choices = [["yes", "Allow once"], ["no", "Do not allow"]];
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
    if (event.status !== "ok") {
      tool.firstChild.prepend(el("span", { className: "bad", textContent: `${event.status}: ` }));
    }
    tool.lastChild.textContent += `\n\n${event.text}`;
    return;
  }
  let node;
  if (event.type === "user") {
    openTools = [];
    const extra = [event.skill && `Skill: ${event.skill}`, event.picture && `Picture by ${event.picture}`, ...event.files.map((f) => `File: ${f}`)].filter(Boolean);
    node = el("div", { className: "user" }, el("p", { textContent: event.text }), ...extra.map((t) => el("small", { textContent: t })));
    if (event.text.trim()) {
      node.append(el("div", { className: "reuse" },
        el("button", { type: "button", textContent: "Use again", onclick: () => compose(event.text) }),
        el("button", { type: "button", textContent: "Save prompt", onclick: () => namePrompt(event.text) })));
    }
  } else if (event.type === "tool") {
    node = fold(`${event.agent ? `${event.agent}: ` : ""}${event.name} ${event.arguments}`, event.arguments);
    if (event.agent) node.classList.add("helper");
    openTools.push(node);
  } else if (event.type === "approval") {
    node = approval(event);
  } else if (event.type === "transcript") {
    node = el("details", { className: "fold", open: true }, el("summary", { textContent: `Transcript of ${event.name}` }), codeBlock(event.text));
  } else if (event.type === "summary") {
    node = fold("Summary: the model now remembers this instead of the chat above", event.text);
  } else if (event.type === "image") {
    node = drawn(event);
  } else if (event.type === "error") {
    node = el("div", { className: "error", role: "alert" }, el("strong", { textContent: event.text }));
    if (event.hint) node.append(el("p", { textContent: event.hint }));
  } else {
    node = el("p", { className: "note", textContent: event.text });
  }
  follow(() => $("log").append(node));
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

async function talk(body, making, accepted = () => {}) {
  setBusy(true);
  status(making);
  $("scroll").scrollTop = $("scroll").scrollHeight;
  try {
    const response = await api("chat", body);
    accepted();
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let rest = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      const lines = (rest + value).split("\n");
      rest = lines.pop();
      for (const line of lines) {
        const item = JSON.parse(line);
        if (item.type === "transcript") making = body.notes ? "Writing the notes… this can take minutes" : "Working…";
        if (item.type === "thinking") status("Thinking…");
        else if (item.type === "approval") status("Waiting for your approval");
        else if (item.type !== "ping") status(making);
        show(item);
      }
    }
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
}

function chips() {
  const remove = (label, action) => el("button", { type: "button", title: "Remove", ariaLabel: `Remove ${label}`, textContent: `${label} ✕`, onclick: action });
  $("chips").replaceChildren(
    ...(skill ? [remove(`Skill: ${skill}`, () => choose(null))] : []),
    ...files.map((f) => remove(f.name, () => { files = files.filter((x) => x !== f); chips(); })),
    ...sounds.map((f) => remove(f.name, () => { sounds = sounds.filter((x) => x !== f); chips(); })),
  );
  showSpeechModel();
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

const loadLibrary = attempt(async () => {
  const { history: on, current, context, chats, prompts, closed } = await get("library");
  if (!foldsKnown) {
    foldsKnown = true;
    for (const r of regions) r.open = !closed.includes(r.dataset.region);
  }
  count("chats", chats.length);
  count("prompts", prompts.length);
  showContext(context);
  $("history-off").hidden = on;
  $("chats").replaceChildren(...chats.map((c) => {
    const when = new Date(c.updated * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    const row = savedRow(c.title, c.agent ? `${when}, ${c.agent}` : when, attempt(async () => {
      const { notes } = await (await api("open", { id: c.id })).json();
      await start();
      for (const text of notes) show({ type: "error", text });
      $("scroll").scrollTop = $("scroll").scrollHeight;
      $("text").focus();
    }), attempt(async () => {
      if (!confirm(`Delete the chat "${c.title}"? This cannot be undone.`)) return;
      await api("forget", { id: c.id });
      await (c.id === current ? start() : loadLibrary());
    }));
    if (c.id === current) row.firstChild.ariaCurrent = "true";
    return row;
  }));
  if (!chats.length) $("chats").textContent = "None yet.";
  $("prompts").replaceChildren(...prompts.map((p) => savedRow(p.name, p.text.slice(0, 200), () => compose(p.text), attempt(async () => {
    if (!confirm(`Delete the prompt "${p.name}"? This cannot be undone.`)) return;
    await api("delete-prompt", { name: p.name });
    await loadLibrary();
  }))));
  if (!prompts.length) $("prompts").textContent = "None yet. Choose Save prompt under one of your messages.";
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
  $("server").textContent = state.server;
  const agent = state.agents.find((a) => a.name === state.agent);
  $("agent-box").hidden = !state.agents.length && !state.warnings.length;
  $("agent-warnings").replaceChildren(...state.warnings.map((w) => el("p", { className: "help warning", textContent: w })));
  $("agent").replaceChildren(new Option("None", ""), ...state.agents.map((a) => new Option(a.name, a.name)));
  $("agent").value = state.agent || "";
  $("agent-about").textContent = agent ? agent.about : "";
  // An agent brings its own tools, so the switch does not apply.
  $("tools").disabled = Boolean(agent);
  $("tools").checked = agent ? state.tools.length > 0 : state.use_tools;
  $("tools-about").textContent = agent
    ? `${agent.name} can use: ${state.tools.map((t) => t.name).join(", ") || "no tools"}. It asks before it changes or runs anything.`
    : "It can read files in the folder below, and asks before it changes or runs anything.";
  $("tool-list").replaceChildren(...state.tools.flatMap((t) => [el("dt", { textContent: t.name }), el("dd", { textContent: t.about })]));
  $("skills").replaceChildren(...state.skills.map((s) => {
    const b = el("button", { type: "button", ariaPressed: "false", onclick: () => { choose(skill === s.name ? null : s.name); $("text").focus(); } },
      el("strong", { textContent: s.name }), s.about);
    b.dataset.name = s.name;
    return b;
  }));
  count("skills", state.skills.length);
  if (!state.skills.length) $("skills").textContent = "None found. The README explains how to add one.";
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
$("text").oninput = grow;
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
$("tools").onchange = attempt((e) => api("settings", { use_tools: e.target.checked }));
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
