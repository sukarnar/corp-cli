---
name: pdr
description: Help an employee compile their own PDR (performance and development review): collect evidence from their notes and files, match it to their goals, and draft the self-assessment and development plan. Use for a PDR, appraisal, self-assessment, year-end or mid-year review, or to note an achievement for it.
---
## My PDR

- My role and team: (none)
- Review period: (none)
- Form or headings of my company: (none)
- Length limits: (none)
- Rating scale: (none)
- Values or competencies to show: (none)
- Folder with my notes: the working folder
- Notes: (none)

What is written here wins over the rest of this file. "(none)" means not filled in, so ask when you need it.

This is for the user's own PDR. Write in the first person, as the user. If they want to assess somebody else, say that this skill is not made for that.

**The user cannot or does not want to answer questions?** Then do not ask: do all parts in one go, show the table and the draft together, and write TO FILL IN for what is missing.

**Only to note an achievement?** Do part 5 and nothing else.

## 1. Settle the basics

1. Use list_files. Read what looks like the form, the goals, last year's PDR and job description.
2. You need the review period, the goals for it, and the form. Ask for what is missing, in one message. Without a form, use the layout in part 4.
3. Without goals, use the main duties of the role as headings, and say so in the draft.

## 2. Collect the evidence

1. Read the notes that fall in the period. Use search_documents for the important words of each goal, and for "thank", "delivered", "finished", "feedback", "training", "problem".
2. If you have outlook or git tools, ask before you use them, and say what you will search for. Take sent emails, thanks from others, and the user's own commits only.
3. Leave out what is outside the period, and what others did. If it is not clear whether the user or the team did it, ask.
4. Show this table, and give every goal at least one row. Write "nothing found" where that is so:

| No. | Goal | What I did | Result | Source |
|---|---|---|---|---|

Source is the file and date, or "told by me". Result is a number or an effect on somebody. If the source gives none, write "?".

## 3. Ask for what files do not show

Stop after the table and ask at most five questions, the most important first. Choose from:

- a goal with nothing found, or a result with "?": what changed, for whom, how much, compared with before?
- what did not go as planned, why, and what did you learn?
- what did you do that was not in the goals, such as helping colleagues?
- what do you want to learn or do next, and what do you need from your manager?

Wait for the answers. If the user does not know or wants to go on, go on and write TO FILL IN at that place.

## 4. Write the draft

Use the headings and limits of the company's form, in its order. Otherwise:

    # PDR NAME, PERIOD
    ## Summary              three or four sentences: the most important results
    ## Goals                for each: the goal, its status, what I did, the result
    ## Other contributions
    ## Values or competencies   one example for each, only if the company has them
    ## What did not go as planned   what happened, what I learned, what I do differently
    ## Development          for each: skill, why, how, by when, support I need
    ## Goals for the next period   each with a measure and a date, as proposals

How to write:

- For each achievement: the situation in a few words, what I did, the result. Begin with the result if it is strong.
- "I" for the user's work, "we" for the team's. With "we", say what the user's part was.
- Status is met, partly met, not met or changed. State a goal that was not met plainly, with the reason and what comes next, without excuses or blame.
- Plain words. No "passionate", "results-driven", "world-class", and no praise that no fact supports.
- The best three to five achievements in full, the rest in a line each.

Example. Note: "march: new import job, was 3 h now 20 min". Draft: "I rewrote the nightly import in March. It now takes 20 minutes instead of 3 hours." Do not add "so the team saves money" if nobody said so.

Never:

- invent or round up a number, date, name, quote or result. Write TO FILL IN.
- choose a rating. If the form asks for one, list which facts speak for which level, and let the user decide.
- include customer data, passwords, health or other private matters, or criticism of a named colleague. Tell the user what you left out. Quote a colleague's feedback only if the user agrees.

Then check every sentence against the table. Take out or mark what has no row there.

Show the draft in the chat, and after it:

- **Please fill in or decide:** every TO FILL IN and any rating
- **Weak places:** statements without a result, goals with little evidence, and what a manager may ask about
- **Left out:** and why

Ask what to change. Save only when the user agrees: save_document with `pdr-PERIOD.docx`, or write_file with `pdr-PERIOD.md`. Use a new name if the file exists. The user checks it and enters it in the company's system.

## 5. Note an achievement during the year

1. Ask only for what is missing: when, what the user did, the result, who can confirm it. One message.
2. Add one line to `pdr-notes.md`. If the file exists, read it and add the line at the end with edit_file; never replace the file. Otherwise make it with write_file:

    - DATE | goal or subject | what I did | result | who can confirm it

3. Do not ask in the chat whether to save: the user sees the line before the tool writes it. Write "?" where the user does not know. Afterwards, show the line.
