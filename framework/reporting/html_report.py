"""Self-contained HTML report generator.

Why we build our own instead of using Allure
--------------------------------------------
Allure is excellent, but it needs a Java runtime plus a separate CLI step, and it emits a
*folder* of files rather than one artefact you can email or attach to a Jira ticket. We
want a single ``report.html`` that opens anywhere with no tooling, so screenshots are
inlined as base64 and all CSS ships in the file.

The tradeoff is honest: base64 screenshots make the file large. Set ``--screenshots
on-failure`` for big suites.
"""
from __future__ import annotations

import html
import json
import time
from typing import Any

#: Bumped whenever the template changes in a way that makes already-generated report.html
#: files stale. The Studio compares this against the <meta> tag in a stored report and
#: re-renders from report.json when it is behind, so old runs pick up new styling (such as
#: the print stylesheet) without needing to be re-run.
TEMPLATE_VERSION = 7

# OpenWallet's own design tokens, read from the live portal's :root CSS variables.
TOKENS = """
  --orange-gradient-start:#ffbb07; --orange-gradient-end:#ef1a23;
  --orange-50:#fff7f3; --orange-100:#ffe5d5; --orange-200:#fed7aa;
  --orange-300:#f08b6d; --orange-400:#ea5e22; --red-400:#ef1a23;
  --grey-50:#ffffff; --grey-100:#f7f7f7; --grey-200:#eaeaea; --grey-300:#D1D3D4;
  --grey-400:#BBBCBD; --grey-500:#939598; --grey-600:#6c7073; --grey-700:#4a4a4a;
  --grey-800:#353333; --grey-900:#000000;
  --green-50:#dcfce7; --green-400:#16a34a; --green-500:#15803d;
  --blue-50:#edf2fe; --blue-300:#2c4fa9;
  --border:#eaeaea; --border-light:#f0f0f0; --muted-bg:#f8fafc;
  --radius-sm:6px; --radius-md:8px; --radius-lg:10px; --radius-pill:9999px;
  --shadow-card:0 4px 12px rgba(0,0,0,.1);
  --space-1:4px; --space-2:8px; --space-3:12px; --space-4:16px; --space-5:20px; --space-6:24px;
  --text-xs:12px; --text-sm:14px; --text-base:16px; --text-lg:18px; --text-xl:20px; --text-2xl:24px;
"""

