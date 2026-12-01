// Builds note/Hammad_Rehman_KTP_Brokering_Note.docx. Run: node note/build_note.js
const fs = require("fs");
const path = require("path");
const {
  Document, Packer, Paragraph, TextRun, Table, TableRow, TableCell, WidthType,
  ShadingType, AlignmentType, HeadingLevel, BorderStyle,
} = require("docx");

// ---- Content ------------------------------------------------------------
// Inline **bold** and `code` are supported in paragraph strings.
const CAPTION = "Results (python match.py --case A|B)";
const TITLE = "Volunteer matching prototype: design note";
const BYLINE = "Hammad Rehman · KTP Associate application (Volunteer Management Data Scientist & Software Engineer)";
const SUBTITLE = "Prototype: run python match.py --case A --baseline; the README lists inputs to change.";

const SECTIONS = [
  { h: "1. Matching and data choices", body: [
    "**Representation.** The volunteer has requirements (weekday evenings, accepted modes, a 3-mile limit), facts with a status, and weighted wants. Clearance is verified, self-reported, unsure or not held; only verified confirms eligibility. Wants are weighted free text (one to one 3, digital support 2), optionally essential. Role records hold only what the listing says; unstated fields are null.",
    "**Finding.** Both sides map onto a shared word list, so \"digital support skills\" reaches \"get online\", \"online forms\" and \"smartphone basics\". If it finds nothing, an optional local embedding model (no API key) proposes the closest concept above a strict threshold. Every added tag is printed as [derived] with its evidence, and the one recorded-field inference (distance but no mode means in person) as [assumption]. The hand-built word list is a transparent starting point; at scale it would be backed by embeddings and the knowledge graph, with coordinators reviewing new word mappings.",
    "**Filtering and ranking.** Hard checks run first: PASS, FAIL or UNKNOWN. FAIL excludes; UNKNOWN (missing distance, unverified clearance) makes a role Unconfirmed, never a pass. Survivors are scored by share of preference weight met: Strong fit ≥75%, Workable above 0%; 0% is shown, not recommended. Order: tier, then score; top three returned. 75% means the top want alone (60%) is not enough. Order was identical from 60% to 90% on all six inputs; one tier changed at 60%.",
    "**Explanations** use only check results and quoted evidence. Each Unconfirmed role names the coordinator's check and what it becomes if confirmed.",
    "**Trade-off.** Confirmed roles outrank better-matching unconfirmed ones: in Case B the group facilitator outranks Form-filling, a potential strong fit. This saves coordinator time but can bury the best match; the \"becomes Strong fit if confirmed\" line partly offsets it.",
  ]},
  { h: "2. What I tested", table: true, body: [
    "**Cases A and B** behaved as expected: the buddy role was A's strong fit, dropped out in B leaving no strong fit, and missing facts were flagged, not dropped. Supplying a 2-mile distance makes Form-filling B's top strong fit; 4 miles excludes it.",
    "**Comparison (evaluate.py: both cases plus four rewordings of A).** The rules found the right top role in 5 of 6 inputs, keyword search in 0. Availability-only also scored 5, but only because the right role is listed first (about 1 at random). Keyword search put a constraint-breaking role in its top 3 five times, the rules never. With the embedding fallback, 3 of 4 rewordings reproduced Case A's shortlist exactly, against 1 with the word list alone. Both missed \"mentor individuals… coach people on their laptops\"; the model declined to guess.",
    "**Limitation.** I wrote all six inputs, so results show consistency, not performance on real data.",
    "**Next check.** Run 30 anonymised real statements and listings; two coordinators shortlist independently; measure top-3 agreement and vocabulary misses.",
  ]},
  { h: "3. Research priorities", body: [
    "**1. How complete are role records?** Does \"no requirement listed\" mean none, and how often are distance or mode missing? With coordinators and role owners at 2–3 organisations, I'd audit 50 live listings for missing fields and unstated requirements. This decides whether missing facts stay Unconfirmed or become mandatory, and whether role owners tag roles themselves.",
    "**2. What do volunteers treat as dealbreakers, and how do they describe clearance?** I'd interview 10–15 volunteers, including less digitally confident people, run a card sort, and ask coordinators which suggestions get accepted. This sets default essential wants, the weights, and the clearance question (e.g. issuer and date, so portability can be checked).",
  ]},
  { h: "4. First release and biggest challenge", body: [
    "**Build first:** a coordinator shortlist with structured intake, the hard filter, and tiers with reasons and a checklist. The coordinator decides. **Defer:** volunteer self-service, learning weights from outcomes, map distances and TeamKinetic integration.",
    "**Biggest challenge: incomplete data.** If listings lack distance or requirements, most results become Unconfirmed and the tool adds work. I'd add a one-click \"confirm fact\" that records who confirmed it and when, and prompt role owners for the most blocking fields. Measures: Unconfirmed share of shortlists (should fall), coordinator time per match, top-3 acceptance, and placements stopped by an eligibility issue the tool missed (target zero).",
    "**What I bring:** the data model, explainable matching logic, tests and fast prototypes. **Where I'd lean on the team:** safeguarding policy (which clearance carries over), access to real listings and volunteers, TeamKinetic's data fields, and coordinator workflow.",
  ]},
  { h: "AI tools and libraries", body: [
    "I used Claude (Anthropic) in Claude Code to help write the prototype code, tests and a first draft of this note, working from the brief. I set the matching approach: the hard-constraint rules, the fit tiers and the shared vocabulary, and I reviewed and edited the explanations and this note. I checked it with the evaluation script and 30 automated tests; every result shown comes from running the code. The core matcher uses only the Python standard library; the optional fallback runs the free BAAI bge-small-en-v1.5 model locally through the fastembed library, with no external API or paid service. The note was built with the docx library.",
  ]},
];

