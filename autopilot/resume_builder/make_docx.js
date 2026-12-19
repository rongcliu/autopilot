// Word version of the resume, built from the JSON that build.py parses out of the .tex.
// usage: node make_docx.js <resume.json> <out.docx>
const fs = require('fs');
const {
  Document, Packer, Paragraph, TextRun, AlignmentType, TabStopType, BorderStyle, LevelFormat, ExternalHyperlink,
} = require('docx');

const [, , inFile, outFile] = process.argv;
const res = JSON.parse(fs.readFileSync(inFile, 'utf8'));
const TB = Math.round((res.margin_tb_in || 0.5) * 1440);   // top/bottom margin; May 2029 copy uses 0.4in

const FONT = 'Times New Roman', BODY = 20, HEAD = 22, NAME = 30; // half-points: 10 / 11 / 15pt
const RIGHT = 10800, GAP = 0;                                      // 7.5in text width, no block gap (2026-12-14: one page with 180DC VP role)
const exact = (before = 0) => ({ before, after: 0, line: 240, lineRule: 'exact' });
const run = (text, o = {}) => new TextRun({ text, font: FONT, size: BODY, ...o });
const styled = (t, s) => run(t, { bold: s === 'bold', italics: s === 'italic' });

function contactRuns(c) {
  return c.split(' | ').flatMap((part, i) => {
    const sep = i ? [run(' | ')] : [];
    if (part.includes('@')) return [...sep, new ExternalHyperlink({ link: `mailto:${part}`, children: [run(part)] })];
    if (part.includes('linkedin.com')) return [...sep, new ExternalHyperlink({ link: `https://${part}`, children: [run(part)] })];
    return [...sep, run(part)];
  });
}

const split = (l, r, ls, rs, before = 0) => new Paragraph({
  spacing: exact(before), keepNext: true,
  tabStops: [{ type: TabStopType.RIGHT, position: RIGHT }],
  children: [styled(l, ls), run('\t'), styled(r, rs)],
});
// "left\hfill right" in a bullet (Honors ... \hfill Cumulative GPA) puts the right part flush right, as in the PDF
const bullet = (t) => {
  const [l, r] = t.split('\\hfill');
  return new Paragraph({ numbering: { reference: 'bul', level: 0 }, spacing: exact(GAP),
    tabStops: r === undefined ? undefined : [{ type: TabStopType.RIGHT, position: RIGHT }],
    children: r === undefined ? [run(t)] : [run(l.trim()), run('\t'), run(r.trim())] });
};

const children = [
  new Paragraph({ alignment: AlignmentType.CENTER, spacing: { before: 0, after: 40, line: 360, lineRule: 'exact' },
    children: [run(res.name, { bold: true, size: NAME })] }),
  new Paragraph({ alignment: AlignmentType.CENTER, spacing: exact(), children: contactRuns(res.contact) }),
];

for (const sec of res.sections) {
  children.push(new Paragraph({
    spacing: { before: 60, after: GAP, line: 264, lineRule: 'exact' }, keepNext: true,
    border: { bottom: { style: BorderStyle.SINGLE, size: 10, space: 1, color: '000000' } },
    children: [run(sec.title, { bold: true, size: HEAD })],
  }));
  sec.blocks.forEach((b, i) => {
    if (b.type === 'entry') {
      children.push(split(b.org, b.loc, 'bold', 'bold', i ? GAP : 0), split(b.role, b.dates, 'italic', 'italic'));
    } else {
      for (const l of b.lines) {
        if ('left' in l) children.push(split(l.left, l.right, l.lstyle, l.rstyle));
        else children.push(new Paragraph({ spacing: exact(), children: [run(l.label + ' ', { bold: true }), run(l.text)] }));
      }
    }
    b.bullets.forEach((t) => children.push(bullet(t)));
  });
}

const doc = new Document({
  creator: res.name, title: `${res.name} Resume`,
  styles: { default: { document: { run: { font: FONT, size: BODY } } } },
  numbering: { config: [{ reference: 'bul', levels: [{ level: 0, format: LevelFormat.BULLET, text: '•',
    alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 250, hanging: 250 } }, run: { font: FONT } } }] }] },
  sections: [{ properties: { page: { size: { width: 12240, height: 15840 },
    margin: { top: TB, right: 720, bottom: TB, left: 720, header: 360, footer: 360 } } }, children }],
});

Packer.toBuffer(doc).then((buf) => fs.writeFileSync(outFile, buf));