CSS = """
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--grey-100);color:var(--grey-800);
     font:400 var(--text-sm)/1.55 Outfit,system-ui,-apple-system,"Segoe UI",sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:var(--space-6) var(--space-4) 64px}
h1,h2,h3,h4,h5{margin:0;font-weight:600;letter-spacing:-.01em}
a{color:var(--blue-300)}
:focus-visible{outline:2px solid var(--orange-400);outline-offset:2px;border-radius:4px}

/* ---------------------------------------------------------------- hero */
.hero{background:var(--grey-50);border:1px solid var(--border);border-radius:var(--radius-lg);
      padding:var(--space-6);margin-bottom:var(--space-4);position:relative}
.hero:before{content:"";position:absolute;inset:0 0 auto;height:4px;border-radius:var(--radius-lg) var(--radius-lg) 0 0;
      background:linear-gradient(90deg,var(--orange-gradient-start),var(--orange-gradient-end))}
.brand{display:flex;align-items:center;gap:var(--space-2);margin-bottom:var(--space-4)}
.brand-mark{font-weight:700;font-size:var(--text-lg);letter-spacing:-.02em}
.brand-mark .p{color:var(--grey-800)}.brand-mark .n{color:var(--orange-400)}
.hero h1{font-size:var(--text-2xl);margin-bottom:var(--space-1)}
.hero .sub{color:var(--grey-600);font-size:var(--text-sm)}
#p10-download-pdf{position:absolute;top:var(--space-5);right:var(--space-5);
  background:linear-gradient(90deg,var(--orange-gradient-start),var(--orange-gradient-end));
  color:#fff;border:0;border-radius:var(--radius-pill);padding:9px 18px;font:600 var(--text-xs) Outfit,sans-serif;
  cursor:pointer;box-shadow:var(--shadow-card)}
#p10-download-pdf:hover{filter:brightness(1.06)}
#p10-download-pdf:disabled{opacity:.6;cursor:progress}
.meta{display:flex;flex-wrap:wrap;gap:var(--space-2);margin-top:var(--space-4)}
.chip{background:var(--grey-100);border:1px solid var(--border);border-radius:var(--radius-pill);
      padding:4px 12px;font-size:var(--text-xs);color:var(--grey-600)}
.chip b{color:var(--grey-800);font-weight:600}
.notice{margin-top:var(--space-4);padding:12px 14px;border-radius:var(--radius-md);
        border-left:4px solid #d97706;background:#fffbeb;color:#92400e;font-size:var(--text-xs)}

/* ---------------------------------------------------------- verdict band */
.verdict{display:flex;align-items:center;gap:var(--space-4);padding:var(--space-5) var(--space-6);
   border-radius:var(--radius-lg);margin-bottom:var(--space-4);border:1px solid var(--border);
   background:var(--grey-50)}
.verdict.is-bad{background:#fef2f2;border-color:#fecaca}
.verdict.is-good{background:#f0fdf4;border-color:#bbf7d0}
.verdict .face{font-size:34px;line-height:1}
.verdict .say{font-size:var(--text-xl);font-weight:600}
.verdict.is-bad .say{color:#b91c1c}
.verdict.is-good .say{color:var(--green-500)}
.verdict .because{color:var(--grey-600);font-size:var(--text-xs);margin-top:2px}

/* ------------------------------------------------------------- scoreboard */
/* Seven cards, and the pass-rate one is worth two, so eight units. Four columns divide
   that into two clean rows; auto-fit gave six per row and left "Skipped" stranded on a
   line of its own with half the page empty beside it. */
.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));
       gap:var(--space-3);margin-bottom:var(--space-4)}
.card{background:var(--grey-50);border:1px solid var(--border);border-radius:var(--radius-lg);
      padding:var(--space-4);text-align:left;font:inherit;cursor:pointer;transition:.12s}
.card:hover{transform:translateY(-1px);box-shadow:var(--shadow-card)}
.card[aria-pressed=true]{border-color:var(--grey-800);box-shadow:0 0 0 2px var(--grey-800) inset}
.card .label{font-size:11px;text-transform:uppercase;letter-spacing:.7px;color:var(--grey-600);font-weight:600}
.card .value{font-size:28px;font-weight:700;line-height:1.15;margin-top:2px}
.card .note{font-size:11px;color:var(--grey-500);margin-top:2px}
.card.ok .value{color:var(--green-500)}
.card.bad .value{color:var(--red-400)}
.card.known .value{color:#b45309}
.card.gap .value{color:#7c3aed}
.card.warn .value{color:var(--grey-600)}
.card.rate{grid-column:span 2}
.card.rate .note{margin-top:8px;line-height:1.5}
.bar{height:7px;border-radius:var(--radius-pill);background:var(--grey-200);margin-top:10px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:var(--radius-pill);
       background:linear-gradient(90deg,var(--orange-gradient-start),var(--orange-gradient-end))}

/* -------------------------------------------------------------- the legend */
.legend-wrap{margin-bottom:var(--space-4)}
.legend-wrap>summary{cursor:pointer;list-style:none;display:inline-flex;align-items:center;
  gap:6px;font-size:var(--text-xs);color:var(--grey-600);padding:6px 12px;
  border:1px solid var(--border);border-radius:var(--radius-pill);background:var(--grey-50)}
.legend-wrap>summary::-webkit-details-marker{display:none}
.legend-wrap>summary:hover{background:var(--grey-100)}

/* ------------------------------------------------------- coverage + legend */
.coverage{display:flex;flex-wrap:wrap;align-items:center;gap:var(--space-5);
  background:var(--grey-50);border:1px solid var(--border);border-radius:var(--radius-lg);
  padding:var(--space-4) var(--space-5);margin-bottom:var(--space-4)}
.coverage .n{font-size:22px;font-weight:700;line-height:1.1}
.coverage .k{font-size:11px;text-transform:uppercase;letter-spacing:.7px;color:var(--grey-600);
  font-weight:600}
.coverage .what{flex:1 1 230px;min-width:200px;font-size:var(--text-xs);color:var(--grey-600)}
.legend{background:var(--grey-50);border:1px solid var(--border);border-radius:var(--radius-lg);
  padding:var(--space-4) var(--space-5);margin-bottom:var(--space-4)}
.legend h3{font-size:var(--text-xs);text-transform:uppercase;letter-spacing:.7px;
  color:var(--grey-600);margin-bottom:var(--space-3)}
.legend dl{display:grid;grid-template-columns:auto 1fr;gap:8px var(--space-3);margin:0;
  align-items:start}
.legend dt{margin:0}
.legend dd{margin:0;font-size:var(--text-xs);color:var(--grey-700);line-height:1.5}

/* --------------------------------------------------------------- toolbar */
.toolbar{position:sticky;top:0;z-index:30;display:flex;flex-wrap:wrap;gap:var(--space-2);
  align-items:center;background:var(--grey-50);border:1px solid var(--border);
  border-radius:var(--radius-lg);padding:10px var(--space-4);margin-bottom:var(--space-4);
  box-shadow:0 2px 10px rgba(0,0,0,.05)}
.toolbar input{flex:1 1 220px;min-width:160px;border:1px solid var(--border);border-radius:var(--radius-pill);
  padding:8px 14px;font:inherit;font-size:var(--text-xs)}
.filters{display:flex;flex-wrap:wrap;gap:6px}
.fbtn{border:1px solid var(--border);background:var(--grey-50);border-radius:var(--radius-pill);
  padding:6px 13px;font:600 var(--text-xs) Outfit,sans-serif;color:var(--grey-700);cursor:pointer}
.fbtn:hover{background:var(--grey-100)}
.fbtn[aria-pressed=true]{background:var(--grey-800);color:#fff;border-color:var(--grey-800)}
/* The chips carry the counts, so they are the scoreboard and the way to act on it at the
   same time. Seven cards saying the same numbers sat above them doing only the first. */
.fbtn b{font-weight:700;margin-left:5px}
.fbtn.has-bad b{color:var(--red-400)}
.fbtn[aria-pressed=true] b{color:#fff}
.verdict .counts{margin-top:6px;font-size:var(--text-xs);color:var(--grey-700)}
.verdict .counts b{color:var(--grey-800)}
.tbtn{border:1px solid var(--border);background:var(--grey-50);border-radius:var(--radius-pill);
  padding:6px 13px;font:500 var(--text-xs) Outfit,sans-serif;color:var(--grey-600);cursor:pointer}
.counting{font-size:var(--text-xs);color:var(--grey-500);margin-left:auto}

/* -------------------------------------------------------- what failed box */
.triage{background:var(--grey-50);border:1px solid #fecaca;border-left:4px solid var(--red-400);
  border-radius:var(--radius-lg);padding:var(--space-5);margin-bottom:var(--space-4)}
.triage h2{font-size:var(--text-base);color:#b91c1c;margin-bottom:var(--space-1)}
.triage p.lede{font-size:var(--text-xs);color:var(--grey-600);margin:0 0 var(--space-3)}
.triage ol{margin:0;padding-left:20px}
.triage li{margin-bottom:10px;font-size:var(--text-xs)}
.triage li b{font-size:var(--text-sm)}
.triage a{text-decoration:none;color:var(--grey-800);font-weight:600}
.triage a:hover{text-decoration:underline}
.triage .where{color:var(--grey-600);display:block;margin-top:1px}
.triage .why{color:#b91c1c;display:block;margin-top:2px}

/* ------------------------------------------------------------ module table */
.section{font-size:var(--text-base);margin:var(--space-6) 0 var(--space-3)}
table.modules{width:100%;border-collapse:collapse;background:var(--grey-50);
  border:1px solid var(--border);border-radius:var(--radius-lg);overflow:hidden;font-size:var(--text-xs)}
table.modules th{text-align:left;padding:10px 14px;background:var(--grey-100);
  font-size:11px;text-transform:uppercase;letter-spacing:.6px;color:var(--grey-600)}
table.modules td{padding:10px 14px;border-top:1px solid var(--border-light)}
table.modules tr:hover td{background:var(--grey-100)}

/* ------------------------------------------------------------------ case */
.case{background:var(--grey-50);border:1px solid var(--border);border-radius:var(--radius-lg);
      margin-bottom:var(--space-3);overflow:hidden}
.case>summary{display:flex;align-items:center;gap:var(--space-3);padding:14px var(--space-4);
      cursor:pointer;list-style:none;user-select:none}
.case>summary::-webkit-details-marker{display:none}
.case>summary:hover{background:var(--grey-100)}
.case .caret{color:var(--grey-400);transition:transform .15s;flex:none;font-size:11px}
.case[open] .caret{transform:rotate(90deg)}
.case .tid{font:600 11px ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--grey-800);
      color:#fff;border-radius:var(--radius-sm);padding:3px 7px;flex:none}
.case .cname{font-weight:600;flex:1;min-width:0}
.case .cmod{display:block;font-weight:400;font-size:11px;color:var(--grey-500);margin-top:1px}
.case .tally{display:flex;gap:5px;flex:none}
.case-body{border-top:1px solid var(--border-light)}

/* ----------------------------------------------------------------- check */
/* Jumping to a check puts it at the top of the viewport, which is where the sticky
   toolbar lives -- so without this the check's own title lands underneath it. */
.case,.check{scroll-margin-top:72px}
.check{border-bottom:1px solid var(--border-light)}
.check:last-child{border-bottom:0}
.check>summary{display:flex;align-items:center;gap:var(--space-3);padding:11px var(--space-4) 11px 44px;
      cursor:pointer;list-style:none;position:relative}
.check>summary::-webkit-details-marker{display:none}
.check>summary:hover{background:var(--grey-100)}
.check .st{position:absolute;left:var(--space-4);font-size:13px;width:16px;text-align:center}
.check .sname{flex:1;min-width:0;font-size:var(--text-sm)}
.check .dur{color:var(--grey-500);font-size:11px;flex:none;font-variant-numeric:tabular-nums}
.check-body{padding:0 var(--space-4) var(--space-5) 44px;background:var(--muted-bg)}
.check.failed>summary{background:#fef2f2}
.check.failed>summary:hover{background:#fee2e2}
.check.failed .sname{font-weight:600;color:#b91c1c}
.check.known>summary{background:#fffbeb}
.check.known .sname{color:#92400e}
.check.gap>summary{background:#faf5ff}
.check.gap .sname{color:#6b21a8}
.check.skipped .sname{color:var(--grey-500)}

/* status pills, icon + word, never colour alone */
.pill{display:inline-flex;align-items:center;gap:5px;border-radius:var(--radius-pill);
  padding:3px 10px;font-size:11px;font-weight:600;white-space:nowrap;border:1px solid transparent}
.pill.passed{background:var(--green-50);color:var(--green-500);border-color:#bbf7d0}
.pill.failed,.pill.error{background:#fee2e2;color:#b91c1c;border-color:#fecaca}
.pill.known{background:#fef3c7;color:#92400e;border-color:#fde68a}
.pill.gap{background:#f3e8ff;color:#6b21a8;border-color:#e9d5ff}
.pill.skipped{background:var(--grey-100);color:var(--grey-600);border-color:var(--border)}
.pill.pri{background:var(--blue-50);color:var(--blue-300);border-color:#c7d7fb}

/* ---------------------------------------------------------- failure panel */
.fail{background:var(--grey-50);border:1px solid #fecaca;border-left:4px solid var(--red-400);
  border-radius:var(--radius-md);padding:var(--space-4);margin:var(--space-4) 0}
.fail.known{border-color:#fde68a;border-left-color:#d97706}
/* A skip is neither a failure nor a defect. Borrowing the amber of a known defect said it
   was one; grey says "this did not run" without implying anything is broken. */
.fail.skipped-panel{border-color:var(--border);border-left-color:var(--grey-400)}
.fail.skipped-panel h4{color:var(--grey-600)}
.fail h4{font-size:var(--text-xs);text-transform:uppercase;letter-spacing:.6px;color:#b91c1c;
  margin-bottom:var(--space-2)}
.fail.known h4{color:#92400e}
.fail .where{font-size:var(--text-base);font-weight:600;margin-bottom:var(--space-2)}
.fail .msg{white-space:pre-wrap;word-break:break-word;font:12px/1.6 ui-monospace,SFMono-Regular,Menlo,monospace;
  background:var(--grey-100);border:1px solid var(--border);border-radius:var(--radius-sm);
  padding:12px;margin:var(--space-2) 0}
.fail .layer{display:inline-block;font-size:11px;font-weight:600;border-radius:var(--radius-pill);
  padding:3px 10px;background:var(--grey-100);color:var(--grey-700);border:1px solid var(--border)}
.fail ul{margin:var(--space-2) 0 0;padding-left:20px;font-size:var(--text-xs);color:var(--grey-700)}
.fail h5{font-size:11px;text-transform:uppercase;letter-spacing:.6px;color:var(--grey-600);
  margin:var(--space-3) 0 var(--space-1)}

/* ----------------------------------------------------------------- steps */
.steps{list-style:none;margin:var(--space-3) 0 0;padding:0;counter-reset:s}
.steps li{position:relative;padding:0 0 var(--space-4) 30px;border-left:2px solid var(--border);
  margin-left:7px}
.steps li:last-child{border-left-color:transparent;padding-bottom:0}
.steps li:before{counter-increment:s;content:counter(s);position:absolute;left:-11px;top:0;
  width:20px;height:20px;border-radius:50%;background:var(--grey-50);border:2px solid var(--border);
  font-size:10px;font-weight:700;color:var(--grey-600);display:flex;align-items:center;justify-content:center}
.steps li.passed:before{border-color:var(--green-400);color:var(--green-500)}
.steps li.failed:before{content:"!";border-color:var(--red-400);background:var(--red-400);color:#fff}
.steps li.failed{border-left-color:var(--red-400)}
.step-head{display:flex;align-items:baseline;gap:var(--space-2)}
.step-title{font-weight:600;font-size:var(--text-xs)}
.steps li.failed .step-title{color:#b91c1c}
.step-flag{font-size:10px;font-weight:700;letter-spacing:.5px;color:#fff;background:var(--red-400);
  border-radius:var(--radius-sm);padding:1px 6px}
.step-url{font:11px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--grey-500);
  margin-top:2px;word-break:break-all}
.shot{margin-top:var(--space-2);border:1px solid var(--border);border-radius:var(--radius-md);
  overflow:hidden;background:var(--grey-100);cursor:zoom-in;max-width:560px;position:relative}
.shot img{display:block;width:100%;height:auto}
.shot:after{content:"Click to enlarge";position:absolute;right:6px;bottom:6px;font-size:10px;
  background:rgba(0,0,0,.62);color:#fff;border-radius:var(--radius-sm);padding:2px 7px}
.shot-note{font-size:11px;color:var(--grey-600);margin-top:4px}

/* -------------------------------------------------------------- evidence */
.evidence{margin-top:var(--space-4)}
.ev-item{border:1px solid var(--border);border-radius:var(--radius-md);margin-bottom:var(--space-2);
  background:var(--grey-50);overflow:hidden}
.ev-item>summary{cursor:pointer;padding:9px var(--space-3);font-size:var(--text-xs);font-weight:600;
  color:var(--grey-700);list-style:none;display:flex;align-items:center;gap:var(--space-2)}
.ev-item>summary::-webkit-details-marker{display:none}
.ev-item>summary:hover{background:var(--grey-100)}
.ev-item .count{font-weight:400;color:var(--grey-500)}
pre.block{margin:0;padding:12px var(--space-3);background:#1e1e21;color:#e6e6e6;
  font:11px/1.65 ui-monospace,SFMono-Regular,Menlo,monospace;white-space:pre-wrap;
  word-break:break-word;max-height:380px;overflow:auto}
pre.block.light{background:var(--grey-100);color:var(--grey-800);border-top:1px solid var(--border)}

/* ----------------------------------------------------------------- intent */
.intent{background:var(--grey-50);border:1px solid var(--border);border-radius:var(--radius-md);
  padding:var(--space-3) var(--space-4);margin-top:var(--space-3);font-size:var(--text-xs)}
.intent h5{font-size:11px;text-transform:uppercase;letter-spacing:.6px;color:var(--grey-600);
  margin:0 0 var(--space-1)}
.intent p{margin:0 0 var(--space-2);color:var(--grey-700)}
.intent ul{margin:0;padding-left:18px;color:var(--grey-700)}
.intent .prompt{white-space:pre-wrap;background:var(--grey-100);border-radius:var(--radius-sm);
  padding:10px;color:var(--grey-700);margin-top:var(--space-1)}

.empty{background:var(--grey-50);border:1px dashed var(--border);border-radius:var(--radius-lg);
  padding:40px;text-align:center;color:var(--grey-500)}
.nothing{display:none;background:var(--grey-50);border:1px dashed var(--border);
  border-radius:var(--radius-lg);padding:34px;text-align:center;color:var(--grey-500);font-size:var(--text-sm)}
footer{margin-top:40px;text-align:center;color:var(--grey-500);font-size:11px}

/* --------------------------------------------------------------- lightbox */
#lb{position:fixed;inset:0;z-index:100;background:rgba(0,0,0,.86);display:none;
  align-items:center;justify-content:center;padding:28px;cursor:zoom-out}
#lb.on{display:flex}
#lb img{max-width:100%;max-height:100%;border-radius:var(--radius-md);box-shadow:0 10px 40px rgba(0,0,0,.5)}
#lb .x{position:absolute;top:16px;right:22px;color:#fff;font-size:30px;line-height:1;
  background:none;border:0;cursor:pointer}

@media (max-width:900px){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:720px){
  .wrap{padding:var(--space-4) var(--space-3) 48px}
  .card.rate{grid-column:span 2}
  .toolbar{position:static}
  .check>summary{padding-left:38px}
  .check-body{padding-left:var(--space-3)}
  #p10-download-pdf{position:static;margin-bottom:var(--space-3)}
}
"""

