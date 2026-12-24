---
name: servicenow
description: Find, read, create and update ServiceNow tickets (incidents, requests, changes) and search knowledge articles in the browser. Use for ServiceNow, tickets, INC, RITM, REQ, CHG or KB numbers.
---
## Our company

- Address: `https://COMPANY.service-now.com`
- Portal for employees: `/sp`
- Notes: (none)

If the address still says COMPANY, ask the user for the real one, and tell them to write it into this file. In the addresses below, put it in front of the `/`.

## Sign-in

Open the page you need. If a sign-in page appears, stop and tell the user: "Please sign in in the browser window, then write 'done' here." Do not type or click anything on that page. After "done", open the page you need again. Do not use web_browser_close between questions, or the user has to sign in again.

## Reading pages

- Pages are long. Use web_browser_snapshot with `find`, such as a field name or a number, before you read other parts.
- If a page looks empty or unfinished, use web_browser_wait_for with 3 seconds.
- "Security constraints", "not authorized" or an unexpected move to the portal mean that the user may not see that page. Try the portal way, or say so. Do not look for a way around it.

## Find tickets

| Number | Table | | Number | Table |
|---|---|---|---|---|
| INC | `incident` | | SCTASK | `sc_task` |
| RITM | `sc_req_item` | | CHG | `change_request` |
| REQ | `sc_request` | | PRB | `problem` |

- One ticket: `/TABLE.do?sysparm_query=number=INC0010001`
- A list: `/TABLE_list.do?sysparm_query=CONDITIONS`

Join conditions with `^`, and write spaces as `%20`:

| Wanted | Condition |
|---|---|
| Open | `active=true` |
| Reported by the user | `caller_id=javascript:gs.getUserID()` (only `incident`) |
| Requested for the user | `request.requested_for=javascript:gs.getUserID()` (only `sc_req_item`) |
| Assigned to the user | `assigned_to=javascript:gs.getUserID()` |
| Assigned to the user's groups | `assignment_group=javascript:getMyGroups()` |
| Words in the title | `short_descriptionLIKEvpn` |
| Newest first | `ORDERBYDESCsys_created_on` |

Example, the user's open incidents: `/incident_list.do?sysparm_query=active=true^caller_id=javascript:gs.getUserID()^ORDERBYDESCsys_created_on`

ServiceNow ignores a condition it does not know and then shows too much. So check that the filter above the list names every condition before you count or report. A list shows one page at a time; the total is next to it.

If the user cannot see lists, open the portal and use its own links for the user's requests and incidents, and its search box.

## Answer a question

1. With a ticket number: open the ticket. Report number, title, state, priority, who has it, the last update, and what happens next according to the comments.
2. "How do I" and "why" questions: search the knowledge base. Open the portal, type the words in its search box and submit. Open the best one or two articles, and answer from them. One article: `/kb_view.do?sysparm_article=KB0010001`
3. Nothing found: say so, and offer to create a ticket.

## Create an incident

For something that is broken. For something the user wants to have, such as access or a laptop, use the next section.

1. Look for an open ticket of the user on the same matter first. If there is one, offer to add a comment to it.
2. Ask for what is missing: what does not work, since when, who is affected, the exact error message, what was tried. At most one round of questions.
3. Open `/incident.do?sys_id=-1`. If the user may not see it, use the portal's own form for reporting an issue.
4. Fill in only what you know: short description (one line: what fails and where), description, and impact and urgency if the user told you. Leave the priority to ServiceNow, and the assignment group empty unless the user named it.
5. Do what "Before you save" says, then click Submit.
6. Find the new ticket in the list of the user's open incidents and report its number and address. If it is not there, say that you cannot confirm it. Never submit a second time without asking.

## Order something from the catalog

1. Open the portal, search for the item and open it.
2. Read all its fields. Ask the user for the required ones, marked with a star. Do not guess.
3. Do what "Before you save" says, and include quantity, price and delivery if shown.
4. Click the order or submit button, and report the REQ or RITM number from the confirmation page.

## Comment on, update or close a ticket

1. Open the ticket and check with `find` that the number and title are the ones the user means.
2. "Additional comments" can be read by the person who reported it, and usually sends them an email. "Work notes" are only for IT. If it is not clear which one the user wants, ask.
3. Change only what the user asked for. To resolve a ticket, set the state and fill in the resolution code and notes; ask the user for both.
4. Do what "Before you save" says, then click Update, Save or Post.
5. Open the ticket again and check that the change is there. Then report it.

## Before you save

Write in the chat: the action, the ticket number if there is one, and every field you changed with its full text. For comments, say who can read them. Then ask "Shall I send this?" and stop. Go on only after a yes. If the user corrects something, change it and show the summary again.

## Forms

- Type into fields that look up a person, group or device as the full name, then take a snapshot. If ServiceNow marks the field as invalid or shows several suggestions, click the right one or ask the user. Do not use the magnifying glass: it leaves the page, and what you typed is lost.
- Red messages at the top or a star next to an empty field mean that nothing was saved. Report the message.
- Opening another page throws away what you typed but did not save, without a question. Look up everything you need before you start to fill in a form.
- If a tool answers "refused", the user has ruled that step out. Do not try another way. Tell the user what is left to do in the browser window.
- You cannot attach files. Tell the user to add them on the ticket's page.
