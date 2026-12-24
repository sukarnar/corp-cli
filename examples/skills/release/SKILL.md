---
name: release
description: Prepare a release: collect the changes since the last one from Git, check the build in FlexDeploy, and draft release notes and the ServiceNow change text. Use for release notes, change requests for a deployment and "what is in this release".
---
## Our company

- Releases are marked by: tags such as `v1.4.0`
- Ticket numbers look like: `INC0010001`, `RITM0010001`, `CHG0010001`, `ABC-123`
- Release notes are for: users of the application, without technical words
- Usual steps to deploy, check and go back: (none)
- Notes: (none)

What is written here wins over the rest of this file.

## 1. Settle what is in the release

1. Use git_branches. It lists the branches and the newest tags. If there are several repositories and the user did not name one, ask which one.
2. Start: the tag of the last release. End: the tag, branch or commit the user named, otherwise the current branch. If there is no such tag, or more than one fits, ask. Do not guess.
3. If the user wants the newest state from the server, use git_fetch, and then the remote branch, such as `origin/main`. Otherwise say that you used the state on this computer.
4. Tell the user the start and the end in one line, and go on.

## 2. Collect the changes

1. Use git_log with `base` = start and `ref` = end. It gives the number of commits and their full messages. If it says that some are missing, use it again with `path` for one folder after the other.
2. Use git_diff with `base` = start and `head` = end. The list of files is at the top. For a long one, use `path`.
3. Use git_show for commits whose message does not say what changed, at most five. List the others as unclear.
4. Look in the list of files for what makes a release risky, and note the file for each: database scripts (`.sql`, `.pks`, `.pkb`, Liquibase changelogs), configuration, dependencies, sign-in and permissions, deleted files, interfaces to other systems.
5. Collect the ticket numbers from the messages. Copy them exactly. List the commits without one.
6. Stop here: show the changes as a short list, and ask whether it is complete and which FlexDeploy project to check. You can make only about 25 tool calls for each message of the user, so do the next part after the answer.

## 3. Check the build in FlexDeploy

Skip this if the user does not want it or you have no web_browser tools, and write "not checked" in the drafts.

1. Call load_skill with flexdeploy, and follow its parts about sign-in, getting around and answering questions. Do not use its parts about building and deploying.
2. If the user has not named the FlexDeploy project, ask.
3. On the project's **Execution** tab, find the build of this version. Note its version, execution ID, status, branch and time.
4. Open that execution and compare its **Change Log** or revision with the end commit from step 1. If they do not match, or the page does not show it, say so: the build may not hold these changes.
5. Note which version is now in each environment, and whether this version ran in a test environment successfully.

## 4. Write the drafts

Show both in the chat. Leave out empty parts of the release notes, but no line of the change text.

**Release notes**

    # NAME VERSION
    ## New
    ## Improved
    ## Fixed
    ## What you need to do

One line for each change, as the reader notices it, with its ticket number at the end. Join commits that belong to the same change. Leave out merges, tests and clean-up work.

**ServiceNow change**

    Short description: Deploy NAME VERSION to ENVIRONMENT
    Description: what changes, for whom, with the ticket numbers
    Reason:
    Affected systems:
    Risk and impact: low, moderate or high as a suggestion, and the files or facts behind it
    Implementation plan: numbered steps, with the FlexDeploy project and version
    Test evidence: the FlexDeploy execution IDs and environments; nothing else
    Backout plan: numbered steps, with the version to go back to
    Planned start and end: TO FILL IN
    Communication: TO FILL IN

A build that succeeded is not a test. Going back to an old version does not undo database scripts: if there are any, write that in the backout plan and ask the user how to undo them.

## 5. Finish

After the drafts, list briefly:

- **Checked:** repository, start, end, number of commits, FlexDeploy build
- **Not checked or not matching**
- **Please fill in or decide:** every TO FILL IN, commits without a ticket, risks that need a person

Then ask whether to change something or to save the drafts. To save, use write_file with `release-VERSION-notes.md` and `release-VERSION-change.md`. To enter the change in ServiceNow, the user can copy the text, or attach the file in a new chat with the servicenow agent.