# --------------------------------------------------------------------------- print
# Paper is not a screen. Four things go wrong if you print a web page untouched, and each
# one is a correctness problem rather than a cosmetic one:
#
#   1. Collapsed <details> print as a single line, so passed tests lose all their evidence.
#      CSS cannot force them open, so a beforeprint handler does it (see SCRIPT).
#   2. Elements with `overflow:auto; max-height:...` silently CLIP on paper. The prompt
#      block, the error traceback and the run log all use that on screen, so in print they
#      must expand fully or content vanishes without any indication it was there.
#   3. Backgrounds and colours are dropped by default. Without print-color-adjust the
#      status pills, the brand gradient and the pass/fail colours all print white.
#   4. Page breaks land mid-screenshot and mid-step unless told otherwise.
PRINT_CSS = """
@page{margin:14mm 12mm}
@media print{
  /* The PDF is the artefact that gets attached to a ticket or emailed, so it has to carry
     the evidence rather than a page of collapsed summaries. Everything opens, the
     interactive furniture goes, and nothing is allowed to break across a page in the
     middle of a failure. */
  body{background:#fff}
  .wrap{max-width:none;padding:0}
  .no-print,.toolbar,.shot:after,#lb{display:none !important}
  details{break-inside:avoid}
  details>summary{list-style:none}
  .case,.check,.fail,.steps li,.ev-item{break-inside:avoid}
  .case{box-shadow:none;border-color:#ddd}
  .hero,.card,.case,.triage,table.modules{box-shadow:none}
  .check-body,.intent{background:#fff}
  pre.block{background:#f4f4f5;color:#1a1a1a;border:1px solid #ddd;max-height:none;overflow:visible}
  .shot{max-width:460px;break-inside:avoid}
  .section{break-after:avoid}
  a{text-decoration:none;color:inherit}
  /* Colour survives a greyscale printer because every state also carries a word. */
}
"""

