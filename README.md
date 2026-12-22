# llmc

A command-line client for local and self-hosted LLMs, for networks that use a private CA or client certificates.

It works with servers that offer the OpenAI-compatible API, such as Ollama, vLLM, LM Studio and llama.cpp. The core has no third-party dependencies.

## Install

Needs Python 3.11 or later. From this folder:

```
pip install .
pip install ".[pfx]"    # also read .pfx / .p12 client certificates
```

## Use

```
llmc doctor                                   # check config, certificates, connection
llmc models
llmc ask "Explain mutual TLS in two sentences"
llmc ask "Review this" -f app.py
git diff | llmc ask "Write a commit message"
llmc chat
llmc chat --tools                             # let the model read files, edit, run commands
llmc ask "Bob" --skill greet                  # use a skill
llmc ask "Review app.py" --agent reviewer      # use a named agent
llmc gui                                      # graphical interface in your browser
```

With no configuration it talks to Ollama at `http://127.0.0.1:11434/v1`. If the server has one model, it is used; otherwise pass `-m`.

## Graphical interface

`llmc gui` opens a chat page in your browser. It has the same features as the command line: model choice, tools with approval buttons, skills, text file attachments and the connection check. It takes the same options, such as `--profile`, `--cert` and `--tools`.

- Tools work in the folder you start it in.
- It holds one conversation, kept in memory only. Reloading the page keeps it, unless a reply is being written: that reply is stopped. Quitting with Ctrl+C in the terminal ends it.
- Certificates and the server address are shown but not edited here. Change them in the configuration file and restart.
- The page is served by `llmc` on `127.0.0.1` only and loads nothing from the internet. The address contains a random key, new at every start, that gives access to the conversation and tools, so do not share it.
- `--no-browser` prints the address without opening it. `--port` sets a fixed port.

## Tools

Tools are off unless you pass `--tools` or set `use_tools = true`. They work in the folder you start `llmc` in. The model must support tool calling.

| Tool | Asks first? |
|---|---|
| `read_file` | Only for likely secrets, such as `.env` and key files |
| `list_files`, `search_files`, `load_skill`, `run_agent` | No |
| `write_file`, `edit_file` | Yes, and shows the change |
| `run_command` (PowerShell on Windows, `sh` elsewhere) | Yes, every time |
| Your own tools | Yes, unless `ask = false` |

- When nobody can answer, for example in a script or with piped input, those actions are denied. `--allow write_file` lets one tool run without asking.
- File tools cannot leave the working folder. **An approved command can**: it runs with your full rights, so read it first. `--allow run_command` removes that check completely.
- The model can be misled by text inside files it reads. The approval prompt is your protection against that.
- Tool definitions and file contents use up context. If a local model forgets things or ignores tools, raise its context length (in Ollama, `num_ctx`).
- MCP servers are not supported.

Add your own tools in the configuration file. The program gets the arguments as JSON on its standard input and prints its result:

```toml
[tools.lookup_ticket]
description = "Get the status of a support ticket"
command = ["python", 'C:\tools\ticket.py']
ask = false    # only for tools that change nothing

[tools.lookup_ticket.parameters]
id = "Ticket number, such as ABC-123"
```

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

Two ready-made agents are in [examples/agents](examples/agents): `reviewer` finds bugs and only reads, and `fixer` makes small changes. To install them for yourself, run this in PowerShell from the repo folder. It replaces files of the same name:

```powershell
New-Item -ItemType Directory -Force $HOME\.llmc\agents | Out-Null; Copy-Item examples\agents\*.md $HOME\.llmc\agents
```

- An agent can use only the tools it lists, and turns them on without `--tools`. Without a `tools` line it can only read. An empty `tools:` means none.
- Tools that change or run something still ask for approval, and tools disabled by IT stay disabled. An agent file cannot change that.
- `-m` wins over the agent's model, which wins over the configuration file.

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
```

Make that folder writable by administrators only; Windows does not do this by default. Tools defined in this file replace user tools of the same name. `[policy]` prevents mistakes, but a determined user can bypass any client-side check, so enforce access on the network too.

## Security behaviour

- Certificate and host name checks cannot be turned off. The minimum is TLS 1.2.
- Plain `http://` is refused except to this computer, unless `allow_plain_http = true`.
- Redirects and proxy variables are ignored: prompts go only to the configured host.
- API keys are read from the environment only. Prompts and replies are not saved or logged by llmc.
- Commands and custom tools do not get the API key or key password variables.
- A `.pfx` key is briefly written to a temporary file, encrypted with a random one-time passphrase, because Python can only load keys from files.

## Exit codes

0 success, 1 other error, 2 usage or configuration, 3 TLS, 4 connection, 5 authentication, 130 interrupted.

## Test

```
pip install -e ".[dev]"
pytest
```