// Results table: [#, role, tier, why, coordinator check]
const TABLE_HEAD = ["#", "Role", "Tier", "Why", "Coordinator check"];
const RESULTS = [
  { group: "Case A (online or in person)" },
  ["1", "Digital access buddy", "Strong fit", "Wed evening, online; one to one, digital ('get online')", "None"],
  ["2", "Digital skills facilitator", "Workable", "Fri evening, 1 mile; digital ('smartphone') but group", "None"],
  ["3", "Form-filling volunteer", "Unconfirmed (Strong if confirmed)", "One to one, digital ('online forms'); distance not recorded", "Within 3 miles?"],
  { note: "Also: Youth reading mentor (Unconfirmed: clearance); Food parcel packer (no wants met). Excluded: café host, Conversation partner." },
  { group: "Case B (in person only)" },
  ["1", "Digital skills facilitator", "Workable", "As Case A", "None"],
  ["2", "Form-filling volunteer", "Unconfirmed (Strong if confirmed)", "As Case A", "Within 3 miles?"],
  ["3", "Youth reading mentor", "Unconfirmed (Workable if confirmed)", "2 miles; one to one; clearance 'unsure'", "Verify clearance"],
  { note: "No strong fit (explained). Excluded: Digital access buddy, café host, Conversation partner." },
];