SCRIPT = """
/* ---------------------------------------------------------------- filtering
   Every number on the scoreboard is a button, and so is every chip. Showing somebody
   "12 failed" and making them scroll two hundred passing checks to find them is the
   single most annoying thing a report can do. */
(function () {
  var state = {filter: 'all', q: ''};
  var checks = Array.prototype.slice.call(document.querySelectorAll('.check'));
  var cases = Array.prototype.slice.call(document.querySelectorAll('.case'));
  var counting = document.getElementById('counting');
  var nothing = document.getElementById('nothing');
  var search = document.getElementById('q');

  function matches(el) {
    var outcome = el.getAttribute('data-outcome') || '';
    if (state.filter === 'bad' && outcome !== 'failed') return false;
    if (state.filter !== 'all' && state.filter !== 'bad' && outcome !== state.filter) return false;
    if (state.q && (el.getAttribute('data-text') || '').indexOf(state.q) === -1) return false;
    return true;
  }

  function apply() {
    var shown = 0;
    checks.forEach(function (c) {
      var ok = matches(c);
      c.hidden = !ok;
      if (ok) shown++;
      /* Open what the reader asked to see. Hunting for the one failure inside a filtered
         list, and still having to click it, is the same annoyance one layer down. */
      if (ok && (state.filter !== 'all' || state.q)) c.open = true;
    });
    cases.forEach(function (group) {
      var any = group.querySelectorAll('.check:not([hidden])').length;
      group.hidden = !any;
      if (any && (state.filter !== 'all' || state.q)) group.open = true;
    });
    counting.textContent = shown + (shown === 1 ? ' check shown' : ' checks shown');
    nothing.style.display = shown ? 'none' : 'block';
  }

  document.querySelectorAll('[data-filter]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var want = btn.getAttribute('data-filter');
      state.filter = (state.filter === want && want !== 'all') ? 'all' : want;
      document.querySelectorAll('[data-filter]').forEach(function (b) {
        b.setAttribute('aria-pressed', String(b.getAttribute('data-filter') === state.filter));
      });
      apply();
    });
  });

  if (search) {
    search.addEventListener('input', function () {
      state.q = search.value.trim().toLowerCase();
      apply();
    });
  }

  var expand = document.getElementById('expandAll');
  var collapse = document.getElementById('collapseAll');
  if (expand) expand.addEventListener('click', function () {
    document.querySelectorAll('.case,.check').forEach(function (d) { d.open = true; });
  });
  if (collapse) collapse.addEventListener('click', function () {
    document.querySelectorAll('.case,.check').forEach(function (d) { d.open = false; });
  });

  apply();
})();

/* A failure in the triage list jumps to the check AND opens it with its case. A link to
   something still collapsed looks like a broken link. */
document.addEventListener('click', function (e) {
  var jump = e.target.closest('a[data-jump]');
  if (!jump) return;
  var target = document.getElementById(jump.getAttribute('data-jump'));
  if (!target) return;
  e.preventDefault();
  var node = target;
  while (node) {
    if (node.tagName === 'DETAILS') node.open = true;
    node = node.parentElement;
  }
  target.hidden = false;
  target.scrollIntoView({behavior: 'smooth', block: 'center'});
});

/* ---------------------------------------------------------------- lightbox
   A screenshot in a 560px column is often unreadable -- the thing the step was about is
   twenty pixels of a grid. Clicking shows it at full size. */
(function () {
  var box = document.getElementById('lb');
  if (!box) return;
  var img = box.querySelector('img');
  document.addEventListener('click', function (e) {
    var shot = e.target.closest('.shot');
    if (!shot) return;
    var source = shot.querySelector('img');
    if (!source) return;
    img.src = source.src;
    box.classList.add('on');
  });
  box.addEventListener('click', function () { box.classList.remove('on'); img.src = ''; });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') { box.classList.remove('on'); img.src = ''; }
  });
})();

/* Expand everything before printing, otherwise a collapsed check renders as one line and
   the PDF carries no evidence at all. Fires for Ctrl+P and headless printToPDF alike. */
function p10ExpandAll() {
  document.querySelectorAll('details').forEach(function (d) { d.open = true; });
  document.querySelectorAll('[hidden]').forEach(function (el) { el.hidden = false; });
}
window.addEventListener('beforeprint', p10ExpandAll);

/* The button downloads a real PDF file -- it never opens a print dialog.
   It asks the Studio to render the PDF server-side and hands the result to the browser as
   an ordinary download, so it lands in the Downloads folder like any other file.

   That only works while the report is being served by the Studio. If this HTML has been
   saved or emailed and is open from disk (file://), there is no server to ask, so the
   button hides itself rather than pretending to work. */
(function () {
  var btn = document.getElementById('p10-download-pdf');
  if (!btn) return;

  var match = location.pathname.match(/\\/reports\\/([^\\/]+)\\/report\\.html$/);
  if (!/^https?:$/.test(location.protocol) || !match) {
    btn.style.display = 'none';
    return;
  }
  var folder = match[1];

  btn.addEventListener('click', function () {
    var original = btn.textContent;
    btn.disabled = true;
    btn.textContent = 'Preparing PDF...';
    fetch('/api/reports/' + folder + '/pdf')
      .then(function (res) {
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.blob();
      })
      .then(function (blob) {
        var url = URL.createObjectURL(blob);
        var a = document.createElement('a');
        a.href = url;
        a.download = 'openwallet-test-report-' + decodeURIComponent(folder) + '.pdf';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(function () { URL.revokeObjectURL(url); }, 5000);
      })
      .catch(function (err) {
        alert('Could not download the PDF: ' + err.message);
      })
      .finally(function () {
        btn.disabled = false;
        btn.textContent = original;
      });
  });
})();
"""


#: Month names are hardcoded rather than taken from strftime("%b").
#: Two reasons, both real:
#:   * Python's %b follows the machine's LC_TIME, so a non-English Windows locale would
#:     print a non-English month here while the Studio's JavaScript printed an English one.
#:   * The Studio hardcodes the same list. Chrome's Intl gives "Sept" for en-GB September
#:     (CLDR changed it), which would silently disagree with Python's "Sep".
#: Pinning both sides to this table is what guarantees the two surfaces always match.
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _fmt_timestamp(epoch: float) -> str:
    """Render an epoch as '06 Sep 2026, 21:04:04 GST'.

    An alphabetic month cannot be misread as day-first or month-first, which is the whole
    point. The timezone suffix matters once this report is emailed: the time is the *test
    machine's* wall clock, and without a label a reader in another zone has no way to know
    that.
    """
    local = time.localtime(epoch)
    stamp = (
        f"{local.tm_mday:02d} {MONTHS[local.tm_mon - 1]} {local.tm_year}, "
        f"{local.tm_hour:02d}:{local.tm_min:02d}:{local.tm_sec:02d}"
    )
    # A UTC offset rather than time.strftime("%Z"): on Windows that returns the full
    # "Arabian Standard Time", which is far too long for a header and means nothing to a
    # reader elsewhere. "UTC+04:00" is short and unambiguous anywhere.
    seconds = -(time.altzone if local.tm_isdst and time.daylight else time.timezone)
    sign = "+" if seconds >= 0 else "-"
    hours, minutes = divmod(abs(seconds) // 60, 60)
    return f"{stamp} (UTC{sign}{hours:02d}:{minutes:02d})"


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _fmt_duration(seconds: float) -> str:
    """Format a duration without the classic rounding artefacts.

    The naive version rounded the minutes and the remainder independently, which produced
    impossible readings: 119.6s came out as "1m 60s" and 3599.7s as "59m 60s". It also had
    no hours unit, so a long suite showed "120m 0s", and 0.9996s printed as "1000ms".

    Rounding the whole value to seconds *once* and then splitting it fixes all of those,
    because the parts can no longer disagree with each other.
    """
    seconds = float(seconds or 0)
    if seconds < 0.9995:
        return f"{seconds * 1000:.0f}ms"

    total = round(seconds)
    if total < 60:
        return f"{seconds:.1f}s"

    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}h {minutes}m {secs}s" if hours else f"{minutes}m {secs}s"


