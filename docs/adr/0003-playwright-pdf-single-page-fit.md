# Playwright Chromium PDF rendering with verified 1-page fit

Every tailored resume must render cleanly on white paper with black text and fit 100% onto a single page, while neither `pango` (for WeasyPrint) nor LibreOffice is installed on this machine. We chose Playwright Chromium (`page.pdf()`) over WeasyPrint and LibreOffice so we reuse the Stage 5 browser runtime and can programmatically inspect DOM height/page count to adjust density, margins, and bullet count until a 1-page fit is guaranteed.
