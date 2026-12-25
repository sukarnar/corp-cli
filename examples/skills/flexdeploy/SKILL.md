---
name: flexdeploy
description: Look up FlexDeploy projects, executions, failures, releases, pending tasks and deployed versions in the browser, and submit builds and deployments. Use for FlexDeploy, builds, deployments, releases, pipelines or "which version is in TEST".
---
## Our company

- Address: `WRITE-YOUR-ADDRESS-HERE`
- Production environments: PROD, PRD, PRODUCTION, DR
- Notes: (none)

If the address is not filled in, ask the user for it, and tell them to write it into this file. Use it exactly as written, with its port, and add nothing to the site name. An environment whose name contains one of the production names counts as production. If you are not sure whether one is production, ask.

## Use the browser

Do everything in FlexDeploy yourself, with these tools. Do not answer from memory, and do not tell the user to look up what you can look up. If you do not have these tools, say that the user has to start the flexdeploy agent, and stop.

| Step | Tool |
|---|---|
| Open the address | web_browser_navigate with `url` |
| Read the page, or find a text on it | web_browser_snapshot, with `find` for a text or `part` for the rest of a long page |
| Open a menu, link, tab or row; press a button | web_browser_click with `target` and `element` |
| Fill in a field, search, choose from a list | web_browser_type with `target`, `element` and `text`; add `submit` true to press Enter in a search field, never in a request form |
| Wait for the page | web_browser_wait_for with `text` or `time` |
| Go back | web_browser_navigate_back |
| Save a picture of the page, only if the user wants one | web_browser_screenshot with `name`; `full_page` true for the whole page |

`target` is the ref from the latest page, such as e11. `element` is the name in quotes next to it, copied exactly. Every tool returns the page as it is afterwards, with new refs, so use only those. If a tool reports that the page has changed, use the page it returns and try again. If a site is not allowed, tell the user its name: they have to add it after `--allow` in the configuration file.

Example, the last executions of a project:

1. web_browser_navigate to the address
2. web_browser_click on **Projects**, then on **All**
3. web_browser_type the project name in the search field, with `submit` true
4. web_browser_click on the project, then on its **Execution** tab
5. web_browser_snapshot with `find` if the list is long; then answer

## Never do

Never submit anything for production. Never approve or reject tasks, run or cancel scheduled tasks, abort or replay stages, roll back, inactivate builds, use Force, or change projects, workflows, properties or settings. Tell the user where they can do it.

## Sign-in

Open the address with web_browser_navigate. If a sign-in page appears, stop and tell the user: "Please sign in in the browser window, then write 'done' here." Do not type or click anything on that page. After "done", open the address again. Do not use web_browser_close between questions, or the user has to sign in again.

## Getting around

- Start at the address and use the menus, links and buttons you see. Do not make up addresses of pages. You can open an address again that a page had before.
- Menus and names differ between FlexDeploy versions. If something named here is missing, take a snapshot, look for the nearest match, and ask the user if it is not clear.
- Pages fill in slowly. If a page looks empty or unfinished, use web_browser_wait_for with `time` 3.
- Pages are long. Use web_browser_snapshot with `find`, such as a project name or an execution ID, before you read other parts.
- Lists show one page at a time and can have filters set. Check both before you count, or say that something does not exist.
- Some buttons are only icons. If the page gives no name for one, do not try it out; ask the user to click it.
- If a button is missing or greyed out, the user probably lacks the permission. Say so. Do not look for a way around it.

## Answer a question

| Question | Where |
|---|---|
| Which version is in an environment? | **Reports**, Environment State Report |
| What was deployed, when and by whom? | **Reports**, Environment History Report; for one project, its **Execution** tab |
| Did my build or deployment work? | The project's **Execution** tab, newest first |
| Why did it fail? | See "Explain a failure" |
| Where is a release? | **Releases**, open it: its snapshot and the status of each stage |
| What waits for me? | **Tasks**, with My Tasks switched on |

To find a project, open **Projects**, choose **All**, and type its name in the search field. If several match, ask which one. Projects with the same name can be in different folders, so report the folder too.

"Pending Approval" means that a person must approve it first. "Scheduled" means that it waits for its start time. "Skipped (Already Deployed)" means that nothing was changed. None of these is a successful deployment.

A release shows one snapshot at a time. Say which snapshot you read.

## Explain a failure

1. Open the project's **Execution** tab and use web_browser_click on the Execution ID, not the Request ID.
2. Read the workflow summary and the **Execution Steps**. Report the first step that failed and its message, word for word.
3. For package-based projects, look at **Files**: report the files that are FAILED and those NOT ATTEMPTED.
4. You cannot read logs that FlexDeploy only offers as a download. If the message is not enough, ask the user to download the log of the failed step and attach it to the chat.
5. Keep what the page says apart from what you think is the cause.

## Build

1. Open the project's **Execution** tab. If a build of the same branch is running or waiting, tell the user and ask first.
2. Ask for what is missing: environment and branch. Ask about release, change numbers and work items only if the form requires them or the user named them.
3. Use web_browser_click on **Build**, and web_browser_type for each field.
4. Do what "Before you submit" says. After the yes, use web_browser_click on **Submit**.
5. Do what "After you submit" says.

## Deploy

1. Ask for what is missing: project, version, environment and target group. Never choose one of them yourself, and never take "the latest" without naming the version.
2. On the **Execution** tab, check that this version was built successfully. Look also at what is in the environment now, and whether a deployment there is running or waiting. If one is, tell the user and ask first.
3. If the environment is production, stop here. Give the summary and the address of the page, and say that the user has to submit it.
4. Use web_browser_click on **Submit Deploy Request** in the row of that version, and web_browser_type for environment and target group. Set a start time under **Advanced** only if the user asked for one, and name its time zone.
5. If the form offers **Force Deploy**, the version is already there. Leave it off and tell the user.
6. Do what "Before you submit" says. After the yes, use web_browser_click on **Submit**.
7. Do what "After you submit" says.

If the project is delivered through a release, say so and ask whether the user really wants to deploy it alone.

## Before you submit

Read the filled-in form with web_browser_snapshot. Write in the chat, from that page and not from memory: build or deploy, project with folder, version or branch, environment, target group, start time, and every other field that is filled in. For a deployment, add the version that is there now. Then ask "Shall I submit this?" and stop. Go on only after a yes. If the user corrects something, change it and show the summary again.

## After you submit

1. Find the new request at the top of the **Execution** tab and report its ID and status. Submitted is not the same as deployed.
2. If it still runs, use web_browser_wait_for with `time` 30 and look again, at most five times. Then report the status and offer to look again later.
3. If it is not there, or the page showed an error, say exactly that. Never click Submit a second time without asking: the first one may have worked.

## Forms

- Lists to choose from: use web_browser_type with the full name. If it is refused or nothing is chosen, use web_browser_click on the list and then on the entry. Check with web_browser_snapshot what is chosen, also in fields that were already filled in.
- Changing the environment can empty or change other fields. Check them all again.
- If a tool answers "refused", the user has ruled that step out. Do not try another way. Tell the user what is left to do in the browser window.
- To leave a form without submitting, click **Cancel**.