#: Checks that never open a browser, and so cannot have steps.
#:
#: A step is a browser action with a screenshot attached. The offline suite parses our own
#: test files, resolves page-object methods and checks that cleanup happens -- there is
#: nothing to photograph, and saying "no steps were recorded" about it reads as a fault.
_OFFLINE_NOTE = (
    "This check runs offline, against the project's own source. It never opens a browser, "
    "so there are no steps or screenshots to record."
)

#: The same emptiness on a portal test means the opposite and is worth noticing: it drove a
#: browser and recorded nothing, so it either failed before its first step or declares none.
_MISSING_NOTE = (
    "No steps were recorded. A check that opens a browser should record what it did, so "
    "this one either failed before its first step or declares no step() blocks."
)


def _status_of(test: dict) -> tuple[str, str, str]:
    """(key, label, icon) for a check -- the one place the five states are decided.

    The states are not pytest's. A bug guard FAILS on purpose, to pin a defect the product
    has not fixed, and showing it beside a genuine failure makes a healthy run look broken;
    a coverage gap fails on purpose too, and means the opposite -- work of ours that is not
    written yet. Keeping them apart is the whole reason anybody can read the number at the
    top of this page.
    """
    outcome = (test.get("outcome") or "pending").lower()
    tags = [str(t).lower() for t in (test.get("tags") or [])]

    if outcome in ("failed", "error"):
        if test.get("bug_guard") or "bug-guard" in tags or "bug_guard" in tags:
            return "known", "Known defect", "&#9888;"
        if test.get("coverage_gap") or "coverage-gap" in tags or "coverage_gap" in tags:
            return "gap", "Not covered yet", "&#9680;"
        return "failed", "Failed", "&#10006;"
    if outcome == "skipped":
        return "skipped", "Skipped", "&#8211;"
    if outcome == "passed":
        return "passed", "Passed", "&#10004;"
    return "skipped", outcome.title() or "Pending", "&#8211;"


def _is_offline(test: dict) -> bool:
    return str(test.get("nodeid", "")).replace("\\", "/").startswith("tests_unit/")


def _steps_html(steps: list[dict], offline: bool = False,
                show_errors: bool = True) -> str:
    """The steps, in order, with the failing one marked.

    ``show_errors`` is False when the check above already prints the assertion. The panel
    takes its message from the failing step, so printing both put identical text on screen
    twice a screen apart. The step stays unmistakable without it: a red marker, a red rule
    and the words FAILED HERE.
    """
    if not steps:
        note = _OFFLINE_NOTE if offline else _MISSING_NOTE
        return f"<p style='color:var(--grey-500);margin:14px 0 0'>{_esc(note)}</p>"
    out = ["<ol class='steps'>"]
    for step in steps:
        status = (step.get("status") or "passed").lower()
        failed = status == "failed"
        out.append(f"<li class='{'failed' if failed else 'passed'}'>")
        out.append("<div class='step-head'>")
        out.append(f"<span class='step-title'>{_esc(step.get('title'))}</span>")
        if failed:
            out.append("<span class='step-flag'>FAILED HERE</span>")
        out.append(f"<span class='dur'>{_fmt_duration(step.get('duration', 0))}</span>")
        out.append("</div>")
        if step.get("detail"):
            out.append(f"<div class='step-url'>{_esc(step['detail'])}</div>")
        if step.get("url"):
            out.append(f"<div class='step-url'>{_esc(step['url'])}</div>")
        if step.get("error") and show_errors:
            # The assertion only. The frames are in the evidence section, once, rather
            # than inline here where they push the screenshot off the screen.
            out.append(f"<pre class='block light'>{_esc(_headline_error(step['error']))}</pre>")
        if step.get("screenshot"):
            out.append(
                "<div class='shot'><img loading='lazy' alt='What the screen showed at "
                f"this step' src='{step['screenshot']}'></div>"
            )
            # Say so when the picture is not aimed at the step's subject. A screenshot
            # showing the wrong part of the page, with nothing admitting it, sends the
            # reader hunting for a problem that is not there.
            if step.get("focus_note"):
                out.append(
                    f"<div class='shot-note'>&#9432; {_esc(step['focus_note'])}</div>")
        out.append("</li>")
    out.append("</ol>")
    return "".join(out)


#: Where a recorded error stops being the answer and starts being the frames.
_TRACE_MARKERS = ("Traceback (most recent call last):", "\nE   ")


def _headline_error(text: str) -> str:
    """The assertion, without the traceback wrapped around it.

    A recorded error holds the assertion, then the frames, then -- because pytest repeats
    itself at the bottom of a longrepr -- the assertion again. Showing all of it in the
    panel whose job is to say what went wrong made the reader scroll three screens looking
    for one sentence, and the identical text appeared twice more further down the page.

    Cut at the first traceback marker. Everything removed is still in the report, once,
    under "Full stack trace".
    """
    text = (text or "").strip()
    if not text:
        return ""

    # A pytest longrepr marks the assertion lines with "E   ". When those are present they
    # ARE the answer, and the file/line frames around them are not.
    if "\nE   " in text:
        lines = [ln[4:] if ln.startswith("E   ") else ln
                 for ln in text.splitlines() if ln.startswith("E   ")]
        if lines:
            return "\n".join(lines).strip()

    head = text.split("Traceback (most recent call last):")[0].strip()
    return head or text


def _where_it_failed(test: dict) -> str:
    """"Failed at step 3 of 5 -- Choose the previous month", in words.

    The data for this was always there and the reader had to reconstruct it by scanning
    the steps for the red one. Saying it is the difference between a report that answers
    "what happened" and one that merely contains the answer.
    """
    steps = test.get("steps") or []
    total = len(steps)
    for index, step in enumerate(steps, 1):
        if (step.get("status") or "").lower() == "failed":
            return (f"Failed at step {index} of {total} &mdash; "
                    f"{_esc(step.get('title') or 'untitled step')}")
    if total:
        return (f"Failed after step {total} of {total} &mdash; "
                "every step finished, so the check failed in its own verdict")
    if _is_offline(test):
        return "Failed &mdash; this check runs offline and records no steps"
    return "Failed before its first step &mdash; nothing was recorded"