// ---- Word count (everything a reader sees) ---------------------------------
function words(s) { return s.replace(/\*\*|`/g, "").split(/\s+/).filter(Boolean).length; }
let count = words(TITLE) + words(BYLINE) + words(SUBTITLE) + words(CAPTION);
for (const s of SECTIONS) { count += words(s.h); s.body.forEach(p => count += words(p)); }
count += TABLE_HEAD.map(words).reduce((a, b) => a + b, 0);
for (const r of RESULTS) {
  if (Array.isArray(r)) count += r.map(words).reduce((a, b) => a + b, 0);
  else count += words(r.group || r.note);
}
const bodyOnly = count - (TABLE_HEAD.concat(...RESULTS.filter(Array.isArray))).map(words).reduce((a, b) => a + b, 0)
  - RESULTS.filter(r => !Array.isArray(r)).map(r => words(r.group || r.note)).reduce((a, b) => a + b, 0);
console.log(`Word count incl. table: ${count}; excluding table: ${bodyOnly}`);

// ---- Rendering --------------------------------------------------------------
const FONT = "Arial";
const INK = "1D2433", MUTED = "5A6378", ACCENT = "1F4E79", RULE = "C9D2E0";

function runs(text, size) {
  const out = [];
  text.split(/(\*\*[^*]+\*\*)/).forEach(part => {
    if (!part) return;
    const bold = part.startsWith("**");
    out.push(new TextRun({ text: bold ? part.slice(2, -2) : part, bold, font: FONT, size, color: INK }));
  });
  return out;
}
const para = (text, opts = {}) => new Paragraph({
  children: runs(text, opts.size || 21), spacing: { after: opts.after ?? 100, line: 264 }, ...opts.p,
});

// table: widths in DXA, sum = 9638 (A4 width 11906 - 2 * 1134 margins)
const W = [360, 1900, 1650, 3700, 2028];
const TOTAL = W.reduce((a, b) => a + b, 0);
const border = { style: BorderStyle.SINGLE, size: 4, color: RULE };
const borders = { top: border, bottom: border, left: border, right: border };
const cellText = (t, o = {}) => new Paragraph({
  children: [new TextRun({ text: t, font: FONT, size: 17, bold: !!o.bold, italics: !!o.italics, color: o.color || INK })],
  spacing: { before: 20, after: 20 },
});
const cell = (t, w, o = {}) => new TableCell({
  children: [cellText(t, o)], width: { size: w, type: WidthType.DXA }, borders,
  margins: { top: 50, bottom: 50, left: 80, right: 80 }, columnSpan: o.span,
  shading: o.fill ? { type: ShadingType.CLEAR, color: "auto", fill: o.fill } : undefined,
});
const tierFill = t => t.startsWith("Strong") ? "DCEFE3" : t.startsWith("Workable") ? "FFF1D6" : "E3EAF5";

const rows = [new TableRow({ tableHeader: true, children: TABLE_HEAD.map((h, i) => cell(h, W[i], { bold: true, fill: "E8ECF3" })) })];
for (const r of RESULTS) {
  if (Array.isArray(r)) {
    rows.push(new TableRow({ cantSplit: true, children: r.map((t, i) => cell(t, W[i], i === 2 ? { fill: tierFill(t), bold: true } : {})) }));
  } else if (r.group) {
    rows.push(new TableRow({ cantSplit: true, children: [cell(r.group, TOTAL, { span: 5, bold: true, color: ACCENT, fill: "F3F5F9" })] }));
  } else {
    rows.push(new TableRow({ cantSplit: true, children: [cell(r.note, TOTAL, { span: 5, italics: true, color: MUTED })] }));
  }
}
const table = new Table({ width: { size: TOTAL, type: WidthType.DXA }, columnWidths: W, rows });

const children = [
  new Paragraph({ heading: HeadingLevel.TITLE, children: [new TextRun({ text: TITLE, font: FONT })] }),
  new Paragraph({
    children: [new TextRun({ text: BYLINE, font: FONT, size: 20, color: INK })],
    spacing: { after: 60 }, keepNext: true,
  }),
  new Paragraph({ children: [new TextRun({ text: SUBTITLE, font: FONT, size: 18, color: MUTED })], spacing: { after: 160 },
    border: { bottom: { style: BorderStyle.SINGLE, size: 6, color: RULE, space: 6 } } }),
];
for (const s of SECTIONS) {
  children.push(new Paragraph({ heading: s.h.startsWith("AI") ? HeadingLevel.HEADING_2 : HeadingLevel.HEADING_1,
    children: [new TextRun({ text: s.h, font: FONT })] }));
  if (s.table) {
    children.push(new Paragraph({ children: [new TextRun({ text: CAPTION, font: FONT, size: 18, bold: true, color: MUTED })], spacing: { after: 60 }, keepNext: true }));
    children.push(table);
    children.push(new Paragraph({ children: [], spacing: { after: 80 } }));
  }
  s.body.forEach(p => children.push(para(p, s.h.startsWith("AI") ? { size: 18 } : {})));
}

const doc = new Document({
  creator: "Hammad Rehman",
  lastModifiedBy: "Hammad Rehman",
  title: TITLE,
  styles: {
    default: { document: { run: { font: FONT, size: 21, color: INK } } },
    paragraphStyles: [
      { id: "Title", name: "Title", basedOn: "Normal", run: { font: FONT, size: 34, bold: true, color: ACCENT },
        paragraph: { spacing: { before: 0, after: 60 }, keepNext: true } },
      { id: "Heading1", name: "Heading 1", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 25, bold: true, color: ACCENT }, paragraph: { spacing: { before: 220, after: 80 }, keepNext: true, outlineLevel: 0 } },
      { id: "Heading2", name: "Heading 2", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 21, bold: true, color: MUTED }, paragraph: { spacing: { before: 200, after: 60 }, keepNext: true, outlineLevel: 1 } },
    ],
  },
  sections: [{
    properties: { page: { size: { width: 11906, height: 16838 }, margin: { top: 1134, bottom: 1134, left: 1134, right: 1134 } } },
    children,
  }],
});

const out = path.join(__dirname, "Hammad_Rehman_KTP_Brokering_Note.docx");
Packer.toBuffer(doc).then(buf => { fs.writeFileSync(out, buf); console.log("Wrote", out); });
