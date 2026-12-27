# Move an Oracle APEX application to Universal Theme

This guide is for the person doing the migration. `SKILL.md` holds the instructions for the AI.

The skill prepares the move from an old APEX theme to Universal Theme 42 and checks the result:

| Step | Who does it |
|---|---|
| List the templates in use and suggest new ones | Skill |
| Find risky pages and old code | Skill |
| Write a script that creates a menu from old tabs | Skill |
| Run that script, delete the parent tabs, switch the theme | You, in SQLcl and APEX |
| Compare the application before and after | Skill |
| Look at the pages and test each role | You |

## Before you start

- **Always work on a copy of the application.** The theme switch cannot easily be undone.
- **The menu script is new.** Its format follows real APEX exports, but it has not yet been run in an APEX database. Oracle does not support scripts that APEX did not write itself. Try it on a small application in a development workspace first.
- You need Python 3.11 or later, SQLcl, and the parsing schema of the application.
- The menu script needs an export from APEX 5 or later. Older exports can be audited, but not turned into a menu.

## Set up

**In llmc**

1. Run `llmc add apex-theme`.
2. Paste the `[tools.apex_theme]` section that it prints at the end of `.llmc\config.toml` in your user folder.
3. Restart llmc.

**In Claude:** save the `.skill` file as a skill, if your organization allows it. Then attach your export and ask for the migration.

## Use it

The examples use 100 for the original application and 9100 for the copy.

### 1. Copy and export

Copy application 100 to 9100 in App Builder. Then export the copy in SQLcl, connected as its parsing schema:

```
apex export -applicationid 9100 -split -dir before
```

On APEX 26.1 or later, add `-exptype SQL`. Keep this export: you need it again in step 7.

### 2. Audit

Start the agent in the folder that holds `before`:

```
llmc chat --agent apex-theme
```

Ask:

> Audit the export in the folder before.

Approve the tool when llmc asks. Then open the folder `theme-audit`:

| File | What to look for |
|---|---|
| `summary.md` | The word BLOCKER, and the pages with the highest score |
| `mapping.csv` | Rows with confidence `low` or `none`: you decide these |
| `risks.csv` | Old code on each page |

### 3. Turn tabs into a menu

Skip this if the application has no tabs. Two levels of tabs block the theme switch. Ask:

> Create the menu script for application 9100 from the export in before.

1. Review `theme-audit/navigation.csv`. Read the columns `authorization`, `condition` and `check` with care: they decide who sees what.
2. Run the script in SQLcl, as the parsing schema of the copy: `@theme-audit/create_navigation_menu.sql`
3. In APEX, open Shared Components > Lists > **Migrated Navigation Menu** and check the entries.
4. Delete the parent tabs: Shared Components > Tabs > Edit Tabs > Manage Parent Tabs.

### 4. Agree on the plan

> Write the migration plan.

Read `theme-audit/plan.md` and settle the open template choices.

### 5. Switch the theme, on the copy

1. Run Upgrade Application.
2. Shared Components > Themes > Create Theme > from the repository > Universal Theme (42), if it is not there yet.
3. Click Switch Theme and choose the old theme and 42.
4. Where APEX shows them, set Reset Grid to **Reset fixed region positions** and Match Template Classes to **No**.
5. Enter the templates from the plan. Resolve every Warning and Error.
6. Click Switch Theme.
7. In the User Interface attributes, set **Migrated Navigation Menu** as the navigation menu.

The names of these options differ between APEX versions.

### 6. Clean up

Follow the cleanup part of `plan.md`. Do the work for the whole application first, then the pages with the highest score.

### 7. Compare

Export the copy again:

```
apex export -applicationid 9100 -split -dir after
```

> Compare before with after.

`theme-audit/compare.csv` lists what is left:

| Status | Meaning |
|---|---|
| `missing` / `added` | A component is gone or new. A renamed one shows as both. |
| `old-template` | It still uses a template from another theme |
| `missing-menu-entry` | No list entry opens the page of an old tab |
| `unresolved` | The template is not in the export. Check it in App Builder. |
| `theme` | The current theme is not 42 |

### 8. Test

The skill cannot see how a page looks. Open the riskiest pages, and at least one report, form, dialog and the login page, on a wide and a narrow screen. Sign in once with each role and check the menu.

## Without an AI

The checks are a plain Python script. Run it from the folder of the skill, or give its full path:

```
python scripts/apex_audit.py audit before --out theme-audit
python scripts/apex_audit.py menu before --app-id 9100 --out theme-audit
python scripts/apex_audit.py compare before after --out theme-audit
```

It only reads the exports and writes reports. It never connects to a database.

## If something goes wrong

| Message | What to do |
|---|---|
| no APEX pages or templates found | Export as SQL, not as APEXlang |
| this is an export of application 100, not 9100 | Export the copy, not the original |
| the export has no import_begin | Export from the APEX instance where you will switch the theme |
| cannot read ... of tab ... | The tab has a setting that cannot be copied safely. Create the menu by hand from the Tabs page. |
| Application 9100 was not found | Connect SQLcl as the parsing schema of the copy |
| The list exists already | Delete the list in Shared Components > Lists, then run the script again |
| there is no tool named 'apex_theme' | Add the `[tools.apex_theme]` section and restart llmc |
| "cannot be converted to a theme using list-based navigation" | Parent tabs are left. Delete them and switch again. |

If the menu script stops with another `ORA-` error, note the message and your APEX version. The script is set to roll back, so check that the list was not created before you try again.