def _failure_panel(test: dict, status: str, label: str) -> str:
    """What went wrong, where, and what to look at -- above everything else."""
    diag = test.get("diagnosis") or {}
    known = status in ("known", "gap")

    out = [f"<div class='fail{' known' if known else ''}'>"]
    out.append(f"<h4>{_esc(label)}</h4>")
    out.append(f"<div class='where'>{_where_it_failed(test)}</div>")

    if known:
        out.append(
            "<p style='font-size:var(--text-xs);color:var(--grey-700);margin:0 0 8px'>"
            + ("This check pins a defect the product has not fixed yet. It is expected to "
               "fail, and it turns green when somebody fixes the product."
               if status == "known" else
               "This pins something WE have not written yet, not a defect in the product. "
               "It turns green when the check is finished.")
            + "</p>")

    # The assertion message, which is the thing a reader actually wants, taken from the
    # failing step when there is one and from the test's own error when there is not.
    message = ""
    for step in test.get("steps") or []:
        if (step.get("status") or "").lower() == "failed" and step.get("error"):
            message = str(step["error"])
            break
    if not message and test.get("error"):
        message = str(test["error"])
    message = _headline_error(message)
    if message:
        out.append(f"<pre class='msg'>{_esc(message)}</pre>")

    if diag:
        out.append("<h5>Likely cause</h5>")
        out.append(f"<span class='layer'>{_esc(diag.get('layer_label'))}</span> ")
        out.append(f"<span style='font-size:var(--text-xs);color:var(--grey-600)'>"
                   f"{_esc(diag.get('headline'))}</span>")
        if diag.get("what_happened"):
            out.append("<p style='font-size:var(--text-xs);color:var(--grey-700);"
                       f"margin:6px 0 0'>{_esc(diag['what_happened'])}</p>")
        if diag.get("evidence"):
            out.append("<h5>What we saw</h5><ul>")
            out.extend(f"<li>{_esc(item)}</li>" for item in diag["evidence"])
            out.append("</ul>")
        if diag.get("suggestions"):
            out.append("<h5>Where to look</h5><ul>")
            out.extend(f"<li>{_esc(item)}</li>" for item in diag["suggestions"])
            out.append("</ul>")

    out.append("</div>")
    return "".join(out)


def _skipped_panel(test: dict) -> str:
    """Why a check did not run, and what would make it run.

    Skip reasons used to be dropped on the floor entirely -- a run reported 48 skipped
    checks and could not say why about a single one. They are nearly always about the data
    rather than the product, which makes them the most actionable line in the report:
    somebody can go and create the condition.
    """
    reason = (test.get("skip_reason") or test.get("error") or "").strip()
    out = ["<div class='fail skipped-panel'>", "<h4>Did not run</h4>"]
    if reason:
        out.append(f"<pre class='msg'>{_esc(reason)}</pre>")
    else:
        out.append("<pre class='msg'>No reason was recorded for this skip. Every skip "
                   "should say why it did not run and what would make it run.</pre>")
    out.append(
        "<p style='font-size:var(--text-xs);color:var(--grey-700);margin:8px 0 0'>"
        "A skip is not a pass and not a failure: the check decided it could not prove "
        "anything right now and said so, rather than reporting a guess. Most are about "
        "the data on this environment, so creating the condition it describes makes it "
        "run.</p>")
    out.append("</div>")
    return "".join(out)


def _evidence_html(test: dict) -> str:
    """Logs, browser console and the stack trace, in one labelled group.

    Each says how much is inside, so a reader can tell whether the console caught anything
    without opening it -- which is the question they actually have.
    """
    blocks = []
    console = test.get("console_errors") or []
    logs = test.get("logs") or []
    error = test.get("error")

    if console:
        blocks.append((
            f"&#9888;&#65039; Browser console errors <span class='count'>"
            f"({len(console)})</span>",
            "block", "\n".join(str(c) for c in console), True,
        ))
    if logs:
        blocks.append((
            f"&#128220; Run log <span class='count'>({len(logs)} lines)</span>",
            "block light", "\n".join(str(line) for line in logs), False,
        ))
    if error:
        blocks.append((
            "&#128269; Full stack trace", "block", str(error), False,
        ))

    if not blocks:
        return ""

    out = ["<div class='evidence'>"]
    for title, cls, body, open_it in blocks:
        out.append(f"<details class='ev-item'{' open' if open_it else ''}>")
        out.append(f"<summary>{title}</summary>")
        out.append(f"<pre class='{cls}'>{_esc(body)}</pre>")
        out.append("</details>")
    out.append("</div>")
    return "".join(out)


def _intent_html(test: dict) -> str:
    """What the check was MEANT to do. Below the result, not above it.

    It used to come first, which put a failure below the fold. It stays in the report --
    seeing intent beside outcome is what makes the three-field model worth having -- but
    the reader gets the answer before the brief.
    """
    if not (test.get("description") or test.get("prompt") or test.get("expected")):
        return ""
    out = ["<details class='ev-item' style='margin-top:12px'>",
           "<summary>&#128196; What this check is for</summary>",
           "<div class='intent'>"]
    if test.get("description"):
        out.append(f"<h5>What it covers</h5><p>{_esc(test['description'])}</p>")
    if test.get("expected"):
        out.append("<h5>Expected results</h5><ul>")
        out.extend(f"<li>{_esc(item)}</li>" for item in test["expected"])
        out.append("</ul>")
    if test.get("preconditions"):
        out.append("<h5>Preconditions</h5><ul>")
        out.extend(f"<li>{_esc(item)}</li>" for item in test["preconditions"])
        out.append("</ul>")
    if test.get("prompt"):
        out.append(f"<h5>Original prompt</h5><div class='prompt'>{_esc(test['prompt'])}</div>")
    out.append("</div></details>")
    return "".join(out)


def _check_html(test: dict, anchor: str) -> str:
    """One check: its own row, its own result, and its own evidence."""
    status, label, icon = _status_of(test)
    headline = test.get("scenario") or test.get("name") or test.get("function") or "--"

    # Everything the search box should match on, lower-cased once here rather than in the
    # browser on every keystroke.
    haystack = " ".join(str(x) for x in (
        headline, test.get("case_name"), test.get("module"), test.get("id"),
        test.get("function"), label, test.get("error") or "",
        test.get("skip_reason") or "",
    )).lower()

    open_it = status in ("failed",)
    out = [f"<details class='check {status}' id='{anchor}' data-outcome='{status}' "
           f"data-text='{_esc(haystack)}'{' open' if open_it else ''}>"]
    out.append("<summary>")
    out.append(f"<span class='st'>{icon}</span>")
    out.append(f"<span class='sname'>{_esc(headline)}</span>")
    if test.get("priority"):
        out.append(f"<span class='pill pri'>{_esc(test['priority'])}</span>")
    out.append(f"<span class='pill {status}'>{_esc(label)}</span>")
    out.append(f"<span class='dur'>{_fmt_duration(test.get('duration', 0))}</span>")
    out.append("</summary><div class='check-body'>")

    if status in ("failed", "known", "gap"):
        out.append(_failure_panel(test, status, label))
    elif status == "skipped":
        out.append(_skipped_panel(test))

    # The panel above already prints the assertion when there is one, so the step does not
    # print it again.
    out.append(_steps_html(test.get("steps") or [], offline=_is_offline(test),
                           show_errors=status not in ("failed", "known", "gap")))
    out.append(_evidence_html(test))
    out.append(_intent_html(test))
    out.append("</div></details>")
    return "".join(out)


def _group_of(test: dict) -> tuple[str, str]:
    """(key, heading) for the box a check belongs in.

    A portal check belongs to its test case. An offline check belongs to no case at all --
    it checks the harness rather than the product, which is why case_folder is empty -- and
    grouping those by the only other thing they share put all 985 of them under one heading
    named after whichever check sorted first.

    So they group by source file, which is their real unit: each one covers a single
    concern, and its name says which.
    """
    if test.get("case_folder"):
        return (test["case_folder"],
                test.get("case_name") or test.get("name") or "Checks")

    path = str(test.get("nodeid", "")).replace("\\", "/").split("::")[0]
    if not path:
        return (test.get("folder") or "--", test.get("case_name") or "Checks")

    stem = path.rsplit("/", 1)[-1].removesuffix(".py")
    words = stem.removeprefix("test_").replace("_", " ").strip()
    return (path, (words[:1].upper() + words[1:]) if words else stem)


