# Prompt templates

Ready-made prompts for the features of `llmc`. Each one is a small text file. Replace the parts in `[CAPITALS]`, and delete what you do not need.

## Use them

**Put them into your saved prompts** with one command. Use it again after you update `llmc`:

```powershell
llmc prompts update
```

To take only some, name them. `*` stands for any text:

```powershell
llmc prompts update "db-*" "git-*" chat-explain
```

- **Your changes stay.** If you changed a template, a new version is combined with your text. If both changed the same lines, or you have your own prompt with that name, yours stays and the command says so. `--replace` takes the template and keeps your text as a `.old` file.
- A template you deleted does not come back, unless you name it in full.
- The files go to `~/.llmc/prompts`, or to `prompts` next to the file in `LLMC_CONFIG`.

Then:

- **In the GUI,** reload the page. The prompts are under **Saved prompts** on the left. Choose the mode or agent from the table, then click the prompt: it appears in the message box, where you fill it in.
- **In the terminal,** templates with gaps are awkward, because `/prompt NAME` sends the text at once. Open the file, fill it in and paste it.

## What makes a prompt work

- **Say what the result should look like**, such as a table with named columns.
- **Give the exact names** of files, tables, versions and people. A model guesses what you leave out.
- **Say what it must not do.** This is only a request. The approvals and the limits in `config.toml` are the protection.
- **One task for each message.** Small models lose track of long lists.
- **Put rules you repeat** into `LLMC.md`, a skill or an agent, not into every prompt.

## Everyday work

Nothing to set up.

| Template | Mode or agent | For |
|---|---|---|
| [chat-explain](chat-explain.md) | Chat | Explain a subject |
| [chat-write-email](chat-write-email.md) | Chat | Write an email from notes |
| [chat-improve-text](chat-improve-text.md) | Chat | Correct and shorten a text |
| [chat-compare](chat-compare.md) | Chat | Compare options |

## Attached files

Attach the file first. PDF files need `pypdf`.

| Template | Mode or agent | For |
|---|---|---|
| [file-summarize](file-summarize.md) | Chat, with a file | Summarize a document |
| [file-compare-versions](file-compare-versions.md) | Chat, with two files | Compare two versions |
| [file-check-gaps](file-check-gaps.md) | Chat, with two files | Find requirements without a test |
| [file-to-table](file-to-table.md) | Chat, with a file | Turn a text into a table for Excel |

## Pictures, recordings and meetings

Needs a picture model or a speech model on your server.

| Template | Mode or agent | For |
|---|---|---|
| [picture](picture.md) | **Make a picture** | Describe a picture |
| [meeting-about](meeting-about.md) | **Write meeting notes** | Tell the model about the meeting |
| [meeting-follow-up](meeting-follow-up.md) | Chat, after the notes | Write the email after a meeting |

## Agent mode

Choose **Agent** above the message box.

| Template | Mode or agent | For |
|---|---|---|
| [agent-with-checklist](agent-with-checklist.md) | Agent | Do a task with several steps |
| [agent-find-in-files](agent-find-in-files.md) | Agent | Find something in a folder |
| [agent-continue-differently](agent-continue-differently.md) | Agent or Code, after a pause | Correct the course instead of Continue |
| [agent-hand-over](agent-hand-over.md) | Agent | Use two agents one after the other |

## Code mode

Choose **Code**, and **Change folder** to your project.

| Template | Mode or agent | For |
|---|---|---|
| [code-change](code-change.md) | Code | Change a program |
| [code-fix-bug](code-fix-bug.md) | Code | Find and fix a bug |
| [code-explain](code-explain.md) | Code | Understand a project |
| [code-write-notes](code-write-notes.md) | Code | Write the project notes |
| [code-plsql-package](code-plsql-package.md) | Code, with a PL/SQL test command | Write or change a PL/SQL package |

## Review and fix

`llmc add reviewer`, `llmc add fixer`

| Template | Mode or agent | For |
|---|---|---|
| [review-code](review-code.md) | `reviewer` | Review code |
| [fix-finding](fix-finding.md) | `fixer` | Fix one finding |

## Oracle database

`llmc add database`, and the read-only `oracle` server

| Template | Mode or agent | For |
|---|---|---|
| [db-explain-table](db-explain-table.md) | `database` | Explain a table |
| [db-find-table](db-find-table.md) | `database` | Find where data is stored |
| [db-question](db-question.md) | `database` | Answer a question with a query |
| [db-slow-query](db-slow-query.md) | `database` | Find out why a query is slow |
| [db-check-data](db-check-data.md) | `database` | Look for bad data |
| [db-to-excel](db-to-excel.md) | `database` | Save a result as Excel |

