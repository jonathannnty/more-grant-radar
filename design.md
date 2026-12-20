# Provider Grant Radar design tokens

I measured the reference in Chromium with `getComputedStyle()` at 1440 × 900 and 390 × 844. The white content sections provide the dashboard surface and typography reference. The homepage hero provides the brand accent and display hierarchy. [MORE Therapy homepage](https://moretherapy.com/)

## Palette

| Role | MORE reference, computed | Provider token |
| --- | --- | --- |
| Content canvas and panels | White `rgb(255, 255, 255)` | `--background`, `--surface` · `oklch(1 0 0)` |
| Heading and grant title | `rgb(17, 25, 40)` | `--ink` · `oklch(0.214 0.032 262)` |
| Reading text and labels | `rgb(55, 65, 81)` for body | `--muted` · `oklch(0.373 0.031 260)` |
| MORE accent | `rgb(216, 10, 218)` | `--brand` · `oklch(0.622 0.283 328)` |
| Filled and quiet interactions | Magenta fills with a white label on the certification action | `--primary` · `oklch(0.598 0.269 328)`. Hover `oklch(0.555 0.247 328)`, active `oklch(0.515 0.222 328)`, accent text `oklch(0.54 0.228 328)` |
| Hover, selected row and Strong match | Brand hue from the homepage accent | `--tint` · `oklch(0.977 0.017 328)`, `--selected` · `oklch(0.959 0.031 328)`, `--badge-tint` · `oklch(0.942 0.041 328)` |
| Control and section rules | 1px `rgb(243, 244, 246)` on the step marker. White content sections have no shadow. Step markers have a `0 1px 2px` shadow at 5% black. | `--line` · `oklch(0.214 0.032 262 / 0.15)`, `--control-border` · `oklch(0.26 0.027 262 / 0.56)`. White dashboard surfaces use 1px alpha borders with no shadows. |

The homepage body has a warm fallback and the hero has a dark canvas. The dashboard uses the white content surface throughout, with the existing status palette retained. The filled action uses the deeper magenta shade to give its white label at least 4.5:1 contrast.

## Type, shape and space

| Role | MORE reference, computed | Provider token or layout |
| --- | --- | --- |
| Font | `Inter, sans-serif` declared. The homepage stylesheet imports Inter from Google Fonts, although the browser audit displayed a fallback. | The provider page serves the homepage’s Inter Latin WOFF2 locally, with `Arial, sans-serif` as a fallback. The font’s SIL Open Font License ships alongside it. |
| Page title | Desktop hero 85px/110.5px, mobile 48px/62.4px, weight 800 and tracking −0.02em | `--type-page` · 32px to 48px, weight 800, line height 1.12 and tracking −0.02em |
| Detail title | White content heading 28px/35px, bold emphasis 700 and tracking −0.02em | `--type-detail` · 24px to 28px, weight 700, line height 1.25 |
| Reading / list type | Body 16px/24px. Smaller white-section heading 20px/25px at 700. | `--type-body` · 16px/24px. Grant cards 16px/21px at 700, controls 14px/20px, metadata 13px/18px |
| Radius and targets | Certification action 6px radius, 53px tall on desktop, 48px on mobile. Step markers are pills. | `--radius` · 12px for frames, `--radius-control` · 8px, `--radius-badge` · 6px, `--target-size` · 48px |
| Containers | White section 1280px usable width at 1440px and 358px at 390px. Hero max-width 1061px. Desktop logo starts at x=104px, mobile at x=24px. | `--content-max` · 1280px, with a 16px minimum page gutter shared by the wordmark, main content, and footer. |
| Section rhythm | White section padding 120px block, 80px inline desktop and 16px inline mobile. Hero groups use 22px desktop and 24px mobile gaps. | `--section-gap` and `--panel-inset` use 24px for the split view and 16px for the stacked view. Filter and detail content use a 16px block inset. Grant rows use 12px block insets for scanning. |

## Section mapping

| Reference rhythm | Provider section |
| --- | --- |
| Wordmark and single action in the top bar | MORE logo, Grant Radar label and official website link |
| Display heading followed by reading text | Left-aligned page title, short explanation and radar update date |
| Action padding and content grid | Native filters, then results and detail at desktop widths. On mobile the same content flows in one column. |
| White content with a bold heading and focused call to action | Sticky grant header with timing, match, and the application action. Full title, fit, and requirements follow in the detail body. |

The provider workflow carries over the local favicon, restrained Octicons, compact grant results, and the existing filter and matching logic. The homepage hero art, animation, statistics, testimonials, and marketing navigation stay out of the dashboard.

The provider link preview uses the official wordmark, the white canvas, and MORE magenta in a 1200 × 630 PNG. It is referenced by the page’s share metadata.

## Rendered comparison

I compared the homepage hero and white content section with the provider landing and selected-grant views at identical viewport sizes.

| Check | Desktop · 1440 × 900 | Mobile · 390 × 844 |
| --- | --- | --- |
| Alignment | White content width is 1280px in both. The dashboard logo starts at x=80px, on the same edge as the title, filters, and footer. | The dashboard uses x=16px for the wordmark and the white content column. The reference wordmark starts at x=24px. |
| Vertical rhythm | The homepage white section uses 120px block padding. The dashboard uses 24px between the header, introduction, filters, results, and footer. | The dashboard reduces those gaps to 16px in the stacked layout, alongside 16px insets for the filters and both panels. |
| Hierarchy | Homepage display 85px, white content heading 28px. Dashboard title 48px, selected grant heading 28px. | Homepage display 48px, white content heading 28px. Dashboard title 32px, selected grant heading 24px. Reading text is 16px/24px in the dashboard at both sizes. |
| Contrast on white | Homepage heading/body 17.59:1 and 10.31:1. Dashboard heading/body 17.58:1 and 10.31:1. | Same color pairs as desktop. The dashboard application action has 4.62:1 contrast for its white label. |

At 320px, the header stays on one row, the application deadline stays on one line for the checked grant, and the page has no horizontal overflow. Keyboard confirmation, matching badges, filtering, copied deep links, and the sticky detail header were checked at all three widths.
