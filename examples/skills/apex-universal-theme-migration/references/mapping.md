# Mapping legacy templates to Universal Theme

Suggestions are starting points based on typical template names. They are not an official Oracle table.
Check the names against the UT version installed in the app, since the template list changes by release.

## Page

| Legacy | Universal Theme |
|---|---|
| One/two level tabs, no tabs, no sidebar | Standard |
| Left sidebar | Left Side Column |
| Right sidebar | Right Side Column |
| Both sidebars | Left and Right Side Columns |
| Login | Login |
| Popup, dialog | Modal Dialog (also set Page Mode to Modal), or Minimal (No Navigation) for a real popup window |
| Printer friendly | Minimal (No Navigation) |

Create the navigation menu from the tabs before the switch; the skill says how.

## Region

| Legacy | Universal Theme | Options to consider |
|---|---|---|
| Report, form, plain titled region | Standard | |
| Borderless | Standard | Remove UI Decoration |
| Region without title | Standard | Header: Hidden but accessible |
| Region without buttons and titles, div/static ID only | Blank with Attributes | |
| Button region | Buttons Container | |
| Hide and show | Collapsible | Default state: expanded or collapsed |
| Breadcrumb region | Title Bar | Belongs in the Breadcrumb Bar position |
| Interactive report region | Interactive Report | |
| Sidebar region | Standard | |
| Alert | Alert | Warning, danger, information or success |
| Wizard | Wizard Container | |
| Modal, dialog region | Inline Dialog | Check the JavaScript that opened it |
| Chart | Standard | |

## Other types

| Legacy | Universal Theme |
|---|---|
| Report: standard, alternating rows, horizontal border | Standard (use striping and border options) |
| Report: value attribute pairs, one column unordered | Value Attribute Pairs - Column or - Row |
| Report: search results | Search Results |
| Label: optional / required | Optional / Required (also Above and Floating variants) |
| Label: hidden, no label | Hidden |
| Button: any text button | Text, or Text with Icon |
| Button: hot, primary | Text, with the button's Hot attribute on |
| Button: icon only | Icon |
| List: vertical or horizontal links | Links List |
| List: tabbed | Tabs |
| List: wizard progress | Wizard Progress |
| List: pull down menu | Menu Bar or Menu Popup |
| List: images | Cards or Media List |
| Breadcrumb | Breadcrumb |

## Custom templates

Decide in this order, because every custom template must be maintained at each UT refresh:

1. A UT template plus template options
2. A UT template plus a CSS class on the component
3. A copy of the closest UT template, edited. Keep its substitution strings.
