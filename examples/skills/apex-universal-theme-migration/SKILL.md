---
name: apex-universal-theme-migration
description: Move an Oracle APEX application from a legacy or custom theme to Universal Theme 42. Use for theme migration, template mapping, the Switch Theme wizard, or an APEX application that looks old or broke after a theme switch.
---
The theme switch itself is done by the user with APEX's Switch Theme wizard. You do the rest: audit, template mapping, cleanup list and comparison. Editing template IDs in a SQL export can corrupt the application, so never suggest it.

- **Work on a copy.** The switch cannot easily be undone. The original application ID stays untouched.
- **Prove that nothing got lost.** Compare the exports before and after.

## 1. Get the export

Look for it with list_files. It must be a SQL export: one `.sql` file, a zip, or the folder of a split export. APEXlang (`.apx`) does not work here. If there is none, ask the user to run this in SQLcl and stop:

    apex export -applicationid 100 -split -dir before

On APEX 26.1 or later, add `-exptype SQL`. A split export is best, because you can read its small files.

## 2. Audit

Call apex_theme with the export, and `compare_with` and `menu_for_app` empty. It writes to the folder `theme-audit`:

- `mapping.csv`: each template in use, how often, a suggested Universal Theme template, and the confidence
- `risks.csv`: page, code, severity and snippet
- `summary.md`: themes, counts, and pages in order of risk

A page with score 0 can still look wrong. The score is an order, not hours of work.

## 3. Turn tabs into a menu, before the switch

Do this if the summary says BLOCKER, or if the application has tabs at all.

Two levels of tabs block the theme switch, and Universal Theme uses a menu instead. So create the menu first, from the old tabs:

1. The user copies the application, then exports **the copy** as SQL. The script needs the component IDs of the copy.
2. Call apex_theme with that export and `menu_for_app` set to the application ID of the copy.
   It writes `navigation.csv`, to review, and `create_navigation_menu.sql`, which creates the list "Migrated Navigation Menu". Parent tabs become the top level and their tabs the second level. Labels, links, current pages, conditions, authorization and build options are carried over.
3. Show every CHECK line and every note to the user, and have them review `navigation.csv`, above all who may see what.
4. The user runs `create_navigation_menu.sql` in SQLcl as the parsing schema of the copy, and checks the result in Shared Components > Lists. Oracle does not support scripts that APEX did not write, so never offer it for the original application. It stops if the list exists or the application is not found.
5. The user deletes the parent tabs of the copy: Shared Components > Tabs > Edit Tabs > Manage Parent Tabs.
6. After the switch, the user sets the list as the navigation menu in the User Interface attributes, adds icons if the menu is at the side, and checks it once per role.

If the tool stops with an error, it could not read a tab safely. Do not work around it: list the tabs for the user to create by hand.

## 4. Settle the mapping

Read `references/mapping.md`; it comes with this skill. For every row with confidence `low` or `none`, find the old template in the export with search_files and read its HTML: what it does matters more than its name. If you cannot tell, ask. Never guess silently.

## 5. Write the plan

Read `references/cleanup.md`; it comes with this skill. Write `theme-audit/plan.md` with:

1. **Mapping**: old template, new template, options. Mark the rows the user must decide.
2. **Switch**, as steps the user ticks off:
   - Import or copy the application to a new ID, and check that ID before each step.
   - Run Upgrade Application.
   - The steps of section 3, if there are tabs.
   - Shared Components > Themes > Create Theme > from the repository > Universal Theme (42), if it is not there.
   - Switch Theme, from the old theme to 42. Where shown, set Reset Grid to "Reset fixed region positions" and Match Template Classes to No.
   - On Verify Compatibility, enter the mapping above and resolve every Warning and Error. For Themes 21 to 26, Oracle's migration bookmarklet can fill in most of it.
   - Switch Theme.
3. **Cleanup**: application-wide work first, then each page with risks, highest score first, with the fix for each code.

Labels in APEX differ between versions, so tell the user to go by what the page shows. In your answer, name the riskiest pages and the open decisions, and ask the user to agree to the mapping before the switch.

## 6. Check the result

After the switch and the cleanup, the user exports the copy as SQL again, into another folder. Call apex_theme with the old export, and the new one as `compare_with`. It writes `theme-audit/compare.csv`:

- `missing`, `added`: a component is gone or new. Renamed ones appear as both.
- `old-template`: still uses a template that is not from theme 42
- `missing-menu-entry`: no list entry opens the page of an old tab
- `unresolved`: the template is not in the export. Check it in App Builder.
- `theme`: the current theme is not 42

Report every line that is left. Then ask the user to open the riskiest pages, and one report, form, dialog and login page, on a wide and a narrow screen.

## APEX 26.1 or later: many references at once

If components still use old templates after the switch, `scripts/apexlang_remap.py`, which comes with this skill, can replace the references in an APEXlang export. You cannot run it. Give the user the command with its full path; without `--write` it only shows the changes. They then check the files with `apex validate` and import with `-id` and the ID of the copy. Without `-id`, the import may overwrite the original application.
