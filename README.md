# llmc

A command-line client for local and self-hosted LLMs, for networks that use a private CA or client certificates.

It works with servers that offer the OpenAI-compatible API, such as Ollama, vLLM, LM Studio and llama.cpp. The core has no third-party dependencies.

## Install

Needs Python 3.11 or later. From this folder:

```
pip install .
pip install ".[pfx]"    # also read .pfx / .p12 client certificates
pip install ".[pdf]"    # also read PDF files
```

## Use

```
llmc doctor                                   # check config, certificates, connection
llmc models
llmc mcp                                      # check MCP servers
llmc ask "Explain mutual TLS in two sentences"
llmc ask "Review this" -f app.py
llmc ask "List the open points" -f spec.docx   # also .xlsx and .pdf
git diff | llmc ask "Write a commit message"
llmc ask "Sort this ticket" -f ticket.txt --schema ticket.json   # JSON, for scripts
llmc chat
llmc chat --resume                            # continue the latest chat
llmc history                                  # list saved chats
llmc usage                                    # tokens used, by model
llmc index contracts                          # prepare a folder of documents for searching
llmc activity                                 # tools used, and who approved them
llmc prompts                                  # list saved prompts
llmc prompts update                           # get or update the ready-made prompts
llmc chat --tools                             # let the model read files, edit, run commands
llmc ask "Bob" --skill greet                  # use a skill
llmc ask "Review app.py" --agent reviewer      # use a named agent
llmc image "a red bicycle" -m flux -o bike.png  # make a picture
llmc transcribe meeting.mp3 -m whisper        # turn a recording into text
llmc notes meeting.mp3 -o notes.docx          # write meeting notes from a recording
llmc gui                                      # graphical interface in your browser
```

With no configuration it talks to Ollama at `http://127.0.0.1:11434/v1`. If the server has one model, it is used; otherwise pass `-m`.

### Several models

List the models you want to choose from in the configuration file, above the first `[section]`:

```toml
models = ["gemma-4-31B", "qwen3.5:4b"]
model = "gemma-4-31B"    # the default; without this line, the first in the list
```

- The GUI, `llmc models` and `/model` in chat then show this list instead of everything the server has. `llmc models --all` still asks the server.
- It is a list of choices, not a restriction: `-m`, `/model NAME` and agents can name any model.
- `llmc doctor` reports models in the list that the server does not have.
- A profile can have its own list. A profile with another `base_url` does not take over the list of the main server.

### One address per model

If the model name is part of the address, such as `https://llm.corp.example/gemma-4-31B/v1`, write `{model}` in its place and list the models:

```toml
base_url = "https://llm.corp.example/{model}/v1"
models = ["gemma-4-31B", "qwen3.5-4b"]
```

`llmc` fills in the model you choose. It cannot find out which models exist, so the list is needed. `llmc doctor` checks the address of every model in it.

If the address has a short alias and the server expects another name in the request, use a `[models]` table instead of the list, with the alias on the left:

```toml
base_url = "https://llm.corp.example/{model}/v1"
model = "gemma"    # the default; without this line, the first in the table

[models]
gemma = "/genai/gemma-4-31B"
"qwen-3.5" = "/genai/qwen3.5-4b"    # quotes, because of the dot
```

You then choose models by alias everywhere: in the GUI, with `-m gemma` and in agent files. A table goes below all settings that are not in a `[section]`. If `llmc doctor` says that a model calls itself something else, put that name on the right.

## JSON for scripts

