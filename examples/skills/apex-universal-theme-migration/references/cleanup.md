# Cleanup after the switch

Do the app-wide items first; they often fix many pages at once.

## App-wide

1. **Navigation**: set the list "Migrated Navigation Menu", made from the old tabs before the switch, as the
   navigation menu, and add icons for side navigation. Move header links to the Navigation Bar list.
2. **Page Zero (Global Page)**: remove old headers, footers, sidebars and layout regions that UT now provides.
3. **CSS**: do not carry the old theme's stylesheet over. Set colors in Theme Roller, then re-add only rules
   that still have a purpose, under your own class names.
4. **JavaScript and CSS files**: re-add needed file URLs, since those referenced by old page templates are gone.
5. **Login page**: move to the Login page template.

## By risk code in risks.csv

| Code | Fix |
|---|---|
| legacy-class | The class came from the old theme. Replace with a template option, or a static ID or own class. |
| flash-chart | Convert to Oracle JET charts. Rebuild if the upgrade utility can't. |
| jquery-mobile | Rebuild for responsive UT; there is no template mapping for it. |
| tabular-form | Works separately from the theme, but plan an Interactive Grid conversion. Do it as its own change. |
| old-calendar | Convert to the current Calendar region. |
| tabs | Create the menu from the tabs before the switch; see the skill. |
| region-position | Position names differ by page template. Place the region in Body, Breadcrumb Bar, or a side column. |
| layout-table | Replace table markup used for layout with the 12-column grid. Leave real data tables. |
| inline-style | Remove fixed widths and colors, which break responsive layout and theme styles. |
| old-html | Replace font, center and bgcolor with CSS or template options. |
| old-js | Use documented apex.* APIs. jQuery .live() and .size() no longer exist in current jQuery. |
| dom-js | Selector may depend on old markup. Test it. |
| plugin | Check the plug-in's version and that it renders in UT. |
| page-header-html | Move into the page's CSS and JavaScript attributes. |

## Per page

- Regions stacked or too narrow: set Start New Row, Column and Column Span.
- Double borders or padding: a Standard region is nested in another. Use Blank with Attributes or Remove UI Decoration.
- Buttons in odd places: set the button position. Position names differ between region templates.
- Labels squeezed: set Label Column Span, or use an Above or Floating label.
- Modal pages: opening via a page link and closing with a Close Dialog process, plus a Dialog Closed
  dynamic action to refresh the parent.
