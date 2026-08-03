# web-console

Front-end for the control-plane web console.

This directory is the drop point for the existing UI assets (pages,
components, CSS) that already exist outside the repo. Once the contents
are copied in we will:

1. Preserve the existing design language (colors, typography, layout
   primitives, component styles).
2. Refactor the structure to match the page inventory in
   [`docs/web-console/web-console-pages.md`](../docs/web-console/web-console-pages.md) — 12
   sections, 48 pages, MVP subset of 7.
3. Wire each page to the shipped gateway endpoints documented in
   [`docs/web-console/web-console-api-plan.md`](../docs/web-console/web-console-api-plan.md)
   (Phases A–D, all landed).

Nothing else in the repo depends on this folder yet; it is safe to
overwrite freely during the initial copy-in.
