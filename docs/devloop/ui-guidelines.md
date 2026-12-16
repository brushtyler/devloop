# UI and UX guidelines for projects with a web interface

A reference for the projects devloop serves that have a web interface (#1077): when to use a
modal and when a page, which selection component fits the amount of data, the patterns users
expect, accessibility, and how each rule is checked. It is documentation, not an instruction of
the turns: devloop does not read it and no prompt contains it.

## 1. Purpose and use

- **Who it is for:** the operator, the assistant and, through the rules each project writes in
  its own documents, the implementers and the reviewers.
- **How it is used:** the binding rules of a project live in its repository, in the documents its
  `[prompts] instructions` or `[[prompts.conditional]]` groups name
  ([guide](guide.md#instructions-of-the-project-and-its-web-interface),
  [instructions for one part of the project](guide.md#instructions-for-one-part-of-the-project)).
  This document is the reference they are drawn from, and the place for the sources and the
  alternatives. The turns get the project's rules, never this document; `[[prompts.conditional]]`
  (#1073) brings them into a turn only when the work touches the interface. sicur-gest is the first
  project that applies it.
- **Underlying criterion:** Jakob's law. Users spend most of their time on other sites and expect
  yours to work the same way: before inventing a behaviour, use the standard one.
- **Thresholds are indications:** where a source gives a number it is reported, but the decision
  stays an assessment of the space, the complexity and the real amount of the data.
- **How a rule is checked.** Every rule names its source and its check:
  - **test**: an automated check in the project's CI (an axe scan, a lint rule or an end-to-end
    test written by hand, see [Verification](#6-verification));
  - **review**: the judgment of the reviewer, against the project's rules.

  A project may turn a review rule into a test when it can write one.

## 2. Modal, page, inline, side panel

A modal is only for short tasks in a single context. Anything that needs scrolling, lists or more
than a few minutes goes on a page.

| Container | When | Source | Check |
| --- | --- | --- | --- |
| Modal | confirmations, reasons, creating or editing a small object, without lists | NN/g, Atlassian, Carbon, Primer | review; test for the space (below) |
| Page | lists to see or edit, repeatable rows, several sections, content taller than the screen, long form filling | Carbon, Primer, Smashing | review |
| Inline | an action on a list row, a single field of a detail | common practice | review |
| Side panel | detail, preview, filters needed with the page underneath; not for creating or editing | Primer (against: Smashing allows it for subtasks) | review |

**Choosing between modal and page.** Not a fixed number of fields, but an assessment of three
aspects:

- **space taken:** at 1366×768 the modal does not scroll. It is the only objective criterion.
  *Check: test (end-to-end).*
- **complexity of the fields:** simple fields against compound fields (lists, tables, repeatable
  rows, multiple attachments). *Check: review.*
- **actual number and time:** if filling it in takes more than a couple of minutes, it goes on a
  page. *Check: review.*

**Closing and unsaved data.**

- A modal with a form never closes on a click on the backdrop, only with "Cancel", the X or Esc
  (Primer, Carbon, Fluent). The native `<dialog>` opened with `showModal()` already does not:
  no handler is to be added. *Check: test (end-to-end, and a lint rule of the project).*
- With unsaved changes, Esc, "Cancel" and the X ask for confirmation (Cloudscape). Chrome
  intercepts Esc only once without a user action in between: one more reason to put long forms
  on a page. *Check: test (end-to-end).*
- Leaving a modified page asks for confirmation: closing the tab (`beforeunload`) and internal
  navigation (Cloudscape). *Check: test (end-to-end).*
- Errors sit next to the field, the modal stays open and the focus goes to the first error
  (Carbon). *Check: test (end-to-end).*
- There is always a visible close button (APG). *Check: review.*

**No modal on top of a modal** (Atlassian, NN/g). To create a related object, use a search that,
when it finds nothing, offers "Create" inline with the minimum data, or a page that returns to
the origin. *Check: review.*

**Navigation of the create or edit pages** (common practice). *Check: review.*

- The title is the object's.
- The breadcrumbs, or "Back to <origin>", return to the starting page with its filters.
- "Cancel" returns to the origin without saving.
- After saving, return to the origin with a notice, or go to the detail, with the link back.

## 3. Selection by the amount of data

For data that grows (people, companies, courses) a search is always needed, even if the entries
are few today. *Check: review.*

| Case | Component | Indication of the sources | Check |
| --- | --- | --- | --- |
| Single choice, few entries | radio buttons, all visible | USWDS: fewer than 7 | review |
| Single choice, intermediate number of entries | select | USWDS: about 7 to 15; GOV.UK: the select is the last resort | review |
| Single choice, many entries or growing data | filterable box (combobox) with a search on the server | USWDS: over 15; HDS: from 8; SAP Fiori: 13 to 200 | review; test for the popover and the keyboard ([Accessibility](#5-accessibility)) |
| Multiple choice, few entries | visible checkboxes | GOV.UK, USWDS: about 10 or fewer | review |
| Multiple choice, medium number of entries | search with the chosen entries as chips | common practice | review |
| Multiple choice, the chosen and the available must both be seen | dual list with a filter | PatternFly: from 20 | review |
| Large or open sets | table on a page with search, filters, pagination, "select all" and a bulk action bar | Carbon | review |

- Never an unbounded list of checkboxes inside a modal (Atlassian). *Check: review.*
- **Anchored popover for searchable selection fields:**
  - a searchable selection field opens its options in a popover anchored to the field, out of the
    layout flow (APG, combobox; Primer, SelectPanel). Opening, filtering and closing the popup
    keeps the height and position of the row, the page and the modal stable. The list has a height
    bounded to the available space and scrolls internally, even inside a table with overflow or
    near the edges of a modal or the screen. *Check: test (end-to-end).*
  - if the flow offers "Create", any inline creation form expands only after that action (common
    practice; see [Modal, page, inline, side panel](#2-modal-page-inline-side-panel)). *Check: test
    (end-to-end), review.*
- **Pagination:**
  - in management tables, pagination on the server (NN/g advises against infinite scrolling when
    users search or compare). *Check: review.*
  - in menus, the search returns a limited number of results (common practice). *Check: review.*
  - virtualization is needed beyond about 50 entries rendered together (common practice).
    *Check: review.*
- **Keyboard in lists:** Home and End beyond 5 entries, type-ahead beyond 7 (APG, listbox).
  *Check: test (end-to-end).*
- Choosing an entry does not submit the form (WCAG 3.2.2). *Check: test (end-to-end).*
- The label is always visible, never only the placeholder text (WCAG 3.3.2). *Check: test (axe,
  lint).*

## 4. Patterns users expect

**References:** Designers Italia, GOV.UK Design System, Nielsen's 10 heuristics. A rule without
a source of its own is common practice. Unless stated otherwise, these rules are checked in
**review**.

**Navigation and state.**

- Filters, sorting, page and open tab are in the URL. "Back" returns to where you were, and a
  shared link opens the same view.
- A click on the row opens the detail. Secondary actions, when more than two, go in a "⋯" menu.
- In the sidebar the current entry is highlighted; above the title of the inner pages are the
  breadcrumbs.

**Tables.**

- Sorting from the header, with the indicator of the direction.
- Search and filters above the table; pagination with the total ("1–25 of 132").
- Sticky header when the table scrolls.
- Empty states with an action.
- Multiple selection with a bulk action bar, which appears only when there is a selection.

**Forms.**

- Label above the field; the optional fields are marked (GOV.UK).
- On submit: a summary of the errors at the top, with links to the fields, and a message next to
  each field. The data entered is not lost (GOV.UK).
- The submit button stays enabled and shows the errors, instead of staying disabled without
  explanation (GOV.UK).
- Local formats: dates dd/mm/yyyy with a field that can be typed in, amounts "1.234,56 €",
  `autocomplete` attributes.
- A single submission: "Saving…" during the request.
- Long forms are split into one question per page or into titled sections, with a saved draft
  (GOV.UK).

**Outcomes and destructive actions.**

- Confirmation is asked only for destructive actions, with a button that says what it does
  ("Cancel the case", not "OK").
- Where possible, instead of a confirmation, "Undo" is offered for a few seconds.
- The outcome appears in a temporary notice that does not block, with `role="status"`
  (WCAG 4.1.3). *Check: test (end-to-end).*
- While loading, the skeleton of the page is shown.

**Session and search.**

- Before the session expires, a notice with "Stay signed in". A form in progress is not lost.
- Global search with Ctrl+K.

## 5. Accessibility

The bar is WCAG 2.2 AA, with the patterns of the WAI-ARIA Authoring Practices (APG).

**Modal (APG, dialog modal).** *Check: test (end-to-end for the focus and the keys, axe for the
name).*

- `showModal()`; the title is linked with `aria-labelledby`.
- Initial focus on the first field, or on a static element at the top with `tabindex="-1"` when
  the content is long.
- Tab and Shift+Tab stay inside the modal; Esc closes it; the focus returns to the element that
  opened it.
- "Cancel" has `formnovalidate`.
- `closedby` is not supported by Safari (MDN).

**Filterable box (APG, combobox).** *Check: test (end-to-end for the keyboard, focus, popover
and narrow viewports; axe for the ARIA attributes).*

- `role="combobox"`, `aria-expanded`, `aria-controls`, `aria-activedescendant`,
  `aria-autocomplete="list"`, with the options rendered in an anchored popover as
  `role="listbox"` and `role="option"`, keeping search, status announcements and
  combobox/listbox semantics intact. The focus stays on the field.
- Keyboard navigation and selection (arrows, Enter), closing with Esc, and focus management
  (focus stays on the field while moving through options and remains consistent when the popup
  closes).
- Usability on narrow screens (320 px, WCAG 1.4.10): the anchored popover stays within the
  available space and scrolls internally without horizontal scrolling.
- It is single choice: for multiple choice use a listbox with `aria-multiselectable`.
- The number of results is announced as a status message.
- If the flow offers "Create", any inline creation form expands only after that action, without
  breaking focus management or the combobox state.

**WCAG 2.2 AA criteria to watch:**

| Criterion | What it asks | Check |
| --- | --- | --- |
| 1.4.10 | the page works at a width of 320 px | test (end-to-end: no horizontal scrolling) |
| 2.1.2 | no keyboard trap | test (end-to-end) |
| 2.4.3 | a consistent focus order | test (end-to-end), review |
| 2.4.7 | the focus is always visible | review |
| 2.4.11 | the focus is not hidden by other elements | review |
| 2.5.8 | targets of at least 24×24 px | test (axe) |
| 3.2.2 | a choice does not submit the form | test (end-to-end) |
| 3.3.1, 3.3.2 | errors identified, labels present | test (axe, lint) |
| 3.3.7 | data already given is not asked for again | review |
| 4.1.2, 4.1.3 | name, role and value of the controls; status messages | test (axe, end-to-end) |

The European Accessibility Act concerns mostly the services to consumers: for a B2B management
application it is probably not an obligation, to be checked case by case.

## 6. Verification

What can be checked automatically goes in the project's CI; the reviewer judges the rest.

| Check | How | Covers |
| --- | --- | --- |
| `@axe-core/playwright` | a scan with modals and menus open, tags `wcag2a`, `wcag2aa`, `wcag21aa`, `wcag22aa` | names, ARIA, labels, contrast, targets; about 57% of the issues (Deque) |
| `eslint-plugin-jsx-a11y`, configuration `strict` | lint, with the components of the library mapped | labels, interactive elements, `autoFocus`; custom rules against the click on the backdrop in the modals with a form |
| end-to-end tests written by hand | they check that: a click outside the modal leaves it open; Esc on a modified form asks for confirmation; leaving the page warns; the focus enters, stays and returns; the modal does not scroll at 1366×768; the filterable box opens in an anchored popover without shifting surrounding content and works with the keyboard; at 320 px there is no horizontal scrolling | the rules that can be checked |
| review | the project's rules, HTML mockups (as visual and flow references, applying agreed UI/UX interaction rules), Nielsen's heuristics | the choice of the container, the thresholds against the real data, texts, hierarchy, interaction details |

The check with a screen reader is done by hand on the main views, before a release.

**Repeatable checklist for searchable selection fields (many results).** Run this check in an
end-to-end test and verify it in review whenever a searchable selection component is added or
changed:

- Open a searchable selection field populated with many results (enough to require scrolling) and
  filter the list.
- Check that adjacent rows and surrounding content remain in the same position (unchanged row
  height and layout coordinates) while the popup opens, filters, scrolls internally and closes,
  even inside a table with overflow or near the edges of the screen.
- Verify keyboard navigation and selection (arrows, Enter), closing with Esc, focus management,
  combobox/listbox semantics and status announcements, usability at 320 px, and—if "Create" is
  offered—that any inline creation form expands only after that action.
- Repeat the same check inside a modal dialog.

**HTML mockups and reaching implementers and reviewers.** When a project provides an HTML mockup,
use it as the visual and flow reference while applying the project's agreed UI/UX rules for
interaction details (for example, keeping searchable selection options in an anchored popover even
if a static mockup renders them inline).

Because this guide is not read by devloop and never enters a prompt, a project makes this criterion
and its UI rules reach both implementers and reviewers by placing them in its own UI instructions
document, named by a `[[prompts.conditional]]` group
([guide](guide.md#instructions-for-one-part-of-the-project),
[reference](reference.md#conditional-instructions)), and marking each verifiable rule with
`Verification: <how>` (or `Verifica: <how>`, [Verifiable rules](reference.md#verifiable-rules)):

```toml
[[prompts.conditional]]
name = "web"
instructions = ['`web/UI.md`']
visual = true
labels = ["area:web"]
paths = ["web/**"]
```

In `web/UI.md`, each rule marked with `Verification: <how>` becomes a verifiable rule that
implementers follow and reviewers can cite as a blocking finding:

```markdown
- A searchable selection field opens its options in an anchored popover out of the layout flow,
  with bounded height and internal scrolling, keeping adjacent rows, page and modal positions
  stable when opened, filtered, scrolled or closed.
  Verification: end-to-end test with many results on a page and inside a modal
- When the project provides an HTML mockup, use it as the visual and flow reference while applying
  the agreed UI/UX interaction rules (including anchored popovers for searchable selection fields).
  Verification: review against the mockup and the project UI rules, plus end-to-end test for interactive behaviour
```

## 7. Skills, activation per task and cost

- **Activation per task.** The rules are needed only when the work touches the interface, and
  devloop decides it, not the model (#1073).
- **Skills.** Of a skill the model sees only the name and the description, and uses it if it
  decides to. The turns ignore the skills of the checkout: a skill would have to be installed for
  the agent user.

| Skill | What it does | Status |
| --- | --- | --- |
| web-design-guidelines by Vercel (MIT) | review of the interface code, with file and line | out for now, a future option for the reviewer (decision of the operator of 2026-12-14) |
| frontend-design by Anthropic | generates designs, does not review | not suitable |
| accessibility-review and design-critique by Anthropic | WCAG 2.1 audit, meant for Figma or a URL | not suitable for the turns |
| web-quality-skills by Addy Osmani (MIT) | WCAG 2.2 with Lighthouse or axe | to be evaluated |

- **Cost.**
  - With the cache of the APIs (a write at about 1.25 times the normal price, a read at about 0.1
    times, a lifetime of 5 minutes), 3,000 tokens of rules in a turn of 50 steps cost about as
    much as 18,000 normal tokens.
  - Between one turn and the next the cache helps little, because the prompt soon changes.
  - The real cost is the distraction of the model: this is why the rules enter only when they are
    needed, and are short and checkable.

## 8. Sources

- [NN/g, Modal & Nonmodal Dialogs](https://www.nngroup.com/articles/modal-nonmodal-dialog/);
  [Accidental Overlay Dismissal](https://www.nngroup.com/articles/accidental-overlay-dismissal/);
  [Infinite Scrolling](https://www.nngroup.com/articles/infinite-scrolling-tips/);
  [10 Usability Heuristics](https://www.nngroup.com/articles/ten-usability-heuristics/)
- [Atlassian, Modal dialog](https://atlassian.design/components/modal-dialog/usage)
- [Carbon, Modal](https://carbondesignsystem.com/components/modal/usage) and
  [Data table](https://carbondesignsystem.com/components/data-table/usage/)
- [Primer, Dialog](https://primer.style/product/components/dialog/guidelines) and
  [SelectPanel](https://primer.style/product/components/select-panel)
- [Fluent 2, Dialog](https://fluent2.microsoft.design/components/web/react/core/dialog/usage)
- [Cloudscape, Unsaved changes](https://cloudscape.design/patterns/general/unsaved-changes/)
- [Smashing Magazine, Modal or separate page](https://www.smashingmagazine.com/2026/03/modal-separate-page-ux-decision-tree/)
- [USWDS, Select](https://designsystem.digital.gov/components/select/);
  [GOV.UK Design System](https://design-system.service.gov.uk/);
  [Designers Italia](https://designers.italia.it/)
- [PatternFly, Dual list selector](https://www.patternfly.org/components/dual-list-selector/design-guidelines)
- [WAI-ARIA APG: dialog](https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/),
  [combobox](https://www.w3.org/WAI/ARIA/apg/patterns/combobox/),
  [listbox](https://www.w3.org/WAI/ARIA/apg/patterns/listbox/);
  [WCAG 2.2](https://www.w3.org/TR/WCAG22/)
- [MDN, dialog](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/dialog)
- [Playwright, Accessibility testing](https://playwright.dev/docs/accessibility-testing);
  [Deque, coverage of the automated tests](https://www.deque.com/automated-accessibility-coverage-report/)
- [Vercel, Web Interface Guidelines](https://github.com/vercel-labs/web-interface-guidelines)