## PL/SQL tests and new tables

`llmc add plsql-tester`, `llmc add table-maker`. Use a development database only.

| Template | Mode or agent | For |
|---|---|---|
| [plsql-test](plsql-test.md) | `plsql-tester` | Write and run tests |
| [tables-from-script](tables-from-script.md) | `table-maker` | Create tables from a script |
| [tables-write-script](tables-write-script.md) | Code | Write the script for new tables |

## Oracle APEX

`llmc add apex`, `llmc add apex-theme`. `apex` needs APEX 26.1 or later.

| Template | Mode or agent | For |
|---|---|---|
| [apex-change-page](apex-change-page.md) | `apex` | Change a page |
| [apex-theme-audit](apex-theme-audit.md) | `apex-theme` | Plan the move to Universal Theme |
| [apex-theme-menu](apex-theme-menu.md) | `apex-theme` | Make a menu from old tabs |
| [apex-theme-compare](apex-theme-compare.md) | `apex-theme` | Compare before and after |

## Documents

`llmc add documents`, with a `folder:` line

| Template | Mode or agent | For |
|---|---|---|
| [docs-question](docs-question.md) | `documents` | Ask your documents |
| [docs-overview](docs-overview.md) | `documents` | Compare several documents |

## Your PDR

`llmc add pdr`, with a `folder:` line for your notes

| Template | Mode or agent | For |
|---|---|---|
| [pdr-compile](pdr-compile.md) | `pdr` | Compile your performance and development review |
| [pdr-note](pdr-note.md) | `pdr` | Note an achievement during the year |

## Outlook

`llmc add outlook`, `outlook-writer`, `outlook-calendar`, `outlook-sender`

| Template | Mode or agent | For |
|---|---|---|
| [mail-today](mail-today.md) | `outlook` | See which emails need you |
| [mail-find](mail-find.md) | `outlook` | Find what was agreed |
| [mail-draft-reply](mail-draft-reply.md) | `outlook-writer` | Draft an answer |
| [calendar-free-time](calendar-free-time.md) | `outlook` | Find free time |
| [calendar-book](calendar-book.md) | `outlook-calendar` | Book an appointment |
| [mail-send](mail-send.md) | `outlook-sender` | Draft an email, then send it |
| [briefing-now](briefing-now.md) | `briefing` | Get a briefing now |

## Git and releases

`llmc add git`, `llmc add release`

| Template | Mode or agent | For |
|---|---|---|
| [git-commit](git-commit.md) | `git` | Commit your changes |
| [git-history](git-history.md) | `git` | Find out when something changed |
| [release-prepare](release-prepare.md) | `release` | Prepare a release |

## Web browser, ServiceNow, FlexDeploy, travel

`llmc add browser`, `servicenow`, `flexdeploy`, `travel`. The sites must be in `--allow`.

| Template | Mode or agent | For |
|---|---|---|
| [web-read-page](web-read-page.md) | `browser` | Read a web page |
| [web-screenshot](web-screenshot.md) | `browser` | Take screenshots as evidence |
| [ticket-my-open](ticket-my-open.md) | `servicenow` | List your open tickets |
| [ticket-search-solution](ticket-search-solution.md) | `servicenow` | Look for a known solution |
| [ticket-create](ticket-create.md) | `servicenow` | Create a ticket |
| [deploy-status](deploy-status.md) | `flexdeploy` | See which version is where |
| [deploy-failure](deploy-failure.md) | `flexdeploy` | Find out why a deployment failed |
| [deploy-submit](deploy-submit.md) | `flexdeploy` | Submit a deployment to a test environment |
| [trip-compare](trip-compare.md) | `travel` | Compare flights or hotels |

## Email lists in CSV files

`llmc add email-compare`, or `email-reader` without a tool

| Template | Mode or agent | For |
|---|---|---|
| [csv-compare-emails](csv-compare-emails.md) | `email-compare` | Check emails against a list |

## Make your own agents and skills

The result is a file: read it before you use it.

| Template | Mode or agent | For |
|---|---|---|
| [make-agent](make-agent.md) | Code | Write an agent |
| [make-skill](make-skill.md) | Code | Write a skill from your own way of working |
| [make-agent-tests](make-agent-tests.md) | Chat | Collect test questions for an agent |

## Schedules

Paste as the task of a schedule. Nobody can answer questions there, so it must be complete.

| Template | Mode or agent | For |
|---|---|---|
| [schedule-documents](schedule-documents.md) | **Schedules**, `documents` | Watch for deadlines |
| [schedule-database](schedule-database.md) | **Schedules**, `database`; allow `oracle_run-sql` | Check numbers every morning |