def _case_html(case_name: str, case_id: str, module: str, checks: list[dict],
               anchors: dict) -> str:
    """A test case, holding its checks.

    Cases are what the suite is organised by and what the plan is written in, and a flat
    list of checks hid that completely -- 269 rows, each repeating its case name.
    """
    tally: dict = {}
    for test in checks:
        tally[_status_of(test)[0]] = tally.get(_status_of(test)[0], 0) + 1

    bad = tally.get("failed", 0)
    out = [f"<details class='case'{' open' if bad else ''}>"]
    out.append("<summary>")
    out.append("<span class='caret'>&#9654;</span>")
    if case_id:
        out.append(f"<span class='tid'>{_esc(case_id)}</span>")
    out.append(f"<span class='cname'>{_esc(case_name)}"
               f"<span class='cmod'>{_esc(module)} &middot; "
               f"{len(checks)} check{'' if len(checks) == 1 else 's'}</span></span>")
    out.append("<span class='tally'>")
    for key, label in (("failed", "Failed"), ("known", "Known"), ("gap", "Not covered"),
                       ("skipped", "Skipped"), ("passed", "Passed")):
        if tally.get(key):
            out.append(f"<span class='pill {key}'>{tally[key]} {label}</span>")
    out.append("</span></summary>")
    out.append("<div class='case-body'>")
    out.extend(_check_html(test, anchors[id(test)]) for test in checks)
    out.append("</div></details>")
    return "".join(out)


def _triage_html(failures: list[tuple[dict, str]]) -> str:
    """Everything that needs a human, at the top, in one list.

    Only genuine failures. A bug guard and a coverage gap both fail on purpose and are
    counted separately -- putting them here would mean this panel never emptied, and a
    panel that is always full is one nobody reads.
    """
    if not failures:
        return ""
    out = ["<div class='triage'>"]
    # The count is already in the verdict band directly above. Repeating the sentence
    # verbatim made the page look like it had lost its place.
    out.append("<h2>What needs attention</h2>")
    out.append("<p class='lede'>In the order they ran. Each links to the check, the step it "
               "failed at, and what the screen showed.</p>")
    out.append("<ol>")
    for test, anchor in failures:
        headline = test.get("scenario") or test.get("name") or "--"
        where = " &middot; ".join(_esc(bit) for bit in
                                  (test.get("id"), test.get("case_name"), test.get("module"))
                                  if bit)
        out.append("<li>")
        out.append(f"<a href='#{anchor}' data-jump='{anchor}'><b>{_esc(headline)}</b></a>")
        out.append(f"<span class='where'>{where}</span>")
        out.append(f"<span class='why'>{_where_it_failed(test)}</span>")
        out.append("</li>")
    out.append("</ol></div>")
    return "".join(out)


def _results_html(tests: list[dict]) -> tuple[str, str]:
    """The grouped results, and the triage panel that points into them."""
    if not tests:
        return ("<div class='empty'>No checks were executed in this run.</div>", "")

    anchors: dict = {}
    for index, test in enumerate(tests):
        anchors[id(test)] = f"chk{index}"

    # module -> case key -> checks, every level in the order it was run so a reader
    # following along sees the same sequence twice.
    modules: dict = {}
    headings: dict = {}
    for test in tests:
        module = test.get("module") or "Uncategorised"
        key, heading = _group_of(test)
        modules.setdefault(module, {}).setdefault(key, []).append(test)
        headings.setdefault(key, heading)

    out = []
    for module, cases in modules.items():
        out.append(f"<h2 class='section'>{_esc(module)}</h2>")
        for key, checks in cases.items():
            # The case id is shown as a badge, and an offline group has none -- it is a
            # file, not a case. Passing the first check's id would stamp "tests" on it.
            out.append(_case_html(
                headings[key],
                checks[0].get("id") if checks[0].get("case_folder") else "",
                module, checks, anchors))

    failures = [(t, anchors[id(t)]) for t in tests if _status_of(t)[0] == "failed"]
    return "".join(out), _triage_html(failures)