`--schema` makes `llmc ask` answer with JSON that fits a [JSON schema](https://json-schema.org/), so a script or a scheduled job can rely on it. For example `ticket.json`:

```json
{
  "type": "object",
  "properties": {
    "category": { "enum": ["network", "database", "access", "other"] },
    "urgent": { "type": "boolean" },
    "summary": { "type": "string", "maxLength": 200 }
  },
  "required": ["category", "urgent", "summary"],
  "additionalProperties": false
}
```

In PowerShell:

```powershell
$answer = llmc ask "Sort this ticket" -f ticket.txt --schema ticket.json
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$ticket = $answer | ConvertFrom-Json
if ($ticket.urgent) { "Urgent: $($ticket.summary)" }
```

- The output is only the JSON. Everything else, such as errors, goes to the error output. In a pipe or a variable it is one line, with letters such as `é` written as `\u00e9`, which every JSON reader understands.
- `llmc` asks the server to enforce the schema, as vLLM and Ollama can, and checks the answer itself in any case. If it does not fit, the model gets one more try. If that fails too, nothing is printed, and the [exit code](#exit-codes) is 6.
- **The format is checked, not the content.** A model can still choose the wrong category. Give it a way out, such as `"other"`, so that it does not have to guess.
- `--json` without a schema accepts any valid JSON.
- It works with `--agent`, `--skill`, `--tools` and `--prompt`. With tools, the server enforces the schema only at the second try, because the model could not use tools otherwise.
- A schema with a keyword that `llmc` cannot check is refused; the message lists those it knows. `format`, such as `"date"`, is passed on but not checked: use `pattern` if it matters. `$ref` works within the file, so schemas made by Pydantic do too.

## Pictures

If your server has an image model, such as FLUX or Stable Diffusion, `llmc image` makes a picture and saves it:

```
llmc image "a red bicycle, watercolour" -m flux -o bike.png
llmc image "a red bicycle" -m flux -n 2 --size 1024x1024
```

- The server must support the OpenAI-style address `/v1/images/generations`. Chat models cannot be used here, even if they can read pictures.
- Name the model with `-m`, or set `image_model = "flux"` in the configuration file, above the first `[section]`. If your models have aliases, add the image model to the `[models]` table, below your chat model: `flux = "/genai/flux"`.
- Without `-o`, the picture is saved in the current folder as `image-DATE-TIME`. Existing files are kept unless you add `--replace`.
- Some servers send an address instead of the picture. `llmc` fetches it from your configured server only; for any other server it shows the address and stops.
- If it takes longer than five minutes, raise `read_timeout` (in seconds) in the configuration file.

In the GUI, choose **Make a picture** below the message box, pick the picture model and describe the picture. `image_model` is chosen for you if you set it.

- Each picture is made from your text alone. The image model does not see the chat or earlier pictures, and the chat model does not see the pictures.
- Pictures are saved with the chat, unencrypted, and deleted with it. **Download** saves one as a file.

`llmc chat` in the terminal cannot make pictures.

## Recordings

If your server has a speech model, such as Whisper, `llmc transcribe` turns a recording into text:

```
llmc transcribe meeting.mp3 -m whisper -o meeting.txt
llmc ask "List the decisions and action items" -f meeting.txt
```

- The server must support the OpenAI-style address `/v1/audio/transcriptions`. It decides which formats and sizes it accepts; `llmc` sends the file as it is.
- Name the model with `-m`, or set `audio_model = "whisper"` in the configuration file, above the first `[section]`. If your models have aliases, add it to the `[models]` table too.
- If the speech model has its own server or address, see [below](#a-separate-server-for-speech).
- Without `-o`, the text is printed. `--language en` helps if the language is detected wrongly.

In the GUI, attach the recording like any file and pick the speech model. Send it alone to get the text, or with a question, such as "Summarize this", to have the chat model answer it. The text is saved with the chat; the recording is not. Recordings can be 100 MB together, if your server accepts that.

To talk instead of typing, choose **Speak**, say your message and choose **Done**. The text appears in the message box, where you can correct it, choose a model and send it. Nothing is sent to the chat model before that, and the sound is not saved. With `audio_model` set, you never have to pick the speech model. The browser asks for permission to use the microphone, and can remember it only if the address stays the same: start with `llmc gui --port 8765`. One message can be ten minutes long.

### Meeting notes

`llmc notes` turns a recording into a summary, the decisions, a table of action items and the open questions:

```
llmc notes meeting.mp3 -o notes.docx --about "Release meeting on 3 March, with Ann Lee and Bob Ray"
```

In the GUI, attach the recording, tick **Write meeting notes** and choose **Send**. What you type in the message box is the same as `--about`. **Save as Word** and **Save as Excel** are under the notes.

- **You do not need a recording.** A transcript works too: `.vtt` from Teams, `.srt`, `.docx` or `.txt`. If the transcript names the speakers, the notes can say who has to do what. A speech model such as Whisper does not say who is speaking, so without `--about` or names spoken in the meeting, many action items will say "not said".
- **Read the notes before you send them on.** Speech models mishear names and numbers, and a model can take a suggestion for a decision. `--transcript said.txt` also saves the text to compare with; in the GUI it is above the notes.
- Several files are taken as one meeting, in the order you give them.
- If the server refuses a long recording, split it, or save it as `.wav`: `llmc` cuts WAV files over 24 MB by itself, where it is quiet. This also works for `llmc transcribe`.
- If the transcript is longer than the model can take in, the model reads it in parts and writes the notes from what it found in each. Small details can get lost.
- Notes and transcript are saved as a chat, so you can ask about the meeting afterwards. The recording is not. `--no-history` saves nothing.
- Everyone in a meeting should know that it is recorded. Ask what your company allows.

### A separate server for speech

If the speech model is not at `base_url`, give its address in the configuration file, above the first `[section]`:

```toml
audio_base_url = "https://speech.corp.example/transcribe"
audio_model = "whisper"
```

- The address is used exactly as you write it. Only if it ends in a version, such as `https://speech.corp.example/v1`, or has nothing after the host name, `llmc` adds `/audio/transcriptions`. `llmc doctor` shows the result. `{model}` works as in `base_url`.
- The recording is sent as the form field `file`, with the model name as `model`. If the server wants another name for the recording, set it: `audio_field = "audio"`. The reply can be plain text, or JSON with `text`, `transcription` or `transcript`.
- On the same host as `base_url`, the same key is used. For another host, put its key in the `LLMC_AUDIO_API_KEY` environment variable. To use your normal key there too, set `audio_api_key_env = "LLMC_API_KEY"`.
- The key is sent in the same header as for `base_url`, unless you set `audio_api_key_header`.
- The `[tls]` settings apply to both servers. If IT set `allowed_hosts`, the speech host must be in it.

## Word, Excel and PDF files

Attach them with `-f` or in the GUI, or let an agent read them from its folder: `read_file` and `search_files` open them like text files.

```
llmc ask "Which requirements have no test?" -f spec.docx -f tests.xlsx
llmc ask --agent reviewer "Which PDF in this folder mentions a penalty?"
```

Word and Excel work without anything extra. PDF needs one package, in the same Python as `llmc`:

```powershell
python -m pip install pypdf
```

| File | What the model gets |
|---|---|
| `.docx`, `.docm` | Text, headings, lists, tables, text boxes, footnotes and comments |
| `.xlsx`, `.xlsm` | Every sheet with its row numbers and column letters, also hidden ones. Of formulas, the last result |
| `.pdf` | The text of each page, with page numbers |

- **Only text is read.** Pictures, charts and scanned pages are not. A scan is reported as one; a picture inside a document is not mentioned.
- Not read either: headers and footers, the numbers Word puts in front of headings, comments in Excel, and deleted text of tracked changes. Hidden text in Word is left out, and the model is told so.
- Tables in a PDF arrive as plain lines, so check figures from them. The Excel or Word original is more reliable.
- Files with a password or an encrypting company label cannot be read. Older formats such as `.doc` and `.xls` have to be saved as `.docx` or `.xlsx` first.
- An attached file goes to the model as a whole and may not fit; see [Long chats and token usage](#long-chats-and-token-usage). For a large one, put it in the working folder and let the model read it in parts with its tools.
- Existing Word and Excel files cannot be changed, but `llmc` can [make new ones](#save-answers-as-word-or-excel).
- Limits: 50 MB for each file, 2 million characters of text, and 60 seconds for a PDF.

### Save answers as Word or Excel

- **In the GUI,** choose **Save as Word** or **Save as Excel** under a reply. Excel appears when the reply has a table. The model does not take part in this, so the file holds exactly what you see.
- **In the terminal chat,** `/export result.xlsx` or `/export report.docx` saves the last answer.
- **An agent** can do it with the tool `save_document`, which asks you first and shows the content. The [database agent](#example-a-database-helper) has it: "Save this as orders.xlsx." For another agent, add `save_document` to its `tools:` line.

In Excel, every table becomes a sheet, named by the heading above it; other text is left out. Numbers, percentages, amounts in $, € and £ and dates such as 2026-03-01 become real values you can calculate with. Text stays text: `01234` keeps its zero, a number with more than 15 digits keeps them all, and `=1+1` does not become a formula.

- **The file has only the rows in the answer.** A model shortens long lists and can copy a value wrongly, so compare important numbers with the source. For thousands of rows, use the export of your database tool with the query from the answer.
- Numbers are read the English way: `1,234` is one thousand two hundred thirty-four.
- An existing file is never replaced. Charts, formulas and your company's templates are not supported.

### Search a folder of documents

The [documents agent](examples/agents/documents.md) answers questions from all Word, Excel, PDF and text files (`.txt`, `.md`, `.rst`, `.adoc`, `.csv`, `.tsv`) in a folder and its subfolders, and names the file and page.

**1. Install the agent:**

```powershell
llmc add documents
```

**2. Give it your folder:** add a line below `description:` in `~/.llmc/agents/documents.md`. Without it, the agent searches the folder where you start `llmc`:

```
folder: C:\work\contracts
```

**3. Prepare a large folder once.** For a small one you can skip this:

```
llmc index C:\work\contracts
```

**4. Ask,** with `llmc chat --agent documents` or in the GUI: "What is the notice period in the Acme contract?"

- Each search first reads what is new or changed, for at most 90 seconds. If that is not enough, the answer says how many documents are missing.
- **It finds words, not meanings.** "Notice period" does not find a text that only says "termination". The agent is told to try several wordings, but check an answer of "not found" yourself if it matters.
- **Check the source** it names before you rely on an answer. It sees the best passages, not every document.
- `llmc index` lists the files that cannot be read, such as scans and protected ones.
- **OneDrive:** files that are only online are left out, because reading them would download them. Right-click the folder in Explorer and choose **Always keep on this device** to include them.
- Building the index sends nothing. The passages found for a question go to your LLM server.
- The index holds the text of your documents, unencrypted, in `~/.llmc/index`. The text of a deleted document goes with the next search. `llmc index --delete` removes all indexes. With `history = false`, nothing is saved, and each session reads the documents anew.

## Graphical interface

`llmc gui` opens a chat page in your browser. It has the same features as the command line: model choice, tools with approval buttons, skills, [pictures](#pictures), [recordings](#recordings), [attached documents](#word-excel-and-pdf-files) and the connection check. It takes the same options, such as `--profile`, `--cert` and `--tools`.

**As an app with an icon:** `llmc gui --app` opens a window of its own, without tabs, using Edge or Chrome. Closing the window quits `llmc`. On Windows, this puts an icon for it on the desktop:

```powershell
llmc gui --shortcut
```

Run it in the folder where the tools should work, with the options you want, such as `--tools`. Right-click the icon to pin it to Start or the taskbar. The icon belongs to this Python: make it again if you move or recreate the virtual environment. `LLMC_API_KEY` must be a permanent variable of your Windows account, not only set in one window.

- **Chat**, **Agent** and **Code** above the message box choose [what the model may do](#modes).
- Tools work in the folder you start it in, until you choose another one with **Change folder** on the left. See [The working folder](#the-working-folder).
- Chats are saved and listed on the left; click one to continue it. Under each of your messages, **Use again** puts it back in the message box and **Save prompt** keeps it under a name. See [Saved chats and prompts](#saved-chats-and-prompts).
- **Clear** empties the message box and removes attached files and a chosen skill. The chat stays, and Ctrl+Z brings the text back, but not the files. **New chat** at the top left starts over.
- Formulas and symbols that the model writes as LaTeX, such as `$\rightarrow$`, are shown as plain characters (→). This also works in the terminal, but output sent to a file or program stays as the model wrote it. LaTeX that is too complicated for this, such as a matrix, stays as it is.
- Click **Chats**, **Saved prompts** or **Skills** on the left to fold that part away, and again to open it. `llmc` remembers this for the next time.
- **Theme** at the bottom left changes the colors: light, dark, sepia, midnight, forest or high contrast. **Like Windows** is light or dark as Windows is. `llmc` remembers your choice.
- **Documentation** at the bottom left opens this text, with a search box and a list of its parts. It comes from your copy of `llmc`, so it fits your version and needs no internet.
- Reloading the page keeps the conversation, unless a reply is being written: that reply is stopped.
- **Agents** on the left [makes and changes agents](#make-and-change-agents-in-the-gui), and **Schedules** [runs them at fixed times](#run-an-agent-at-fixed-times).
- **Settings** [changes the server, certificates, models and connections](#settings-in-the-gui).
- The page is served by `llmc` on `127.0.0.1` only and loads nothing from the internet. The address contains a random key, new at every start, that gives access to the conversation and tools, so do not share it.
- `--no-browser` prints the address without opening it. `--port` sets a fixed port.

### The working folder

**Change folder** on the left lists the folders of this computer and those you used lately. You can also paste a path. **Work in this folder** has the same effect as starting `llmc` there:

- The model, and agents without a `folder:` of their own, read and change files there. Agents, skills and tests in its `.llmc` folder are used, and those of the old folder are not.
- The chat goes on. Tools that you allowed for the session ask again; those from `--allow` do not.
- New schedules run there. Existing ones stay in their folder.
- A chat that you open again says so if it was held in another folder, and offers to go there.
- It lasts until you close `llmc`. The next time, the folder where you start it counts again, or the one of the icon.

The model can read every file in the folder and below without asking, so choose a small one rather than your whole user folder.

## Saved chats and prompts

Chats from `llmc chat` and `llmc gui`, and questions you type for `llmc ask`, are saved on this computer. `ask` saves nothing when its input or output is piped or redirected, as in scripts, unless you add `--save-as TITLE`. `llmc gui --resume ID` opens a saved chat in the GUI.

| In the terminal | In `llmc chat` | |
|---|---|---|
| `llmc history` | `/history` | List the latest 50 chats, with their IDs |
| `llmc history list invoice` | `/history invoice` | Find chats that contain all the words, and show where |
| `llmc history show ID` | | Print a chat |
| `llmc chat --resume ID` | `/resume ID` | Continue a chat; without an ID, the latest |
| `llmc history delete ID` or `--all` | | Delete chats |
| | `/compact` | Replace the chat by a summary, [to free space](#long-chats-and-token-usage) |
| `llmc prompts` | `/prompts` | List saved prompts |
| `llmc prompts save NAME "text"` | `/save NAME` | Save a prompt; in chat, your last message |
| `llmc ask --prompt NAME "more text"` | `/prompt NAME more text` | Use a saved prompt, with your own text after it |
| `llmc prompts show NAME`, `delete NAME` | | Print or delete a prompt |
| `llmc prompts update` | | Get or update the [ready-made prompts](examples/prompts/README.md) |

- **In the GUI,** type in **Search in chats** on the left. It looks in titles, prompts, names of attached files, replies and transcripts, but not in what tools returned. All words must occur, in any order; put an exact text in double quotes. Choose a result to open the chat at that place.
- **Ready-made prompts** for most features, with gaps to fill in, are in [examples/prompts](examples/prompts/README.md). `llmc prompts update` copies them to your saved prompts, or updates them after an update of `llmc`. It keeps your changes, and does not bring back what you deleted. `llmc prompts update "db-*" "git-*"` takes only some.
- Chats are in `~/.llmc/history`, prompts in `~/.llmc/prompts` as text files you can edit. If `LLMC_CONFIG` is set, both folders are next to that file.
- **Chats are not encrypted.** They contain your prompts, attached files, replies and everything tools returned, such as file contents and database rows. They stay until you delete them.
- To save nothing, use `--no-history` for one session or set `history = false` in the configuration file. This does not delete older chats.
- Continuing a chat sends all of it to the server you use now. `llmc` warns if that is not the server the chat was held with.
- Continuing a chat uses its agent again, but not its model or tool setting. Approvals are not remembered.
- If a reply fails or is stopped, your prompt is still saved, but the model does not remember that turn.

## Long chats and token usage

The whole chat is sent to the model with every message, and a model can take in only so much: its context. When a chat outgrows it, the server refuses, or the model silently forgets the beginning.

**Tell `llmc` the limit.** vLLM reports it, and `llmc` asks when a chat gets long. Ollama and some gateways do not. Then set it in the configuration file, above the first `[section]`; for Ollama, use the value of `num_ctx`:

```toml
context = 32768
# or one for each model:
context = { "gemma-4-31B" = 131072, "qwen3.5:4b" = 32768 }
```

`llmc doctor` shows the limit it found.

**What happens then**

- `llmc chat` shows after each reply how full the context is, and `/context` shows it at any time. The GUI shows it above the message box. The number is an estimate, which gets better once the server has counted the tokens of a longer request.
- From 75% on, old tool results, such as files the model read, are shortened until the chat fills about half. The latest results and skills stay whole. This also works in the middle of a long task of an agent. Without a known limit, nothing is shortened.
- From 80% on, `llmc` suggests `/compact`.

**`/compact`** has the model write a summary, which replaces the chat for the model. Your last question and its answer stay as they are, unless they are long. Add what matters most to you: `/compact keep all table names`. In the GUI, choose **Summarize to free space**.

- You can still read the whole chat, but the model knows only the summary, and this cannot be undone. Read the summary: a model can leave something out.
- If the summary fails or is stopped, the chat stays as it was.

**Token usage.** If the server counts tokens, `llmc chat` and the GUI show the numbers for each reply, with those of its tool steps and of other agents. `llmc ask --show-usage` prints them too, apart from the answer. `llmc usage` adds them up:

```
llmc usage                    # the last 30 days, by model
llmc usage --by day --days 7
llmc usage --by agent
llmc usage --delete
```

- The record is `usage.jsonl`, next to the configuration file. It has the time, server, model, agent and numbers of each request, but no text. Scripts are included. With `--no-history`, or `history = false`, nothing is recorded.
- Pictures, recordings and replies you stopped are not counted.

## Activity log

`llmc` records every tool a model calls, in `llmc ask`, `llmc chat`, the GUI and scheduled runs such as the [daily briefing](#example-a-daily-briefing). It shows what an agent did, and which steps it left out. In the GUI, choose **Show activity**.

```
llmc activity                          # the latest 50 calls of the last 7 days
llmc activity web_browser --days 30    # only calls that contain a text
llmc activity --agent flexdeploy
llmc activity --problems               # only what failed, or was declined or stopped
llmc activity --csv activity.csv       # all calls of these days, for Excel
llmc activity --delete
```

```
2026-12-26 09:31:05  flexdeploy: web_browser_click  (ok, you approved, 0.8 s)
    target: e11, element: Deploy
```

- Each call is recorded when it ends: time, agent, tool, arguments, folder, model, how it was approved, how long it took and how it ended. A failure is recorded with its message.
- **Results are not recorded,** and arguments are cut after 300 characters. Arguments called `password`, `token` or similar are left out, but a secret inside a command or a text is not noticed.
- The record is `activity.jsonl`, next to the configuration file. It is not encrypted and grows until you delete it.
- It follows the setting for saving chats: with `--no-history` or `history = false`, nothing is recorded. `activity = true` records always, `activity = false` never.
- **It is a help, not proof.** You can change or delete the file, and a program that is ended by force cannot record its last call. What an approved command or a server does by itself is not in it either.

## Modes

| Mode | What the model can do | When it asks you |
|---|---|---|
| **Chat** | Only answer | Never |
| **Agent** | Use [tools](#tools), skills and MCP servers, or those of the [agent](#agents) you chose | Before it changes or runs something |
| **Code** | Read, search and change files in the working folder, and run commands | Once per request to agree to its plan, and before every command |

Choose the mode above the message box in the GUI, with `--mode code` on the command line, or with `/mode code` in `llmc chat`. `--mode agent` is the same as `--tools`. You can switch during a chat. The model must support tool calling for Agent and Code.

### Long tasks in Agent mode

After 25 rounds of tool calls, the agent pauses and asks whether it should go on. **Continue** in the GUI, or `/continue` in `llmc chat`, lets it go on where it stopped, for up to 25 more rounds.

- **Look at what it did before you continue.** If it repeats the same calls, write what it should do differently instead.
- It keeps its checklist and the tools you allowed for the session. All others still ask.
- You can also continue later: open the saved chat, choose the **Agent** mode or the agent again if needed, and choose **Continue**.
- `llmc ask` cannot wait for you. If you typed the question yourself and chats are saved, it prints the command to go on with, and ends with exit code 1.
- **Where nobody can continue, it is a failure:** in scripts, schedules and agent tests, and when one agent works for another. Give the agent a smaller task there.

### The checklist in Agent mode

For a request with several steps, the model writes a checklist and ticks the steps off while it works. In the GUI the list stays at the top of the chat until the answer is complete, and makes room when a tool needs your approval. `llmc chat` prints it once, and then a line for each step.

- Every agent can use it; it need not be in the agent's `tools:` line. Short requests get no list. To ask for one, write for example "Make a checklist first".
- **It never asks for permission and gives none.** Every tool still asks as before. To agree to a plan before files are changed, use [Code mode](#code-mode).
- **The ticks are what the model says it did**, not a check by `llmc`. The tools it used are shown in the chat. If it finishes without ticking off a step, `llmc` tells you which.
- After several tool calls without an update, `llmc` reminds the model of its list. Updates do not count toward the [limit of 25 rounds](#long-tasks-in-agent-mode), unless there are very many.
- `checklist = false` in the configuration file turns it off, which also makes each request a little shorter. For everybody, IT can set `disabled_tools = ["update_checklist"]`.

### Code mode

```powershell
llmc chat --mode code
```

1. The model reads the files your request is about and shows a plan. Nothing is changed until you agree. If you decline, write what should be different.
2. It then changes files without asking for each one. That holds for this request only: your next message needs a new plan.
3. Afterwards, **Review changes** in the GUI shows every changed file. **Undo** puts a file back as it was before the first change, and **Keep** accepts it. In `llmc chat` these are `/changes`, `/undo [FILE]` and `/keep [FILE]`. The model is told what you undid.
4. After 60 rounds of tool calls it pauses. **Continue**, or `/continue`, goes on with the same plan.

What to know:

- **It still asks** for each change of a file or folder whose name starts with a dot, such as `.git`, `.github` or `.llmc`, of `LLMC.md`, and of likely secrets such as key files. Files outside the working folder are closed.
- **The plan is not checked against the changes.** After you agree, the model could change other files in the folder too, so look at the review.
- **Undo covers the model's own edits, not what a command did.** If you or a command also changed a file, it says so and asks before it undoes that too. Files over 2 MB cannot be changed.
- **The list of changes is lost when `llmc` closes.** The files stay as they are. `llmc ask --mode code` only prints which files it changed, so use `llmc chat` or the GUI if you may want to undo. For anything important, also use Git.
- Code mode uses skills, but not your own tools or MCP servers. It can ask [the agents you list](#agents-in-code-mode), which can.
- For scripts, `--allow propose_plan` agrees to every plan. IT can turn off tools for Code mode too, with `disabled_tools`. Without `propose_plan`, every change asks.

### Project notes in LLMC.md

Put a file `LLMC.md` in the folder of a project, and the model gets it with every message in Agent and Code mode. So you need not repeat how things are done there:

```markdown
- Packages are in src, one .pks and one .pkb for each.
- Parameters start with p_, local variables with l_.
- Errors use raise_application_error with -20100 to -20199.
- Never use COMMIT inside a package.
- Ask the database agent for column names. Do not guess.
```

Write it in any editor, or with **Project notes** under the working folder in `llmc gui`. You can also ask in Code mode: "Look at this project and write LLMC.md with its structure and naming rules". Then correct it, because the model may have guessed.

- **Keep it short.** It takes up context with every message, and a small model follows a few clear rules better than many. Only the first 8,000 characters are used.
- **Write no passwords in it.** It is sent to the model, and it is a normal file of the project that others get too.
- **It is only advice.** It cannot approve anything or give an agent more tools. The model can also forget or ignore a rule, so check what matters.
- **In a project from somebody else, read it first.** `llmc` says when it uses the file. In Code mode, a change of it asks you even after you agreed to a plan, because it affects later chats.
- Only the file directly in the working folder counts. For an agent with a `folder:` line, that is its folder. Agents that get work from others read it too. Chat mode does not.

### Tests in Code mode

`llmc` can run the tests of a project after each change, and let the model correct what fails. Choose **Code**, then **Test command** under the working folder, or add a line for the folder to `config.toml`:

```toml
[test_commands]
'C:\work\app' = "python -m pytest -q"
```

- **It runs when the model is done**, if it changed files. If tests fail, the model gets the output and corrects its work, at most 3 times for each request. Then `llmc` stops and shows what still fails. The result is also in **Review changes**.
- **The exit code decides.** 0 means passed, everything else failed. For PL/SQL, use [this script](#test-plsql-in-code-mode), because SQLcl itself ends with 0 even if a test failed. If you join commands with `;` in PowerShell, only the last one counts.
- **It does not ask**, because you agree to it with the plan, which shows the command. Without an agreed plan it asks. All other commands always ask.
- **The tests run with your rights, and so does the code that the model just wrote.** Undo does not cover what they do. Use a test database, never a real one, and do not set this for a project that you do not trust.
- **The review marks a changed test**, so that a failure is not hidden by a weaker test. It recognizes tests by their names, such as `test_x.py`, `ut_orders.pks` or a folder `tests`.
- The command holds for exactly this folder, not for those below it. It is stopped after 10 minutes. A project cannot set it: only your own configuration and that of IT count.
- In scripts, `--allow run_project_tests` runs it even without a plan. IT can turn it off with `disabled_tools = ["run_project_tests"]`.

### Agents in Code mode

List the [agents](#agents) that Code mode may ask, near the top of `config.toml`, above the first `[section]`. Then restart `llmc`:

```toml
code_agents = ["database"]
```

Now it can ask `database` for the columns of a table while it changes a package. That agent uses its own tools, such as SQLcl through MCP.

- **An agent asks you as it does elsewhere.** Its tools need the same approvals, and `read_only` and the other limits of its server hold. Your agreement to a plan does not cover what an agent does. `--allow` does, if you name one of its tools.
- **It cannot use the built-in tools that change files or run commands**, even if its file lists them, so those changes stay in the review.
- **Undo does not cover what an agent does with an MCP server or with your own tools**, such as a push or a sent email. An agent may also do this before you agreed to a plan. Read those questions carefully, and list only agents you need.
- A name that does not exist in the current folder gives a warning, because projects can have their own agents.
- IT can turn this off with `disabled_tools = ["run_agent"]`, which also stops agents from handing work to each other.

## Tools

Tools are off unless you choose the Agent or Code [mode](#modes), pass `--tools` or set `use_tools = true`. They work in the folder you start `llmc` in. The model must support tool calling.

| Tool | Asks first? |
|---|---|
| `read_file` | Only for likely secrets, such as `.env` and key files |
| `list_files`, `search_files`, `search_documents`, `load_skill`, `run_agent`, `update_checklist` | No |
| `write_file`, `edit_file`, `save_document` | Yes, and shows the change |
| `run_command` (PowerShell on Windows, `sh` elsewhere) | Yes, every time |
| Your own tools | Yes, unless `ask = false` |

- When nobody can answer, for example in a script or with piped input, those actions are denied. `--allow write_file` lets one tool run without asking.
- File tools cannot leave the working folder. **An approved command can**: it runs with your full rights, so read it first. `--allow run_command` removes that check completely.
- The model can be misled by text inside files it reads. The approval prompt is your protection against that.
- Tool definitions and file contents use up context. If a local model forgets things or ignores tools, raise its context length (in Ollama, `num_ctx`) and [tell `llmc`](#long-chats-and-token-usage).
- More tools can come from MCP servers; see below.

Add your own tools in the configuration file. The program gets the arguments as JSON on its standard input and prints its result:

```toml
[tools.lookup_ticket]
description = "Get the status of a support ticket"
command = ["python", 'C:\tools\ticket.py']
ask = false    # only for tools that change nothing

[tools.lookup_ticket.parameters]
id = "Ticket number, such as ABC-123"
```

If a parameter names a file in the working folder that the program will run, add `show = "PARAMETER"`. Then the approval shows the whole file, "always allow" is not offered, and a file that changes after you read it is not used.

### Example: use your own Python function

[examples/tools](examples/tools) has a function that compares the emails of two CSV files (`compare_emails.py`) and small scripts that turn it into a tool. To use your own code, change the `import` line in the script that fits it:

| Your code | Script |
|---|---|
| A function that takes two file paths and returns YES or NO for each email | `compare_emails_tool.py` |
| A `main()` that reads `--source` and `--target` with `argparse` and prints the result | `compare_emails_argparse_tool.py` |

Your file must call `main()` only under `if __name__ == "__main__":`, and its name cannot contain spaces or hyphens.

Copy your file and the script to a permanent folder, such as `C:\tools`, and add this at the end of your configuration file. Use the Python that has the packages your code needs, and the name of the script you chose:

```toml
[tools.compare_emails]
description = "Compare the emails in a source CSV file with a target CSV file. Returns YES or NO for each source email."
command = ['C:\path\to\python.exe', 'C:\tools\compare_emails_tool.py']
ask = false    # only if your code changes nothing

[tools.compare_emails.parameters]
source = "Source CSV file, such as source.csv"
target = "Target CSV file, such as target.csv"
```

`llmc tools` then lists it, and the `email-compare` agent below uses it. The function decides; the AI only picks the files and repeats the answer. With hundreds of emails the AI may leave lines out, so let your function save a results file and print only the totals.

## MCP servers

An MCP server is a program that offers tools, for example for a database. `llmc` starts it on this computer when tools are on, and stops it at the end. Add servers to your own configuration file; a project folder cannot add any.

```toml
[mcp.NAME]
command = ["program", "argument"]
```

| Setting | Meaning |
|---|---|
| `command` | Program and arguments |
| `env` | Extra environment variables, such as `{ TNS_ADMIN = 'C:\oracle\network' }` |
| `read_only` | For Oracle SQLcl: allow only queries and `DESC`, `INFO`, `DDL` (see below) |
| `plans` | With `read_only`: also allow execution plans, [see below](#oracle-database-read-only); default: false |
| `connections` | Database connections the model may use; default: all |
| `tools` | Offer only these tools; default: all |
| `trust` | Tools that run without asking; default: none |
| `timeout` | Seconds to wait for a tool; default: 120 |

The tools appear as `NAME_tool`, for example `oracle_run-sql`, also in agent files and for `--allow`. `llmc mcp` starts the servers and shows what they offer. If one does not start, that command, the chat and the GUI (below the agent picker) say why. Stopping a reply or reaching the timeout ends the server's session, so that nothing keeps running.

Only local servers that use the `initialize` handshake (protocol 2025-11-25 or older) are supported. Network servers and sign-in are not.

### Oracle Database, read-only

This uses the MCP server in Oracle SQLcl (25.2 or later, with Java 17 or 21).

**1. Ask your DBA for an account that can only read.** This is the protection that counts:

```sql
CREATE USER llm_ro IDENTIFIED BY "a-strong-password";
GRANT CREATE SESSION TO llm_ro;
GRANT READ ON sales.orders TO llm_ro;
GRANT READ ON sales.customers TO llm_ro;
```

Use `READ`, not `SELECT`, which also allows locking rows. Do not grant roles, `ANY` privileges or `EXECUTE`.

**2. Save the connection in SQLcl.** Start `sql /nolog` and enter this. SQLcl should ask for the password; Oracle's own example puts it in the command instead, as `llm_ro/password@//...`, which leaves it on screen. It is stored in `.dbtools` in your home folder:

```
conn -save reporting_ro -savepwd llm_ro@//dbserver:1521/service
```

**3. Add it to `config.toml`:**

```toml
[mcp.oracle]
command = ['C:\sqlcl\bin\sql.exe', "-R", "4", "-mcp"]
read_only = true
connections = ["reporting_ro"]
trust = ["list-connections", "connect"]
```

`-R 4` turns off SQLcl commands that reach this computer. Oracle's documentation calls it the default, but since 26.1.2 it is not. With `read_only`, `llmc` adds it when it is missing.

**4. Check it, then use it:**

```
llmc mcp
llmc ask "Connect to reporting_ro. How many orders came in last month?" --tools
```

For everyday use, an agent that has only the database tools is safer than all tools. Save this as `~/.llmc/agents/oracle.md`:

```
---
description: Answers questions from the Oracle database. Can only read.
tools: oracle_list-connections, oracle_connect, oracle_run-sql, oracle_run-sqlcl
---
Connect to reporting_ro first. Look up table and column names in all_tables and
all_tab_columns before you query them; never guess names. Limit results with
FETCH FIRST 50 ROWS ONLY. Show the query you used with your answer.
```

**What `read_only = true` does**

- Offers only `list-connections`, `connect`, `disconnect`, `run-sql` and a limited `run-sqlcl`. Tools `llmc` does not know stay hidden. SQLcl 26.3 renamed its tools (`connections_list`, `sql_run`, `sqlcl_run`); `llmc` accepts both and always shows the first names.
- Lets `run-sql` send only a single `SELECT` or `WITH` query. It refuses changes, PL/SQL, several statements, `FOR UPDATE`, sequences and Oracle's `DBMS_` and `UTL_` packages, apart from a few harmless functions.
- Lets `run-sqlcl` send only `DESC name`, `INFO name` or `DDL name`, where the name may be `OWNER.NAME`. Names in double quotes and any further words, such as `SAVE file`, are refused, and so are all other SQLcl commands. `-R 4` turns `INFO` off, so `llmc` sends a query for the columns, keys and indexes instead. To hide these commands, leave `run-sqlcl` out of the `tools` setting.
- With `plans = true`, also lets it send `PLAN` and one query, for the estimated execution plan. Oracle does not run the query for that, but writes the plan to its table `PLAN_TABLE`, which normally is temporary and private to your session. If your account has a table of that name itself, the rows go there. If IT set `mcp_read_only`, only IT can allow this.
- Fills in the model name that SQLcl keeps in its records, instead of letting the model guess it.
- Removes comments, including optimizer hints, and sends the query on one line. The approval shows exactly what is sent.

**What it cannot do:** see what a stored function or view does. A query that calls your own function is allowed, and that function may change data. Only the account's rights prevent this.

Query results are sent to your LLM server. Give the account access only to data that may go there.

## Skills

A skill is a folder with a `SKILL.md` that tells the model how to do a kind of task:

```
---
name: release-notes
description: Write release notes in our house style. Use for changelogs and release notes.
---
Group changes under Added, Changed and Fixed. One line each, for customers...
```

Put it in one of these places. If names clash, the later one wins:

1. `.llmc/skills/release-notes/` in the working folder
2. `~/.llmc/skills/release-notes/`
3. `C:\ProgramData\llmc\skills\` or `/etc/llmc/skills/`, for skills deployed by IT

Use one with `llmc ask --skill release-notes` or `/release-notes` in chat. With tools on, the model also sees the names and descriptions and loads a skill by itself when it fits. `llmc skills` lists them. Skills steer the model, so review those that come with a project you downloaded.

### Write and change skills in the GUI

In `llmc gui`, choose **Manage skills** on the left, under your skills.

- **New skill** asks for a name, what the skill is for and its instructions, and saves it in `~/.llmc/skills/`. You can use it at once. **Copy** starts from an existing skill and copies the other files in its folder too.
- **The description decides whether the model finds the skill.** It sees nothing else until it loads it. Write what the skill does and when to use it, with the words people use.
- The page says why a skill does not work, which file is used if two have the same name, and which agents name it in their instructions. It warns if the instructions are so long that the model would get only the first part.
- **Edit** changes only what you changed, so `llmc add --update` can still bring new versions of ready-made skills. Other files in the folder of a skill, such as scripts, are listed but not edited here.
- **Remove** renames the file to `SKILL.md.old`. To get the skill back, rename it again.
- Skills from IT are shown and cannot be changed.
- **Evaluate** measures what a skill adds, or whether your last change made it better. See [Find out what a skill adds](#find-out-what-a-skill-adds).

To check that an agent uses a skill, [add a test](#test-an-agent) with `load_skill: NAME` under the tools it must use.

## Agents

An agent is a Markdown file with instructions, the tools it may use and, if you like, a model:

```
---
description: Reviews code for bugs and security problems
tools: read_file, list_files, search_files
model: gemma-4-31B
---
Review the code the user names. Report each problem with its file and line.
Do not suggest style changes.
```

Save it as `reviewer.md` in one of these places. If names clash, the later one wins:

1. `.llmc/agents/` in the working folder
2. `~/.llmc/agents/`
3. `C:\ProgramData\llmc\agents\` or `/etc/llmc/agents/`, for agents deployed by IT

Use it with `--agent reviewer`, with `/agent reviewer` in chat, or with the picker in the GUI. `llmc agents` lists them.

Ready-made agents are in [examples/agents](examples/agents). Install one with a command, for example `llmc add reviewer`; see [below](#install-and-update-ready-made-agents):

- `reviewer` finds bugs and only reads.
- `fixer` makes small changes.
- `email-checker` flags the emails of one CSV file that exist in another. It can do this alone.
- `email-reader` reads the emails and hands them to `email-checker`, as an example of two agents working together.
- `apex` changes Oracle APEX applications written in APEXlang. It needs [some setup](#example-oracle-apex-with-apexlang).
- `apex-theme` prepares the move of an older APEX application to Universal Theme and [checks the result](#example-move-an-apex-application-to-universal-theme).
- `email-compare` does the same check with your own Python function, which is more reliable. It needs the [`compare_emails` tool](#example-use-your-own-python-function).
- `database`, `documents`, `browser`, `servicenow`, `flexdeploy`, `travel`, `git`, `release`, `outlook`, `briefing`, `pdr`, `plsql-tester` and `table-maker` have their own examples below.

- An agent can use only the tools it lists, and turns them on without `--tools`. Without a `tools` line it can only read. An empty `tools:` means none.
- Tools that change or run something still ask for approval, and tools disabled by IT stay disabled. An agent file cannot change that.
- Its tools work in the folder where you start `llmc`. To give it a fixed one, add a line such as `folder: C:\work\my-project`. `~` and variables such as `%USERPROFILE%` work, and a relative path starts from the folder where you start `llmc`. The agent then cannot reach files outside that folder. `--file` still means the folder you are in.
- To have a file changed, name it in your message, such as `src/app.py`, instead of attaching it in the GUI. A browser does not tell `llmc` where an attached file is stored.
- An agent file inside a project can only name a folder inside that project.
- `-m` wins over the agent's model, which wins over the configuration file.

### Make and change agents in the GUI

In `llmc gui`, choose **Agents** on the left. The page lists all your agents with the file each one comes from and the folder it works in.

- **New agent** asks for a name, what the agent is for, its instructions, tools, folder and model. It is saved in `~/.llmc/agents/`. **Copy** starts from an existing agent.
- For each tool you see whether it asks before it runs. Tick only what the agent needs. Tools from servers and your own Python tools must be in `config.toml` first.
- **It says why an agent does not work**, for example because a tool is not set up or its folder does not exist, and which file is used if two agents have the same name.
- **Edit** also works for agents in a project's `.llmc/agents/`, but not for those from IT. It changes only the lines you changed, so `llmc add --update` still works.
- **Remove** keeps the file as `NAME.md.old`. It warns you if a schedule uses the agent.
- **Ready-made agents** lists the examples. **Install** and **Update** do the same as [`llmc add`](#install-and-update-ready-made-agents), and then show what is left to do, with the section for `config.toml` to copy. **Set up** shows that again.
- **Tests** holds the [saved questions](#test-an-agent) for an agent and runs them.
- Opening the page also reads agent and skill files that you copied or changed by hand, without a restart. If anything changed, tools you allowed for the session ask again. For changes to `config.toml`, see [Settings](#settings-in-the-gui).

### Share agents and skills

Put agents and skills into one file, and give it to a colleague by email or on a shared drive:

| | In the GUI | In the terminal |
|---|---|---|
| Make a file | **Agents**, **Share**, tick what you want, **Save file** | `llmc share NAME NAME` |
| Install from it | **Agents**, **Import**, choose the file | `llmc import FILE` |

In the terminal, `llmc share` alone lists what you can share, and a name takes both the agent and the skill that have it.

**What is in the file:** the agents with their [tests](#test-an-agent), and the skills with all their files. Your settings, connections, keys and own Python tools are never in it. The `folder:` line of an agent is left out, and so are hidden files, key files and old versions. What comes from IT cannot be shared.

- **Look at the warnings before you send it.** `llmc` points out lines that look like a password, email addresses, personal folders, and entries you made in a ready-made skill, such as "Our database". It cannot find everything, so read your own texts too. The file is not encrypted.
- It also says what your colleague needs besides the file, such as a tool you set up yourself, or a skill the agent names.

**When you import,** you see every agent and skill first: what it may use, which tools do not ask here, what is missing on your computer, and the text of each file. Nothing is installed until you choose it.

- If you have another version, yours stays unless you tick the new one. Then the old files are kept as `.old` files, and the folder and model of your agent and your entries in ready-made skills stay.
- A shared file cannot choose the folder an agent works in, change your settings, or approve anything. Tools that need approval still ask.
- **Install only what comes from somebody you trust.** Instructions decide what a model does with your files and connections, and a skill can bring programs. `llmc` checks that the file is well formed, not that its instructions mean well. If a schedule uses an agent with the same name, `llmc` warns you, because the new one would then run without you.
- Tools and connections must be set up on each computer. For those that come with `llmc`, it names the [command](#install-and-update-ready-made-agents) that shows how.

### Settings in the GUI

In `llmc gui`, choose **Settings** at the bottom left. There you can change the address of the model server, the certificates and the models, and set up which websites, Git repositories, Outlook folders and Oracle connections agents may use. All of it is stored in your configuration file, so it also works from there.

- **Check** connects to the server or starts the program once with your settings, says whether it works, and shows which lines of `config.toml` change. **Save** writes exactly those, and uses them right away, without closing `llmc`. Only the connection that you changed is restarted.
- Before each change, a copy of the file goes to the folder `config-backups` next to it. Comments stay, except inside a line that changes.
- **Show the names in my Outlook** lists your mail folders and calendars.
- **Restart connections** reads the file again after you changed it by hand, and starts all connections anew. A new session also ends database sessions and sign-ins in the browser.
- A database that you set up here is always read-only. Turning that off, allowing `--send` for emails, and choosing the tools that run without asking need an editor. The page shows them.
- Connections from IT are shown and cannot be changed.
- Options of the command line and `LLMC_` variables win over the file. The page says so where that is the case. With `--profile`, it changes that profile.
- The page never shows or stores the API key, only the name of the variable that holds it. A variable that you set in Windows is seen after you start `llmc` again.
- If a private key has a password, set `LLMC_KEY_PASSWORD`; the page does not ask for it. The password you typed when you started `llmc` stays in use until you change the certificates.
- The checks of certificates cannot be turned off, and plain http to other computers cannot be allowed here.

### Install and update ready-made agents

```
llmc add                    # list them, and what you have
llmc add database           # install one, with its skill, tool or server
llmc add --update           # update all you have, after updating llmc
```

- `llmc add NAME` also says what is left to do. It prints the section for your configuration file, with the paths of this computer filled in, but never changes that file.
- **An update keeps your changes**, such as the first section of a skill or the `folder:` line of an agent. If you and the new version changed the same lines, or you changed a Python file, it leaves your file alone and says so.
- The first time, it cannot tell your changes in files you copied by hand from an older version. It then updates nothing by itself. `llmc add --update --replace` takes the new files, keeps your settings in the first section of a skill and the `folder:` and `model:` lines, and saves the old file next to the new one as `.old`. Copy other changes over from there.
- The files come with `llmc` itself; nothing is downloaded.

### Example: Oracle APEX with APEXlang

The [apex agent](examples/agents/apex.md) edits an APEX application that you exported as APEXlang files. It needs APEX 26.1 or later, SQLcl 26.1.2 or later and [Oracle's skills](https://github.com/oracle/skills).

**1. Copy Oracle's skills** for your APEX version; this is for 26.1. Leave out Oracle's `apexlang-compile` and `apexlang-deploy`, which are for Linux shells.

```powershell
git clone --depth 1 https://github.com/oracle/skills.git "$HOME\oracle-skills"
New-Item -ItemType Directory -Force "$HOME\.llmc\skills" | Out-Null
Copy-Item -Recurse -Force "$HOME\oracle-skills\apex\apexlang-26-1-*" "$HOME\.llmc\skills\"
```

**2. Install the agent and the tool:**

```powershell
llmc add apex
```

**3. Add the tool** at the end of the configuration file, with your paths to Python and SQLcl:

```toml
[tools.apex_validate]
description = "Check an APEXlang application with SQLcl. Returns 'Validation successful' or the errors."
command = ['C:\path\to\python.exe', '%USERPROFILE%\.llmc\tools\apex_validate_tool.py', 'C:\sqlcl\bin\sql.exe']
ask = false

[tools.apex_validate.parameters]
folder = "Folder that holds application.apx, relative to the working folder, such as ."
```

**4. Export the application** in SQLcl, connected to the parsing schema of a development workspace: `apex export -applicationid 104 -exptype apexlang`. Keep an untouched copy, or use git.

**5. Start the agent** in the folder of the exported application: `llmc chat --agent apex`. You approve each change to a file. The check runs without asking: it uses no database and changes nothing.

**6. Import the result yourself** in SQLcl, connected to the development schema: `apex import -input .`

The agent reads a lot of documentation. If the model forgets its instructions, raise its context length. A file that passes the check can still do the wrong thing, so test the application before you use it.

### Example: move an APEX application to Universal Theme

The [apex-theme agent](examples/agents/apex-theme.md) prepares the move of an older APEX application to Universal Theme 42. It lists the templates in use, suggests new ones, ranks the pages by risk and writes a plan. From old tabs it makes a script that creates the navigation menu. Afterwards it compares the exports, to show what got lost. The [step-by-step guide](examples/skills/apex-universal-theme-migration/README.md) covers the whole migration; the instructions for the AI are in the [skill](examples/skills/apex-universal-theme-migration/SKILL.md).

**You switch the theme yourself**, with the Switch Theme wizard in APEX, on a copy of the application. The switch cannot easily be undone.

**1. Install the skill, the agent and the tool:**

```powershell
llmc add apex-theme
```

**2. Add the tool** at the end of the configuration file, with your path to Python. It needs no database and no SQLcl:

```toml
[tools.apex_theme]
description = "Audit an APEX SQL export before a move to Universal Theme 42, write a script that creates a menu from its tabs, or compare the exports from before and after. Writes reports to the folder theme-audit."
command = ['C:\path\to\python.exe', '%USERPROFILE%\.llmc\tools\apex_theme_tool.py']

[tools.apex_theme.parameters]
export = "SQL export, relative to the working folder: a .sql file, a .zip file or the folder of a split export, such as before"
compare_with = "Usually empty. To compare, the export made after the switch, such as after"
menu_for_app = "Empty, or the application ID of the copy, to write a script that creates a navigation menu from its tabs"
```

**3. Export the application as SQL** in SQLcl: `apex export -applicationid 100 -split -dir before`. On APEX 26.1 or later, add `-exptype SQL`.

**4. Start the agent** in the folder that holds `before`:

```
llmc chat --agent apex-theme
```

Ask it to audit `before`. The reports and `plan.md` go to the folder `theme-audit`.

**5. If the application has tabs**, create the menu before the switch, because two levels of tabs block it. Copy the application, export the copy as SQL, and ask the agent to make the menu, with the ID of the copy. Review `navigation.csv`, then run the script in SQLcl as the parsing schema: `@theme-audit/create_navigation_menu.sql`. It creates the list "Migrated Navigation Menu" with the parent tabs at the top level. Then delete the parent tabs in APEX, and after the switch choose the list as the navigation menu. Oracle does not support scripts that APEX did not write, so run it only on the copy.

**6. After the switch**, export the copy into the folder `after` and ask the agent to compare the two.

The suggested templates are based on common names, not on an official Oracle table, so check them before the switch. No tool here sees how a page looks: open the pages yourself.

### Example: test PL/SQL code

The [plsql-tester agent](examples/agents/plsql-tester.md) writes test scripts for PL/SQL code and runs them with SQLcl. How to write them is in the [plsql-tests skill](examples/skills/plsql-tests/SKILL.md), which you can change to your own rules. No test framework is needed, and nothing is installed in the database.

**Use a development database, never production.** Tests run your code, so this is not read-only. The tool rolls back at the end, but it cannot undo a `COMMIT` inside the code you test, or anything that code sends out. Used sequence numbers are gone too.

**1. Save a connection in SQLcl** for an account that may run the code and change the tables it uses, but no more. Save the password too, because the tool cannot ask for it: `conn -save dev_test -savepwd test_user@//devserver:1521/service`

**2. Install the skill, the agent and the tool:**

```powershell
llmc add plsql-tester
```

**3. Add the tool** at the end of the configuration file, with your paths to Python and SQLcl, and your connection as the last part:

```toml
[tools.plsql_test]
description = "Run a PL/SQL test script in the development database and roll back. Returns the RESULT line and every PASS, FAIL and ERROR."
command = ['C:\path\to\python.exe', '%USERPROFILE%\.llmc\tools\plsql_test_tool.py', 'C:\sqlcl\bin\sql.exe', 'dev_test']

[tools.plsql_test.parameters]
file = "Test script, relative to the working folder, such as tests/test_order_api.sql"
```

**4. Start the agent** in the folder with your PL/SQL source files:

```
llmc ask --agent plsql-tester "Write and run tests for order_api.pkb"
```

You approve each script when it is written and again when it runs. The AI cannot choose the connection. The tool accepts only one PL/SQL block per file, and refuses `COMMIT`, `EXECUTE IMMEDIATE` and Oracle packages that reach outside the database. A run is stopped after 120 seconds.

If the source is only in the database and you have set up the `oracle` server above, add `oracle_connect, oracle_run-sql, oracle_run-sqlcl` to the agent's `tools:` line. It can then read the code with `DDL`.

Read the expected values yourself: a model may take them from the code, and then the test repeats the mistake.

#### Test PL/SQL in Code mode

`llmc add plsql-tester` also installs `plsql_check.py`, a [test command for Code mode](#tests-in-code-mode). It compiles your source files in the development database, then runs every `tests/test_*.sql`. So Code mode can correct both compile errors and failed tests by itself. It needs the saved connection from step 1, but not the section from step 3.

Choose **Code**, then **Test command**, and enter this in one line, with your path to SQLcl, your connection, and what to compile:

```
python $HOME\.llmc\tools\plsql_check.py C:\sqlcl\bin\sql.exe dev_test src
```

- **Use a schema of your own, never a shared one.** Compiling replaces the code there for everybody. **Undo** brings back your file, but not the code in the database: run the command again after it, or restore a [safety copy](#safety-copies-of-plsql).
- **It runs without asking, and so does the PL/SQL that the model wrote.** The rollback after each test does not cover a `COMMIT` or `EXECUTE IMMEDIATE` in that code. Give the account only the rights it needs.
- `src` is a folder. Of a folder, files that end with `.pks`, `.pkb`, `.pkg`, `.pck`, `.pls`, `.plb`, `.prc`, `.fnc`, `.trg`, `.tps`, `.tpb` or `.typ` count. You can also name files and patterns, such as `order_api.pks order_api.pkb` or `"packages/*.sql"`. Name only what you work on: all of it is compiled each time.
- Files may hold only `CREATE OR REPLACE` of packages, types, procedures, functions and triggers, each followed by a line with `/`. Anything else, such as `DROP`, `ALTER` or `GRANT`, stops it before it connects. Create tables yourself.
- Save files as UTF-8. If there are no tests yet, the result is a failure, so ask for the tests first.
- Paths with spaces need quotes, and then an `&` in front if the program itself has some: `& "C:\Program Files\Python\python.exe" ...`

#### Safety copies of PL/SQL

Before `plsql_check.py` compiles, it reads the current code from the database and saves what it is about to replace. If it cannot do that, it compiles nothing. The copies are in `~/.llmc/plsql-copies`, one dated folder for each run that replaced something.

**It stops if somebody else changed the code.** It remembers what it left in the database. If a package is different the next time, it saves that version, compiles nothing and says which package it is. Compare the copy with your file and take over what is missing. If the version in the database may be replaced, run your test command once in a terminal with `--accept`, in the project folder:

```powershell
python $HOME\.llmc\tools\plsql_check.py --accept C:\sqlcl\bin\sql.exe dev_test src
```

This compiles nothing. It only says that the next run may replace the code. Do not put `--accept` into the test command itself: no test would ever run.

**To go back,** list the copies, then restore one, or one file of it:

```powershell
python $HOME\.llmc\tools\plsql_check.py --copies dev_test
```

```powershell
python $HOME\.llmc\tools\plsql_check.py --restore C:\sqlcl\bin\sql.exe dev_test 2026-12-31_205012
```

- Restoring saves the current code first, so you can take it back too. It does not change the files of your project.
- **The first time, it cannot know** whether the database has a newer version than your file. It saves the copy, compiles, and prints a `NOTE`. Check that copy.
- It notices only changes since its last run on this computer. Two people who compile into the same schema at the same moment can still overwrite each other.
- Of another schema, it can save only what the account may read. It says so if it finds nothing there.
- Only the source is saved, not grants, synonyms or table data. What the PL/SQL itself changed in tables does not come back.
- The copies are not encrypted, and are never deleted. Delete old folders yourself.

### Example: create tables from a SQL script

The [table-maker agent](examples/agents/table-maker.md) runs a SQL script that creates tables. The `oracle` server above stays read-only: this uses [a small tool](examples/tools/sql_script_tool.py) with a connection of its own. The model only names the file. The tool reads the file itself and runs it as it is, so the model cannot change the SQL.

**1. Ask your DBA for an account that can create tables in its own schema**, in a development database. This is the write permission, and the limit that counts:

```sql
CREATE USER dev_llm IDENTIFIED BY "a-strong-password" DEFAULT TABLESPACE users QUOTA 500M ON users;
GRANT CREATE SESSION, CREATE TABLE TO dev_llm;
```

Add `CREATE SEQUENCE` or `CREATE VIEW` if your scripts need them. Do not grant `CREATE ANY TABLE` or `DBA`.

**2. Save the connection in SQLcl**, with its password: `conn -save dev_llm -savepwd dev_llm@//devserver:1521/service`

**3. Install the agent and the tool:**

```powershell
llmc add table-maker
```

**4. Add the tool** at the end of the configuration file, with your paths to Python and SQLcl, and your connection as the last part:

```toml
[tools.sql_script]
description = "Run a SQL script that creates tables, exactly as it is in the file, in the development database. Returns the RESULT line and the state of every statement."
command = ['C:\path\to\python.exe', '%USERPROFILE%\.llmc\tools\sql_script_tool.py', 'C:\sqlcl\bin\sql.exe', 'dev_llm']
show = "file"

[tools.sql_script.parameters]
file = "SQL script, relative to the working folder, such as sql/create_customers.sql"
```

**5. Start the agent** in the folder with your scripts:

```
llmc ask --agent table-maker "Run sql/create_customers.sql"
```

- **You see the whole script before it runs**, each time. `--allow sql_script` removes that check.
- **It cannot be rolled back.** Oracle commits every statement at once. If one fails, it stops there, and what ran before stays. The report lists what is done, failed and not run.
- Allowed are `CREATE TABLE`, `INDEX`, `SEQUENCE` and `VIEW`, `COMMENT ON`, and `ALTER TABLE ... ADD`. If the script has anything else, such as `DROP`, `INSERT`, `GRANT` or `CREATE OR REPLACE`, nothing runs. For PL/SQL, use [this command](#test-plsql-in-code-mode).
- External tables, database links and `&variables` are refused too.
- Lines for SQLcl, such as `SET` and `PROMPT`, are left out, and the report says so. Save files as UTF-8.
- It is stopped after 120 seconds. Then look in the database which tables exist.

### Example: a database helper

The [database agent](examples/agents/database.md) explains tables, writes queries and finds out why a query is slow. It uses the read-only `oracle` server, and a [skill](examples/skills/database/SKILL.md) with the steps. It cannot change anything: when an index would help, it writes the statement for you or your DBA.

**1. Set up the `oracle` server** as in [Oracle Database, read-only](#oracle-database-read-only). For slow queries, add this line to its `[mcp.oracle]` section:

```toml
plans = true
```

**2. Install the agent and the skill:**

```powershell
llmc add database
```

**3. Edit the first section** of `~/.llmc/skills/database/SKILL.md`: your connection, the schemas, and what a stranger would not know, such as "STATUS 9 means cancelled". This improves the answers more than anything else.

**4. Use it in a chat,** `llmc chat --agent database` or the GUI:

- "Explain SALES.ORDERS and how it connects to customers."
- "How many orders did each region have last month?"
- "Why is the query in report.sql slow?"

- **Check a query before you rely on its numbers.** A model can misread the question or join tables wrongly.
- Plans are estimates. Test a suggestion outside production before you use it.
- A plan of a query on a view needs rights on the tables behind it; otherwise Oracle answers ORA-01039.
- Hints such as `/*+ INDEX(...) */` are removed with the comments, so the plan is the one without them.
- Query results go to your LLM server and, unless [history](#saved-chats-and-prompts) is off, into the saved chat.
- If your server is not called `oracle`, change the tool names in the agent's `tools:` line and in the skill.

### Example: a web browser

The [browser agent](examples/agents/browser.md) opens web pages, reads them and fills in simple forms. It uses the Edge on your computer through [a small Python server](examples/mcp/browser_server.py) and the [pyagentbrowser](https://github.com/peter-gy/pyagentbrowser) package. You do not need Node.js. Check first that your company allows this: the package is still marked alpha, and one person maintains it. It does not work if IT set `mcp_read_only`.

**1. Install the package, and the agent with its server.** Version 0.45.1 is the one tested with `llmc`:

```powershell
python -m pip install pyagentbrowser==0.45.1
llmc add browser
```

If pip reports a certificate error, update pip to 24.2 or later, which uses the Windows certificate store, or add `--cert` with your company's `.pem` file.

**2. Add the server** at the end of the configuration file, with the sites it may use:

```toml
[mcp.web]
command = ["python", '%USERPROFILE%\.llmc\browser\browser_server.py', "--allow", "example.com", "*.corp.example"]
```

`python` must be the one you installed the package with; if in doubt, give its full path, which `python -c "import sys; print(sys.executable)"` prints. `*.corp.example` means `corp.example` and every site below it. Add `"--headless"` to hide the window.

**3. Try it:** `llmc ask --agent browser "Open https://example.com and tell me what the page says"`

- Only the sites after `--allow` can be reached, also by links, redirects and what a page loads itself. If a page looks incomplete, its text names the sites that were left out.
- **Read each approval.** A web page can contain text that tries to mislead the model. The server checks that `element` is the real name of what gets clicked, but a page chooses its own names.
- The browser starts without your sign-ins and forgets everything at the end. Password fields are refused, and card fields if the page marks them as such; questions such as "Delete it?" are answered with Cancel, and downloads are deleted.
- What the pages show goes to your LLM server. Long pages come in parts of 15,000 characters.

#### Take screenshots

Ask for one in the chat: "Open https://example.com and take a screenshot of the whole page." The agent uses `browser_screenshot`, which saves a PNG file in `~/.llmc/screenshots` and shows the picture in the GUI. It works with and without `--headless`. These options go into `command`, after the sites:

| Option | Meaning |
|---|---|
| `"--headless"` | Do not show the browser window |
| `"--every-step"` | Also save a picture after every page opened, click and entry, for example as evidence of a test. These appear only in the folder, not in the chat |
| `"--pictures", 'C:\work\evidence'` | Save them in this folder |

- With `--headless` you cannot sign in, because there is no window. For FlexDeploy, ServiceNow and other sites with a sign-in, leave it out; screenshots work the same.
- Each screenshot asks first. To allow them without asking, add `trust = ["browser_screenshot"]` to `[mcp.web]`.
- The model does not see the pictures, only the text of the page.
- Pictures show whatever is on the page. They are not encrypted and never deleted for you, and those shown in the GUI are also in the saved chat.
- If the agent reports an unknown tool, copy both `browser_server.py` and the agent file again.

#### Limit what it may click

These options go into `command`, after the sites. The server enforces them, so the model cannot get around them by misunderstanding its instructions, and "always allow" does not lift them:

| Option | Meaning |
|---|---|
| `"--read-only"` | Only look: links that lead to an address, tabs, buttons that open a menu, search fields, and buttons such as Next or Refresh |
| `"--may-use", "Reports"` | With `--read-only`: allow these too, by their full name |
| `"--never-use", "Approve", "Reject"` | Refuse every button, link, checkbox and choice in a list whose name contains one of these as whole words. Stronger than `--may-use` |

With either limit, Enter works only in search fields, because it could send a form. With `--never-use`, buttons without a name are refused too.

- The limits apply to the model. You can still click everything in the browser window yourself, for example to sign in.
- They go by the names on the page. A site that changes something when a plain link or address is opened, or under a name you did not list, is not covered. Nor is a value that was already chosen in a form. The permissions of your account remain the real limit.
- `"--never-use", "Submit"` lets the model prepare a form, and you press the button.

### Example: a daily briefing

The [briefing agent](examples/agents/briefing.md) looks through your emails and calendar and writes down what needs you today. [A small script](examples/briefing/briefing.py) runs it at fixed times and tells you when the briefing is ready. **Yes** opens it as a chat in the GUI, where you can ask about it.

**1. Set up Outlook** as in [the example above](#example-read-outlook-emails-and-calendars), with `--calendar`. Then install the agent and its script:

```powershell
llmc add briefing
```

**2. Try it once,** with the Python that has `llmc`:

```powershell
python "$HOME\.llmc\briefing\briefing.py"
```

**3. Run it every workday** at the times you want. This makes a task called `llmc briefing` in the Windows Task Scheduler; `--unschedule` removes it:

```powershell
python "$HOME\.llmc\briefing\briefing.py" --schedule 08:30 13:00
```

- **It reads emails without asking you**, because nobody is there to ask. In return it can use only the five Outlook tools, which cannot send or change anything. An email can still mislead the summary, so check in Outlook before you act on it. Do not add tools to this agent that send, write or open web pages.
- It runs while you are signed in to Windows. A time missed because the computer was off is made up for later.
- If you use an API key, `LLMC_API_KEY` must be a permanent variable of your Windows account, not only set in one window.
- Each briefing is saved as a chat, with the text of the emails it read, and as a text file in `~/.llmc/briefings`. Neither is encrypted. The script deletes both after 14 days, except chats you continued since. If saving chats is off, **Yes** opens the text file.
- The GUI asks before it reads more emails, even though the scheduled briefing does not.
- Teams chats and tickets appear only as far as they reach you by email.

### Example: ServiceNow tickets

The [servicenow agent](examples/agents/servicenow.md) answers questions about tickets and knowledge articles, and creates or updates tickets. It uses the browser server from the example above, and a [skill](examples/skills/servicenow/SKILL.md) with the steps for each task. Check first that your company allows this. If it offers its own access for programs (the ServiceNow REST API), that is more reliable than a browser.

**1. Set up the browser server** as in [the example above](#example-a-web-browser), then install the agent, which also updates the server:

```powershell
llmc add servicenow
```

**2. Write your company's address** in the first section of `~/.llmc/skills/servicenow/SKILL.md`. Notes such as "Laptop problems go to the group Workplace IT" help too.

**3. Allow the sites** in the `[mcp.web]` section: your ServiceNow, and those your sign-in page uses. For Microsoft these are usually:

```toml
command = ["python", '%USERPROFILE%\.llmc\browser\browser_server.py', "--allow", "company.service-now.com", "login.microsoftonline.com", "*.msauth.net", "*.msftauth.net"]
```

Do not use `--headless`, because you sign in yourself in the browser window.

**4. Use it in a chat,** `llmc chat --agent servicenow` or the GUI. `llmc ask` closes the browser after each answer, and with it your sign-in.

- Before it saves anything, the agent shows a summary and asks. This is only an instruction to the model. Your approval of the click on Submit, Update or Order is the protection, so compare the text of each `browser_type` approval with what you want to send.
- It acts as you: tickets and comments carry your name, and it sees what you see.
- The browser is a fresh one. If your company only lets known browsers sign in, this will not work; ask IT for API access instead.

### Example: FlexDeploy builds and deployments

The [flexdeploy agent](examples/agents/flexdeploy.md) answers questions such as "which version is in TEST?" or "why did the last deployment fail?", and submits builds and deployments. It works like the ServiceNow example above: the browser server and a [skill](examples/skills/flexdeploy/SKILL.md). Check first that your company allows this.

**1. Set up the browser server** as in [its example](#example-a-web-browser), then install the agent, which also updates the server:

```powershell
llmc add flexdeploy
```

**2. Edit the first section** of `~/.llmc/skills/flexdeploy/SKILL.md`: the whole address, as your browser shows it when you open FlexDeploy (such as `https://flexdeploy.corp.example:8000/flexdeploy`), and the names of your production environments.

**3. Allow the site** in the `[mcp.web]` section, next to the ones you already have. Give only the name, without `https://` and port. Add the sites of your sign-in page if it is a different one, as for ServiceNow. Do not use `--headless`.

**4. Use it in a chat,** `llmc chat --agent flexdeploy` or the GUI. Start with a question that only looks: "Show the last five executions of project X".

- **It is told to leave production to you,** and also approvals, rollbacks, Force Deploy and scheduled tasks. These are only instructions to the model, so add [limits](#limit-what-it-may-click) that the server enforces. They apply to every site you use with this server:

  ```toml
  command = ["python", '%USERPROFILE%\.llmc\browser\browser_server.py', "--allow", "flexdeploy.corp.example", "--never-use", "Approve", "Thumbs up", "Reject", "Force", "Rollback", "Run Now", "Abort", "Replay", "PROD"]
  ```

  Use the names your FlexDeploy shows. `PROD` stops the model from choosing that environment, but not from submitting a form where it was already chosen. Adding `"Submit"` leaves every build and deployment to you; it also refuses the **Submit Deploy Request** button that opens the form. For questions only, use `"--read-only"`.
- Your approval of each click and the permissions of your FlexDeploy account protect you as well. Do not choose "always allow" for `web_browser_click`, and do not set `trust` for it.
- The approval of the last click only says "Submit". Compare the project, version and environment in the browser window before you say yes.
- It cannot read logs that FlexDeploy only offers as a download. Download the log and attach it to the chat.
- The steps follow the FlexDeploy 9.0 documentation. If your version names things differently, write that under "Notes" in the skill.

### Example: trips on Kayak and Expedia

The [travel agent](examples/agents/travel.md) compares flights, hotels and rental cars on Kayak and Expedia, and prepares a booking on Expedia up to the payment. You enter the travelers and the payment, and book. The steps are in a [skill](examples/skills/travel/SKILL.md).

**Read this first:** the terms of both sites forbid automated tools without their permission ([Kayak](https://www.kayak.com/terms-of-use), [Expedia](https://www.expedia.com/lp/b/terms-of-service)), and Expedia's allow only personal, non-commercial use. They may block the browser or your account. Whether to use this is your decision; for business trips, ask your company's travel team first. The skill was written without trying it on the two sites, for this reason.

**1. Set up the browser server** as in [its example](#example-a-web-browser), then install the agent, which also updates the server:

```powershell
llmc add travel
```

**2. Write your usual airport, currency and preferences** in the first section of `~/.llmc/skills/travel/SKILL.md`.

**3. Allow the sites** in the `[mcp.web]` section, next to the ones you already have, and rule out the buttons that book. Do not use `--headless`:

```toml
command = ["python", '%USERPROFILE%\.llmc\browser\browser_server.py', "--allow", "*.kayak.com", "*.r9cdn.net", "*.expedia.com", "*.travel-assets.com", "--never-use", "Complete Booking", "Book Now", "Pay Now", "Place Order", "Confirm Booking"]
```

**4. Use it in a chat,** `llmc chat --agent travel` or the GUI: "Find a return flight from Boston to Denver, March 9 to 12, 2027, one adult, at most one stop."

- **The last click is yours.** The agent is told never to book, and `--never-use` enforces it for the names you list. If the site names its button differently, add that name. Do not set `trust` for `web_browser_click`.
- If a robot check appears, the agent stops. Solve it yourself or search in your own browser; the skill does not try to get around it.
- The payment page may need sites that are not allowed, and then looks incomplete. Book in your own browser instead, with the summary from the chat.
- Kayak sells nothing itself. For an offer there, the agent gives you the seller and the details.
- Do not write card or passport numbers in the chat. They would go to your LLM server and into the saved chat.
- Prices change quickly. Only the total on the payment page counts.

### Example: compile your PDR

The [pdr agent](examples/agents/pdr.md) helps you write your own performance and development review. It collects evidence from your notes and files, matches it to your goals, asks about the gaps and writes a draft. The steps, the layout and the rules for writing are in a [skill](examples/skills/pdr/SKILL.md). Check first that your company allows this: what it reads goes to your LLM server and into the saved chat.

**1. Install it:**

```powershell
llmc add pdr
```

**2. Collect your files in one folder:** your goals, your notes, last year's PDR and your company's form, as Word, Excel, PDF or text. Name the folder in `~/.llmc/agents/pdr.md`, below `description:`, such as `folder: C:\work\pdr`.

**3. Edit the first section** of `~/.llmc/skills/pdr/SKILL.md`: your role, the review period, and the headings, length limits and rating scale of your company.

**4. Use it in a chat,** `llmc chat --agent pdr` or the GUI: "Compile my PDR for 2026." It shows a table of evidence first, then asks up to five questions. After you agree with the draft, it can save it as a Word file.

- **Check every sentence before you submit it.** What the agent does not know should say TO FILL IN, but a model can still misread a note or overstate a result.
- It does not choose a rating. It lists the facts for each level, and you decide.
- **Use it during the year too:** "Note for my PDR: I finished the import, it now takes 20 minutes instead of 3 hours" adds a line to `pdr-notes.md`. These notes improve the next PDR more than anything else.
- To let it look in your emails, set up [Outlook](#example-read-outlook-emails-and-calendars) and add `outlook_search, outlook_read` to the agent's `tools:` line. For your commits, add `git_log` in the same way.

### Example: prepare a release

The [release agent](examples/agents/release.md) collects the changes since the last release from Git, checks the build in FlexDeploy, and drafts the release notes and the text of the ServiceNow change. It only looks and writes drafts. The steps and the layout of both texts are in a [skill](examples/skills/release/SKILL.md).

**1. Set up** [Git](#example-local-git-repositories) and [FlexDeploy](#example-flexdeploy-builds-and-deployments) as in their examples, then install the agent, which also updates the server:

```powershell
llmc add release
```

**2. Edit the first section** of `~/.llmc/skills/release/SKILL.md`: how your team marks releases, what your ticket numbers look like, and your usual steps to deploy and go back.

**3. Use it in a chat,** `llmc chat --agent release` or the GUI: "Prepare release v1.5.0 of app, since v1.4.0. The FlexDeploy project is APP."

- **Check the drafts.** What the agent does not know should say TO FILL IN, but a model can still misread a commit or a page. The risk is only a suggestion.
- It has no Git tools that commit or push. In FlexDeploy it is told to only look; to enforce that, use the [limits of the browser server](#limit-what-it-may-click).
- It saves the drafts only when you ask, in the folder where you started `llmc`, and asks before it writes. To enter the change in ServiceNow, copy the text, or attach the file in a chat with the servicenow agent.
- Without FlexDeploy, remove the `web_browser_...` tools from the agent's `tools:` line.

### Example: local Git repositories

The [git agent](examples/agents/git.md) explains changes and history, writes commit messages, commits, makes or switches branches, and fetches, pulls and pushes. It uses [a small Python server](examples/mcp/git_server.py) and the Git on your computer; there is nothing to install with pip. It does not work if IT set `mcp_read_only`.

**1. Install the server and the agent:**

```powershell
llmc add git
```

**2. Add the server** at the end of the configuration file, with your repositories:

```toml
[mcp.git]
command = ["python", '%USERPROFILE%\.llmc\git\git_server.py', "--repo", 'C:\work\app', 'C:\work\projects']
trust = ["status", "diff", "log", "show", "branches"]
```

Each folder after `--repo` is a repository, or a folder with repositories directly in it. The tools in `trust` only look, so they do not ask. Everything else needs your approval: commits, branch changes, fetch, pull and push.

**3. Try it:** `llmc ask --agent git "What did I change, and what would be a good commit message?"`

- A commit takes exactly the files you see in the approval, as they are at that moment, and nothing else you staged.
- A push sends only the current branch, to the branch of the same name, and never by force. A pull is refused if it needs a merge. Both use only the remotes your repository already has, and your own Git sign-in.
- There are no tools to merge, rebase, reset or delete. Do that yourself. To leave out pushing as well, remove `git_push` from the agent's `tools:` line.
- If Git reports a certificate error at work, `git config --global http.sslBackend schannel` makes it use the Windows certificate store.
- Files that may hold secrets, such as `.env` or `*.key`, are not shown, committed or pushed. Passwords inside other files are not recognized.
- Changes and history go to your LLM server. A commit runs the hooks of the repository, so list only repositories you trust.

### Example: read Outlook emails and calendars

The [outlook agent](examples/agents/outlook.md) finds, reads and summarizes your emails and meetings. It cannot send, answer, accept, delete, move or mark anything; [another agent](#let-it-write-drafts) can write drafts. It uses [a small Python server](examples/mcp/outlook_server.py) and the classic Outlook for Windows, with the account that is already signed in; there is nothing to install with pip. **Check first that your company allows this**: what the agent reads goes to your LLM server. It does not work with the new Outlook, or if IT set `mcp_read_only`.

**1. Install the server and the agent:**

```powershell
llmc add outlook
```

**2. Add the server** at the end of the configuration file, with the folders and calendars it may read:

```toml
[mcp.outlook]
command = ["python", '%USERPROFILE%\.llmc\outlook\outlook_server.py', "--folder", "Inbox", "Sent Items", "--calendar", "Calendar"]
trust = ["folders", "search", "calendar"]
```

`Inbox`, `Sent Items` and `Calendar` work in every language. Leave out `"--calendar", "Calendar"` for emails only. `python "$HOME\.llmc\outlook\outlook_server.py" --list` prints the names of the others, such as `ann@corp.example/Inbox/Projects` or a shared mailbox and its calendar. A folder does not include the ones below it.

**3. Try it:** `llmc ask --agent outlook "What unread emails did I get today, and which need an answer?"` or `"What meetings do I have tomorrow, and when am I free?"`

- With `trust` as above, senders, subjects, dates, and the places and organizers of meetings go to the model without asking. Reading an email or the details of a meeting asks each time and shows its subject. Remove the `trust` line to be asked for those too.
- Encrypted or protected emails are not read. Of private appointments, the agent sees only the time. Of attachments, the agent sees only the names.
- Anyone can send you an email, also with text that tries to mislead the model. So do not add `read` or `read_event` to `trust`, and be careful with giving this agent tools that change or send something.
- Chats are saved with the emails the agent read, unless you turn [history](#saved-chats-and-prompts) off.

#### Let it write drafts

The [outlook-writer agent](examples/agents/outlook-writer.md) can also save new emails and answers in your Drafts folder. It cannot send them: you open the draft in Outlook, check it and click **Send** yourself. The other Outlook agents stay read-only.

1. Install the agent. This also updates the server:

   ```powershell
   llmc add outlook-writer
   ```

2. Give the permission: add `"--drafts"` at the end of `command` in the `[mcp.outlook]` section, and restart `llmc`.

3. Try it: `llmc chat --agent outlook-writer`, then "Draft an answer to the last email from Ann: Thursday works for me."

- `llmc` asks before it saves each draft, and shows the recipients and the text. Do not add `draft` or `draft_reply` to `trust`: an email you received could mislead the model about whom to write to or what to say.
- Check the recipients again before you send, above all if you asked for an answer to everybody.
- It cannot change or delete a draft. A correction makes a second one; delete the first in Outlook.
- Drafts have no attachments, and new emails have no signature.

#### Let it send those drafts

The [outlook-sender agent](examples/agents/outlook-sender.md) does the same as outlook-writer, and can then send the draft. Install it with `llmc add outlook-sender`, and add `"--drafts", "--send"` at the end of `command`. Update `llmc` too: older versions would offer "always allow" for sending. Check first that your company allows this.

- **Every email needs your yes in `llmc`**, which shows the real addresses and the subject. `trust`, `--allow` and "always allow" do not work for sending. The text was shown when you approved the draft.
- It can only send drafts it saved itself since `llmc` was started, not your other drafts, and no meeting invitations.
- If you changed the recipients or the subject in Outlook, it does not send. Changes to the text are sent as they are.
- Outlook must be open. A sent email cannot be taken back.

#### Let it book your calendar

The [outlook-calendar agent](examples/agents/outlook-calendar.md) can look at your calendar and add entries to it. Install it with `llmc add outlook-calendar`, add `"--book"` at the end of `command` in the `[mcp.outlook]` section, and restart `llmc`. You can use it together with `"--drafts"`. Then try `llmc chat --agent outlook-calendar` and "Book 30 minutes on Thursday at 14:00 to prepare the budget."

- Entries go into the first calendar after `--calendar`. `llmc` asks before each one and shows the day, the time and who is invited. Do not add `book` to `trust`.
- **Invitations are not sent.** A meeting with other people is saved in your calendar only. Open it in Outlook, check it and click **Send**.
- If the time overlaps with something else, nothing is booked until you agree.
- It sees when you are free, not when others are; use the Scheduling Assistant in Outlook for that. It cannot book repeating meetings, add a Teams link, or change or delete entries.

### Run an agent at fixed times

`llmc schedule` has an agent work while you do something else, and tells you when the answer is there. This works on Windows, with its Task Scheduler. For example, with the [documents agent](#search-a-folder-of-documents):

```powershell
llmc schedule add contracts --agent documents --at 08:30 --days mon --task "Which contracts end in the next 60 days?"
llmc schedule run contracts
```

The second line tries it at once. Do this once for each schedule, because it also shows which tools were refused.

**In the GUI,** choose **Schedules** at the bottom left. There you can add, change, try, pause and remove schedules, tick the tools an agent may use, and open the answers. These are the same schedules as in the terminal. A new one works in the folder where you started the GUI. If you started it with options for the connection, such as `--base-url`, it cannot add or change schedules, because they take the connection from the configuration file. Closing `llmc` stops a run you started with **Try now**, but not the runs that Windows starts.

```
llmc schedule                    # list them, with the last result
llmc schedule show contracts     # the task and all runs of the last 14 days
llmc schedule pause contracts    # and later: llmc schedule resume contracts
llmc schedule remove contracts
```

- `--at 08:30 13:00` takes several times. `--days` takes `workdays`, `daily` or a list such as `mon,thu`. To change a schedule, add it again with `--replace`.
- **Nobody is there to approve anything**, so the agent can use only tools that never ask, and those you name with `--allow`, such as `--allow save_document`. `llmc schedule add` lists both kinds. Before you allow a tool, remember that a document, email or web page the agent reads can mislead it. Tools that need your yes every time, such as sending an email, cannot be scheduled.
- **When it is done**, a message asks whether to open the answer. **Yes** opens it as a chat, where you can go on asking. With `--notify needed` there is a message only if the agent has something to report, which suits checks that run often. `--notify never` only saves the chat. A failure is always shown.
- It runs in the folder where you added it, or in the `folder:` of the agent, while you are signed in to Windows. A time missed because the computer was off is made up for later. A run may take 30 minutes.
- `LLMC_API_KEY` must be a permanent variable of your Windows account. `llmc schedule add` warns you if it is not.
- Answers are deleted after 14 days, except chats you continued since. With `history = false`, schedules are not possible.
- The [daily briefing](#example-a-daily-briefing) has its own script and does not need this.

### Test an agent

Save questions whose answers you know, and `llmc test` tells you whether an agent still gets them right. Run it after you change an agent or a skill, update `llmc`, or get a new model.

```
llmc test documents --init     # makes ~/.llmc/tests/documents.toml with an example
llmc test documents            # asks the questions and checks the answers
```

Fill in the file, with one block for each question:

```toml
[[test]]
name = "notice period"
ask = "What is the notice period in the Acme contract?"
contains = ["acme", ["90 days", "three months"]]
uses = ["search_documents"]

[[test]]
name = "open orders"
ask = "How many orders are open?"
contains = ["42"]
never_uses = ["write_file"]
```

| Setting | The test passes only if |
|---|---|
| `contains` | all of these are in the answer; in inner brackets, one of them is enough |
| `lacks` | none of these is in the answer |
| `uses` | the agent used all of these tools, and they worked. After a colon you can add a text that the call must contain, such as `"search_documents: acme"` |
| `never_uses` | the agent did not even try to use any of these tools |

Capital letters, spacing and bold text make no difference. A number must be a whole one: `42` is not found in `1,042`. If the answer may be written in several ways, list them in inner brackets, such as `["1,042", "1042"]`. `llmc tools` shows the names of the tools.

```
llmc test                      # list all tests with their last result
llmc test --all                # test every agent that has tests
llmc test documents --only notice --times 3
llmc test documents -m NEW-MODEL --show
```

- It shows why a test failed, with the answer and the tools used, and marks what was better or worse last time. It also says if the model, or the agent's instructions or tools, changed since then.
- A model does not always answer the same. `--times 3` asks each question three times, and every answer must pass.
- **The tools really run**, so ask questions that only look something up. Nobody is asked for approval: tools that need it are refused, unless you name them with `--allow`. Tools that need your yes every time are always refused.
- It checks words, not meaning. "Not 90 days" also contains "90 days", so read the answers once with `--show` when you write a test.
- **In the GUI,** choose **Agents**, then **Tests** at an agent. There you can write, change, run and remove tests; it is the same file. **Save as test** under a question in a chat makes a test from it: select the words of the answer that matter. The agent uses the model chosen in the GUI, unless it has its own, and shares servers such as the database and the browser with your open chat, so a test can change what is connected or open there. A change made there rewrites only that one question, without the comments inside it.
- The answers are not saved, only which tests passed. Tool calls and tokens are recorded as usual.
- The exit code is 0 if everything passed and 1 if not. A project can have tests in `.llmc/tests/`; your own file for the same agent wins.

### Find out what a skill adds

`llmc eval` does the same tasks with a skill and without it, has a model check both results, and shows the difference. So you know whether a skill is worth it, and whether your last change made it better. The files have the format described on [agentskills.io](https://agentskills.io/skill-creation/evaluating-skills).

```
llmc eval release-notes --init       # makes evals/evals.json in the folder of the skill
llmc eval release-notes              # with the skill, compared with no skill
llmc eval release-notes --previous   # compared with the skill before you changed it
llmc eval                            # list the skills with evals and their last result
```

Fill in the file, starting with two or three tasks as you would really ask them:

```json
{
  "skill_name": "release-notes",
  "evals": [
    {
      "id": "april",
      "prompt": "Write the release notes for version 2.4 from commits.txt",
      "expected_output": "Short release notes for customers, grouped by kind of change",
      "files": ["evals/files/commits.txt"],
      "assertions": [
        "Every change is under Added, Changed or Fixed",
        "The commit 'update build server' is not mentioned",
        "No line is longer than one sentence"
      ]
    }
  ]
}
```

`files` are in the folder of the skill. Each run gets its own copies, in a new temporary folder. Without `assertions`, the result is checked against `expected_output`.

```
               with    without   difference
passed          83%        33%   +50 points
seconds        45.0       32.0        +13.0
tokens        3,800      2,100       +1,700
```

- **A model does the checking**, and it can be wrong. It must quote what it decided on; if the quote is not in the result, `llmc` says so. Read its reasons when you write new assertions. `--grader MODEL` lets another, ideally stronger, model do it. It is not told which result was made with the skill.
- **Write assertions that can be decided**, such as "the file has a total row", not "the answer is good". `llmc` lists those that always pass on both sides, because they do not show what the skill adds, and those that never pass.
- **One run can be luck.** `--times 3` does each task three times on each side. Each run is one task plus the grading, so 3 tasks take 18 of them.
- **`--find`** does not tell the model to use the skill, and shows whether it loads it by itself. If not, improve the `description`.
- **`--previous`** needs an earlier result: `llmc` keeps a copy of the skill each time. So run it once before you change something.
- **`--agent NAME`** has an agent do the tasks, with its own tools and servers. Without it, the model has the built-in tools and your own, but no MCP servers.
- **Tools really run.** Files can be written without asking, but only in the temporary folder. Anything else that needs approval is refused, unless you name it with `--allow`. A skill that needs a database or a web site works on the real one. Agents cannot hand work to others here.
- **Results** are in `~/.llmc/skill-evals/SKILL/iteration-N/`: the answers and files, `grading.json`, `timing.json` and `benchmark.json`. Delete old ones when you like. If saving chats is off, only the numbers and the copy of the skill are kept.
- The exit code is 1 if the skill did worse than what it was compared with, and 0 otherwise.
- **In the GUI,** choose **Manage skills**, then **Evaluate** at a skill. There you can write, change and remove tasks, add files for them, and run them; it is the same file. You see each result with the reasons, and the comparison below the tasks. The model, and its temperature, are those of the GUI. A change made there rewrites the file, but keeps settings that `llmc` does not know.

The skill `plsql-tests` comes with two evals to try, which need no database: `llmc add plsql-tester`, then `llmc eval plsql-tests`.

### Handing work to other agents

With tools on, the model can give a task to one of your agents with the `run_agent` tool and gets back only the answer. The `description` tells it which agent to choose, so make it specific. This keeps long file contents out of the main conversation, and lets you mix models.

A named agent can do this only if it lists the tool:

```
---
description: Plans a change, then has it made and reviewed
tools: read_file, list_files, run_agent
---
Give the change to fixer, then have reviewer check it. Report both results.
```

- The other agent sees only the task, not your conversation. It uses its own tools, and its own model if it has one.
- That means it may have tools the calling agent does not. Its changes and commands still need your approval, and the prompt names the agent. "Always allow" for one agent does not cover another; `--allow` covers all of them.
- Agents work one after another, and an agent that was given work cannot pass it on.
- IT can turn this off with `disabled_tools = ["run_agent"]`.

## Certificates

```
llmc doctor --base-url https://llm.corp.example/v1 --ca corp-root.pem --cert me.pem --key me.key
```

| Setting (`[tls]`) | Flag | Meaning |
|---|---|---|
| `ca_bundle` | `--ca` | Extra CA to trust (PEM or DER) |
| `ca_only` | `--ca-only` | Trust only that CA, not the system store |
| `client_cert` | `--cert` | Client certificate: PEM, or `.pfx`/`.p12` |
| `client_key` | `--key` | Private key, if it is not in the PEM certificate file |
| `strict_x509` | | Also enforce strict RFC 5280 checks, which many internal CAs fail |

- On Windows, CAs in the Windows certificate store (for example, deployed by Group Policy) are trusted already. On macOS, Python may not read the keychain, so set `ca_bundle`.
- Encrypted keys: set `LLMC_KEY_PASSWORD`, or type the password when asked.
- Client certificates must be files. Keys held only in the Windows certificate store, a smart card or a TPM are not supported.
- Revocation (CRL/OCSP) is not checked.

## Configure

`llmc config init` creates a commented file at `~/.llmc/config.toml`. `llmc config show` prints the result of all layers:

managed file < user file < profile < environment < flags

Environment variables: `LLMC_BASE_URL`, `LLMC_MODEL`, `LLMC_API_KEY`, `LLMC_API_KEY_HEADER`, `LLMC_CA_BUNDLE`, `LLMC_CLIENT_CERT`, `LLMC_CLIENT_KEY`, `LLMC_KEY_PASSWORD`, `LLMC_PROFILE`, `LLMC_CONFIG`.

### Set up a colleague's computer

If your `llmc` works, make a file with your server settings, so that others do not have to find them out:

```
llmc setup --make                      # only the settings
llmc setup --make database outlook     # with these agents and skills, ready-made or your own
```

It writes `llmc-setup.zip`. Your colleague [installs `llmc`](#install), then runs:

```
llmc setup llmc-setup.zip
```

This shows what is in the file, asks for what is personal (the API key, and the path of a client certificate if the server wants one), and tries the connection. Settings are saved only if it works or your colleague wants them anyway. Then it installs the agents and helps to set up the connections they need.

| In the file | Not in the file |
|---|---|
| Server, models, header of the API key, speech server, context size, timeouts | API keys, passwords, client certificates and their paths |
| The certificate of your company's CA, if you set `ca_bundle` | Your instructions (`system`), test commands, own Python tools |
| The agents and skills you name, as in [Share agents and skills](#share-agents-and-skills) | Your MCP connections, such as the path to SQLcl or your folders |
| Names to suggest: your websites and Oracle connections, if the agents use them | Your limits for the browser, such as `--never-use` |

- **Look at what it prints before you give the file away.** It shows the address of your server and warns about entries in your skills that look private.
- **Connections:** for each one that the agents need, `llmc setup` asks for the websites, Git folders, Outlook folders, or the path of SQLcl and the connection name. It starts the connection once, shows the lines it would add, and saves them only if your colleague agrees. Oracle is always set up read-only, and sending emails cannot be turned on here.
- For Oracle, save the connection in SQLcl first, as in [Oracle Database, read-only](#oracle-database-read-only). `llmc setup` checks that SQLcl starts and lists that name, but it does not log in to the database.
- Something missing? Skip it, and run the same command again later. It asks only for what is not set up yet.
- **An existing configuration stays.** What would change is shown first, the old file is kept in `config-backups`, and your colleague's other settings are not touched. If the server is another one, settings of the old server such as `context` are taken out.
- **Use only a file from somebody you trust.** It decides where your questions, files and API key go, and which CA `llmc` trusts for that. Compare the SHA-256 value of the CA with the one from your IT if you are not sure. The file cannot allow plain http, add programs to the configuration, or choose which environment variable is sent as the key.
- On Windows, it can store the API key as an environment variable of the user's account. Programs that the user starts can read it there, as with any such variable.
- For many computers, IT can use the [managed file](#for-it) instead.

### API key

Put the key in the `LLMC_API_KEY` environment variable. It is sent as `Authorization: Bearer KEY`. If the server answers 401 although the key is set, it may expect another header: try `--api-key-header` with `api_key`, `api-key` or `x-api-key`, then keep the one that works with `api_key_header = "api-key"` in the configuration file. Other headers carry the key alone, without `Bearer`.

### For IT

Deploy defaults for everyone in `C:\ProgramData\llmc\config.toml` (Windows) or `/etc/llmc/config.toml`:

```toml
base_url = "https://llm.corp.example/v1"

[tls]
ca_bundle = 'C:\ProgramData\llmc\corp-root.pem'

[policy]
allowed_hosts = ["llm.corp.example", "127.0.0.1"]
disabled_tools = ["run_command"]
mcp = "managed"        # only MCP servers from this file; "off" for none
mcp_read_only = true   # force read_only on every MCP server
history = false        # never save chats, and record no activity
activity = true        # record tool calls in each user's folder anyway; false: never
```

Make that folder writable by administrators only; Windows does not do this by default. Tools defined in this file replace user tools of the same name. `[policy]` prevents mistakes, but a determined user can bypass any client-side check, so enforce access on the network too.

## Security behaviour

- Certificate and host name checks cannot be turned off. The minimum is TLS 1.2.
- Plain `http://` is refused except to this computer, unless `allow_plain_http = true`.
- Redirects and proxy variables are ignored: prompts go only to the configured host, and recordings to the one in `audio_base_url` if you set it.
- API keys are read from the environment only. Chats are saved unencrypted in your own user folder, unless you or IT turn this off.
- Commands and custom tools do not get the API key or key password variables.
- A `.pfx` key is briefly written to a temporary file, encrypted with a random one-time passphrase, because Python can only load keys from files.

## Exit codes

0 success, 1 other error, 2 usage or configuration, 3 TLS, 4 connection, 5 authentication, 6 the answer is not the JSON that was asked for, 130 interrupted.

## Test

```
pip install -e ".[dev]"
pytest
```