def render_report(run: dict) -> str:
    summary = run.get("summary", {})
    # Worked out when the report predates the field, exactly as the Studio does it, so an
    # older run still says what it covered instead of showing an empty chip.
    suite = run.get("suite")
    if not suite:
        from framework.reporting.plugin import suite_of
        suite = suite_of(t.get("nodeid", "") for t in (run.get("tests") or []))
    from framework.reporting.plugin import SUITE_LABEL, SUITE_NOTE

    suite_label = run.get("suite_label") or SUITE_LABEL.get(suite, "Unknown")
    suite_note = run.get("suite_note") or SUITE_NOTE.get(suite, "")
    env = run.get("environment", {})
    tests = run.get("tests", [])

    # Spelled out in the document when the run is NOT about the product. A reader who opens
    # a forwarded PDF showing "787 passed" has no other way to learn that none of it touched
    # OpenWallet, and the number reads as coverage until something says otherwise.
    notice = ""
    if suite == "self_checks" and suite_note:
        notice = (f"<div class='notice'><b>This run does not test the OpenWallet portal.</b> "
                  f"{_esc(suite_note)}</div>")

    # ------------------------------------------------------------------ counts
    counted = {"passed": 0, "failed": 0, "known": 0, "gap": 0, "skipped": 0}
    for test in tests:
        counted[_status_of(test)[0]] += 1

    total = summary.get("total") or len(tests)
    passed = counted["passed"]
    unexpected = counted["failed"]
    known_defects = counted["known"]
    coverage_gaps = counted["gap"]
    skipped = counted["skipped"]
    rate = summary.get("pass_rate")
    if rate is None:
        rate = round(passed / total * 100, 1) if total else 0.0

    # How many feature areas the checks cover, beside the number of checks, because the two
    # are different facts and quoting either alone has misled people: 65 cases sounds thin,
    # 269 checks sounds unstructured, and together they are accurate.
    #
    # Only checks belonging to a case are counted. The offline suite's belong to none, and
    # counting their shared folder as one produced "501 checks across 1 test case".
    case_count = len({t["case_folder"] for t in tests if t.get("case_folder")})
    covers = (f"across {case_count} test case{'' if case_count == 1 else 's'}"
              if case_count else "")

    started = _fmt_timestamp(run.get("started_at", time.time()))
    finished = _fmt_timestamp(run["finished_at"]) if run.get("finished_at") else "--"

    # ----------------------------------------------------------------- verdict
    # The first question is "is anything wrong", so it is answered in a sentence before any
    # number. A reader who needs no more than this should not have to assemble it from
    # seven cards.
    if not total:
        mood, face, say = "", "&#128566;", "Nothing ran"
        because = "No checks were executed in this run."
    elif unexpected:
        mood, face = "is-bad", "&#10060;"
        say = (f"{unexpected} of {total} checks need attention")
        accounted = []
        if passed:
            accounted.append(f"{passed} passed")
        if known_defects:
            accounted.append(f"{known_defects} pin a defect already reported")
        if coverage_gaps:
            accounted.append(f"{coverage_gaps} are not written yet")
        if skipped:
            accounted.append(f"{skipped} could not run on this environment")
        because = ("Everything else is accounted for: " + ", ".join(accounted) +
                   ". The ones needing attention are listed below, each with the step it "
                   "failed at and what the screen showed.")
    else:
        mood, face, say = "is-good", "&#9989;", "Everything passed"
        extra = []
        if known_defects:
            extra.append(f"{known_defects} known defect{'' if known_defects == 1 else 's'} "
                         "still failing on purpose")
        if coverage_gaps:
            extra.append(f"{coverage_gaps} check{'' if coverage_gaps == 1 else 's'} "
                         "not written yet")
        because = ("No unexpected failures"
                   + (" &mdash; " + ", and ".join(extra) if extra else "") + ".")

    results, triage = _results_html(tests)

    # Everything the seven cards used to say, in one sentence under the verdict. A sentence
    # is read; a grid of numbers is scanned and misremembered.
    feature_count = len({t.get("module") for t in tests if t.get("module")})
    behaving = passed + known_defects + coverage_gaps
    health = round(behaving / total * 100, 1) if total else 0.0
    counts = (
        f"<div class='counts'><b>{total}</b> checks across <b>{case_count}</b> test cases "
        f"in <b>{feature_count}</b> features &middot; <b>{rate}%</b> passed outright"
        + (f", <b>{health}%</b> behaved as expected once the "
           f"{known_defects + coverage_gaps} deliberate pins are counted as their intended "
           "result" if (known_defects or coverage_gaps) else "")
        + "</div>")

    # How much was tested, in a line. A manager asks this first and the report could not
    # answer it. The three numbers are different facts and quoting one alone has misled
    # people here: a feature is an area of the portal, a case is a scenario within it, and
    # a check is one verifiable claim. "65 cases" sounds thin; "266 checks" sounds
    # unstructured; together they are accurate.
    feature_count = len({t.get("module") for t in tests if t.get("module")})
    # What the words mean, visible without clicking. Nobody outside this project knows that
    # a "known defect" is a pass in disguise, and a legend behind a disclosure is a legend
    # nobody reads.
    # Collapsed. It matters the first time somebody opens one of these and never again,
    # which is what a disclosure is for.
    legend = """
  <details class="legend-wrap"><summary>&#9432; What these words mean</summary>
  <div class="legend" style="margin-top:8px">
    <dl>
      <dt><span class="pill passed">&#10004; Passed</span></dt>
      <dd>The check ran and the portal did what it should.</dd>
      <dt><span class="pill failed">&#10006; Failed</span></dt>
      <dd>The check ran and the portal did not. These are the ones nobody expected, and
          they are listed at the top of this report with the step they failed at.</dd>
      <dt><span class="pill known">&#9888; Known defect</span></dt>
      <dd>A defect already reported, pinned by a check that is <em>expected</em> to fail so
          it cannot come back quietly. Not a regression. It turns green when the product is
          fixed.</dd>
      <dt><span class="pill gap">&#9680; Not covered yet</span></dt>
      <dd>Work of ours that is not written yet, failing on purpose so the gap is visible
          rather than silent. Says nothing about the product.</dd>
      <dt><span class="pill skipped">&#8211; Skipped</span></dt>
      <dd>The check could not prove anything on this environment right now &mdash; usually
          data it needs does not exist &mdash; so it said so instead of guessing. Each one
          states its reason and what would make it run.</dd>
    </dl>
  </div></details>"""

    def card(key, label, value, cls="", note=""):
        # <div>s inside the button, not <span>s: these are three stacked lines and the
        # stylesheet always treated them that way. As spans they rendered inline and the
        # scoreboard read "KNOWN DEFECTS 0 the product, failing on purpose".
        return (f"<button class='card {cls}' data-filter='{key}' aria-pressed='false' "
                f"type='button'><div class='label'>{label}</div>"
                f"<div class='value'>{value}</div>"
                + (f"<div class='note'>{note}</div>" if note else "")
                + "</button>")

    # Both figures, each saying what it counts.
    #
    # The pass rate counts a deliberate pin as a failure, which is strictly correct and
    # reads as a product in worse shape than it is: 16 of this run's "failures" hold
    # defects already reported and 2 are checks not yet written. Redefining the pass rate
    # to swallow them would be massaging it, and the first reader to check the arithmetic
    # would stop trusting the report -- so the strict number stays and the line under it
    # explains the difference.
    behaving = passed + known_defects + coverage_gaps
    health = round(behaving / total * 100, 1) if total else 0.0
    explained = (f"{passed} of {total} passed outright. Counting the "
                 f"{known_defects + coverage_gaps} deliberate pins as the expected result, "
                 f"{health}% of checks behaved.")

    # The chips ARE the scoreboard. A state with nothing in it is left out rather than
    # shown as a zero: "Not covered 0" is a button that filters to an empty page.
    filters = "".join(
        f"<button class='fbtn{' has-bad' if key == 'failed' and n else ''}' "
        f"data-filter='{key}' aria-pressed='{'true' if key == 'all' else 'false'}' "
        f"type='button'>{label}<b>{n}</b></button>"
        for key, label, n in (
            ("all", "All", total),
            ("failed", "Need attention", unexpected),
            ("passed", "Passed", passed),
            ("known", "Known defects", known_defects),
            ("gap", "Not covered", coverage_gaps),
            ("skipped", "Skipped", skipped),
        )
        if n or key == "all"
    )

    cards = "".join([
        f"<div class='card rate'><div class='label'>Pass rate</div>"
        f"<div class='value'>{rate}%</div>"
        f"<div class='bar'><i style='width:{min(float(rate), 100)}%'></i></div>"
        f"<div class='note'>{explained}</div></div>",
        card("all", "Checks run", total, note=covers),
        card("passed", "Passed", passed, "ok"),
        card("failed", "Need attention", unexpected, "bad"),
        card("known", "Known defects", known_defects, "known", "the product, failing on purpose"),
        card("gap", "Not covered yet", coverage_gaps, "gap", "ours, not written yet"),
        card("skipped", "Skipped", skipped, "warn"),
    ])

    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>OpenWallet Test Report &middot; {_esc(run.get('run_id'))}</title>
<meta name="p10-template-version" content="{TEMPLATE_VERSION}">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;500;600;700&display=swap" rel="stylesheet">
<style>:root{{{TOKENS}}}{CSS}{PRINT_CSS}</style>
</head><body>
<div class="wrap">

  <div class="hero">
    <div class="brand">
      <span class="brand-mark"><span class="p">Pay</span><span class="n">10</span></span>
      <span style="color:var(--grey-300)">|</span>
      <span style="color:var(--grey-600);font-size:var(--text-sm)">Test Studio</span>
    </div>
    <button id="p10-download-pdf" class="no-print" type="button"
            title="Download this report as a PDF file">Download PDF</button>
    <h1>Automation Run Report</h1>
    <div class="sub">Run <b>{_esc(run.get('run_id'))}</b> &middot; {started} &middot; finished in {_fmt_duration(run.get('duration', 0))}</div>
    {notice}
    <div class="meta">
      <span class="chip">Covers <b>{_esc(suite_label)}</b></span>
      <span class="chip">Environment <b>{_esc(env.get('env'))}</b></span>
      <span class="chip">Target <b>{_esc(env.get('target'))}</b></span>
      <span class="chip">Browser <b>{_esc(env.get('browser'))}{' (headless)' if env.get('headless') else ''}</b></span>
    </div>
  </div>

  <div class="verdict {mood}">
    <span class="face">{face}</span>
    <div><div class="say">{say}</div><div class="because">{because}</div>{counts}</div>
  </div>

  {legend}

  {triage}

  <div class="toolbar no-print">
    <input id="q" type="search" placeholder="Search checks, cases or error text..."
           aria-label="Search checks">
    <div class="filters">{filters}</div>
    <button class="tbtn" id="expandAll" type="button">Expand all</button>
    <button class="tbtn" id="collapseAll" type="button">Collapse all</button>
    <span class="counting" id="counting"></span>
  </div>

  <div id="nothing" class="nothing">Nothing matches that. Clear the search, or choose All.</div>

  {results}

  <footer>Generated by OpenWallet Test Studio &middot; {_esc(env.get('platform'))}</footer>
</div>

<div id="lb" role="dialog" aria-label="Screenshot" aria-modal="true">
  <button class="x" type="button" aria-label="Close">&times;</button><img alt="">
</div>
<script>{SCRIPT}</script>
</body></html>"""


def render_from_json(path) -> str:
    from pathlib import Path

    return render_report(json.loads(Path(path).read_text(encoding="utf-8")))
