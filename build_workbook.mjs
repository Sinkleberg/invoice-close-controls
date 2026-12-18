import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import { FileBlob, SpreadsheetFile, Workbook } from '@oai/artifact-tool';

const [source, xlsx, preview] = process.argv.slice(2);
if (!source || !xlsx || !preview) throw new Error('Usage: node build_workbook.mjs report.json close.xlsx preview-directory');
const data = JSON.parse(await fs.readFile(source, 'utf8'));
const workbook = Workbook.create({ defaultFont: 'Aptos' });
const close = workbook.worksheets.add('Close');
const invoices = workbook.worksheets.add('Invoices');
const lines = workbook.worksheets.add('Invoice Lines');
const review = workbook.worksheets.add('Exceptions');
const ink = '#132F35';
const muted = '#53646A';
const paper = '#F4F6F3';
const money = '"$"#,##0.00;("$"#,##0.00);"$"0.00';
const dollars = cents => cents === null ? null : cents / 100;
const formatNumber = (sheet, ref, format) => sheet.getRange(ref).setNumberFormat(format);

function prepare(sheet, heading, description, widths, end, last = 25) {
  sheet.showGridLines = false;
  sheet.getRange('A:A').format.columnWidth = 2.5;
  for (const [index, width] of widths.entries()) {
    sheet.getRange(`${String.fromCharCode(66 + index)}:${String.fromCharCode(66 + index)}`).format.columnWidth = width;
  }
  sheet.getRange(`B2:${end}${last}`).format.font = { name:'Aptos', size:10, color:ink };
  sheet.getRange(`B2:${end}2`).merge();
  sheet.getRange('B2').values = [[heading]];
  sheet.getRange(`B2:${end}2`).format = {
    fill:'#143C44', font:{name:'Aptos', size:25, color:'#FFFFFF', bold:true}, rowHeight:39, verticalAlignment:'center'
  };
  sheet.getRange(`B3:${end}3`).merge();
  sheet.getRange('B3').values = [[description]];
  sheet.getRange(`B3:${end}3`).format = {
    fill:paper, font:{name:'Aptos', size:10, color:muted}, rowHeight:26, verticalAlignment:'center'
  };
  sheet.getRange('B1').format.rowHeight = 10;
}

function labelRow(sheet, ref) {
  sheet.getRange(ref).format = {
    fill:'#E5ECEB', font:{name:'Aptos', size:10, color:ink, bold:true}, rowHeight:23, verticalAlignment:'center'
  };
}

function table(sheet, names, records, name, last) {
  const end = records.length + 6;
  sheet.getRange(`B6:${last}${end}`).values = [names, ...records];
  const dataTable = sheet.tables.add(`B6:${last}${end}`, true, name);
  dataTable.style = 'TableStyleMedium2';
  dataTable.showFilterButton = true;
  sheet.getRange(`B7:${last}${end}`).format.rowHeight = 19;
  labelRow(sheet, `B6:${last}6`);
  sheet.freezePanes.freezeRows(6);
  return end;
}

prepare(invoices, 'Invoice register', 'One row per PDF. Printed totals appear once and only cleared invoices feed the close.',
        [24,13,15,13,13,10,10,15,14,15,34,24], 'M', data.invoices.length + 6);
const invoiceEnd = table(invoices,
  ['Source PDF','Result','Invoice date','Invoice ID','PO','Pages','Lines','Subtotal','Freight','Printed total','Review reason','Duplicate of'],
  data.invoices.map(doc => [doc.file, doc.status, doc.date || null, doc.invoice || null, doc.po || null, doc.page_count,
    doc.line_count, dollars(doc.subtotal_cents), dollars(doc.freight_cents), dollars(doc.total_cents), doc.reason || null,
    doc.duplicate_of || null]), 'CloseInvoices', 'M');
formatNumber(invoices, `D7:F${invoiceEnd}`, '@');
formatNumber(invoices, `I7:K${invoiceEnd}`, money);

prepare(lines, 'Invoice line register', 'Use the source PDF, physical page and audit line to locate each reading.',
        [24,8,13,13,13,11,9,13,13,12,35,12,18], 'N', data.lines.length + 6);
const lineEnd = table(lines,
  ['Source PDF','Page','Invoice ID','PO','Invoice date','SKU','Qty','Unit price','Line amount','Result','Review reason','Audit line','Read method'],
  data.lines.map(row => [row.file, row.page, row.invoice || null, row.po || null, row.date || null, row.sku || null,
    row.qty, dollars(row.unit_cents), dollars(row.amount_cents), row.status, row.short_reason || null, row.source_line,
    row.source_method === 'pixel_ocr' ? 'Pixel OCR' : 'Selectable text']), 'CloseLines', 'N');
formatNumber(lines, `D7:G${lineEnd}`, '@');
formatNumber(lines, `I7:J${lineEnd}`, money);

const held = data.lines.filter(row => row.status === 'HOLD');
const explanations = {
  exact_duplicate: 'Compare the earlier source PDF',
  item_unreadable: 'Read the marked page or obtain a clearer copy',
  po_values: 'Compare the printed quantity and price to the PO',
  receipt_qty: 'Reconcile the printed quantity to the receipt',
};
prepare(review, 'Held invoice lines', 'Review the original page before resolving a hold.',
        [24,8,13,13,11,13,31,53,12], 'J', held.length + 6);
const reviewEnd = table(review,
  ['Source PDF','Page','Invoice ID','PO','SKU','Line amount','Hold reason','Review action','Audit line'],
  held.map(row => [row.file, row.page, row.invoice || null, row.po || null, row.sku || null, dollars(row.amount_cents),
    row.short_reason, explanations[row.reason] || 'Compare the source to the matching PO and receipt', row.source_line]),
  'CloseExceptions', 'J');
formatNumber(review, `D7:F${reviewEnd}`, '@');
formatNumber(review, `G7:G${reviewEnd}`, money);
review.getRange(`H7:H${reviewEnd}`).format.font.color = '#813E23';

prepare(close, 'Invoice close', 'Fictional supplier invoices from September and October 2026. Amounts in USD.',
        [26,16,28,18,16], 'F', 27);
close.getRange('B6:D6').values = [['Close measure','Result','Basis']];
labelRow(close, 'B6:D6');
close.getRange('B7:D12').values = [
  ['Source PDFs',null,'One row per file'],
  ['Cleared invoices',null,'Whole invoice passed'],
  ['Held invoices',null,'Review every held invoice'],
  ['Cleared line records',null,'Rows marked CLEAR'],
  ['Held line records',null,'Rows marked HOLD'],
  ['Cleared invoice total',null,'Count once per cleared PDF'],
];
const dollarFormula = `=ROUND(SUMIF(Invoices!C7:C${invoiceEnd},"CLEAR",Invoices!K7:K${invoiceEnd}),2)`;
close.getRange('C7:C12').formulas = [
  [`=COUNTA(Invoices!B7:B${invoiceEnd})`],
  [`=COUNTIF(Invoices!C7:C${invoiceEnd},"CLEAR")`],
  [`=COUNTIF(Invoices!C7:C${invoiceEnd},"HOLD")`],
  [`=COUNTIF('Invoice Lines'!K7:K${lineEnd},"CLEAR")`],
  [`=COUNTIF('Invoice Lines'!K7:K${lineEnd},"HOLD")`],
  [dollarFormula],
];
close.getRange('B7:D12').format.rowHeight = 22;
close.getRange('B12:D12').format = {
  fill:'#DDECE9', font:{name:'Aptos', size:11, bold:true,color:ink}, rowHeight:26, verticalAlignment:'center'
};
formatNumber(close, 'C12', money);
close.getRange('B15:E15').values = [['Invoice month','Cleared invoices','Held invoices','Cleared USD']];
labelRow(close,'B15:E15');
const periods = [...new Set(data.invoices.map(doc => doc.date.slice(0,7)).filter(Boolean))].sort();
periods.forEach((period,index) => {
  const row = 16 + index;
  close.getRange(`B${row}`).values = [[period]];
  const month = `B${row}&"*"`;
  const dates = `Invoices!D7:D${invoiceEnd}`;
  const statuses = `Invoices!C7:C${invoiceEnd}`;
  close.getRange(`C${row}:E${row}`).formulas = [[
    `=COUNTIFS(${dates},${month},${statuses},"CLEAR")`,
    `=COUNTIFS(${dates},${month},${statuses},"HOLD")`,
    `=ROUND(SUMIFS(Invoices!K7:K${invoiceEnd},${dates},${month},${statuses},"CLEAR"),2)`,
  ]];
});
formatNumber(close,`E16:E${15 + periods.length}`,money);

const independent = {
  files: data.invoices.length,
  clearDocuments: data.invoices.filter(doc=>doc.status==='CLEAR').length,
  holdDocuments: data.invoices.filter(doc=>doc.status==='HOLD').length,
  clearLines: data.lines.filter(row=>row.status==='CLEAR').length,
  holdLines: held.length,
  clearCents: data.invoices.reduce((sum,doc)=>sum+(doc.status==='CLEAR'?doc.total_cents:0),0),
};
close.getRange('B21:F21').values = [['Source reconciliation','Workbook','Frozen CSV','Difference','Check']];
labelRow(close, 'B21:F21');
close.getRange('B22:B24').values = [['PDFs accounted for'],['Line records accounted for'],['Cleared invoice USD']];
close.getRange('C22:C24').formulas = [['=C8+C9'],['=C10+C11'],['=C12']];
close.getRange('D22:D24').values = [[independent.files],[data.lines.length],[independent.clearCents/100]];
close.getRange('E22:E24').formulas = [['=C22-D22'],['=C23-D23'],['=ROUND(C24-D24,2)']];
close.getRange('F22:F24').formulas = [['=IF(E22=0,"MATCH","CHECK")'],['=IF(E23=0,"MATCH","CHECK")'],['=IF(E24=0,"MATCH","CHECK")']];
formatNumber(close, 'C24:E24', money);
close.getRange('B26:F26').merge();
close.getRange('B26').values = [['Open Exceptions to inspect held lines. Open Invoice Lines to trace a row back to its source PDF.']];
close.getRange('B26:F26').format = {
  fill:paper, font:{name:'Aptos', size:10, color:muted}, rowHeight:23, verticalAlignment:'center'
};

workbook.recalculate();
const inspect = await workbook.inspect({kind:'table',range:'Close!B6:F24',include:'values,formulas',tableMaxRows:20,tableMaxCols:5,maxChars:4600});
console.log(inspect.ndjson);
const errorScan = await workbook.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!',options:{useRegex:true,maxResults:30}});
console.log(errorScan.ndjson);
assert.deepEqual(close.getRange('C7:C12').values.flat(), [
  independent.files,independent.clearDocuments,independent.holdDocuments,independent.clearLines,independent.holdLines,independent.clearCents/100,
]);
assert.deepEqual(close.getRange('F22:F24').values.flat(), ['MATCH','MATCH','MATCH']);
for (const [index, month] of periods.entries()) {
  const group = data.invoices.filter(doc=>doc.date.startsWith(month));
  const good = group.filter(doc=>doc.status==='CLEAR');
  assert.deepEqual(close.getRange(`C${16+index}:E${16+index}`).values[0],
                   [good.length,group.length-good.length,good.reduce((sum,doc)=>sum+doc.total_cents,0)/100]);
}
await fs.mkdir(preview, {recursive:true});
const sheets = [
  [close,'B2:F26','close'],[invoices,'B2:M13','invoices'],
  [lines,'B2:N13','lines'],[review,'B2:J13','exceptions'],
];
const recoveredIndex = data.lines.findIndex(row=>row.status==='CLEAR' && row.digit_check);
const croppedIndex = data.lines.findIndex(row=>row.status==='HOLD' && row.amount_cents===null && row.source_line);
if (recoveredIndex >= 0 && croppedIndex >= 0) sheets.push([lines,'D6:K6','focus-header'],
  [lines,`D${7+recoveredIndex}:K${7+recoveredIndex}`,'focus-clear'],
  [lines,`D${7+croppedIndex}:K${7+croppedIndex}`,'focus-hold']);
for (const [sheet,range,name] of sheets) {
  const img = await workbook.render({sheetName:sheet.name,range,scale:1.35,format:'png'});
  await fs.writeFile(path.join(preview,`${name}.png`),new Uint8Array(await img.arrayBuffer()));
}

const out = await SpreadsheetFile.exportXlsx(workbook);
await out.save(xlsx);
const reopened = await SpreadsheetFile.importXlsx(await FileBlob.load(xlsx));
assert.equal(reopened.worksheets.getItemAt(0).name,'Close');
assert.deepEqual(reopened.worksheets.getItem('Close').getRange('F22:F24').values.flat(), ['MATCH','MATCH','MATCH']);
const lineSheet = reopened.worksheets.getItem('Invoice Lines');
for (const [i,row] of data.lines.entries()) {
  const rowNumber = 7 + i;
  assert.deepEqual(lineSheet.getRange(`B${rowNumber}:K${rowNumber}`).values[0], [
    row.file,row.page,row.invoice || null,row.po || null,row.date || null,row.sku || null,
    row.qty,dollars(row.unit_cents),dollars(row.amount_cents),row.status,
  ]);
}
const reopenedClose = reopened.worksheets.getItem('Close');
const goodIndex = data.invoices.findIndex(doc=>doc.status==='CLEAR');
assert.equal(reopenedClose.getRange('C12').formulas[0][0], dollarFormula);
if (goodIndex >= 0) {
  const valueCell = reopened.worksheets.getItem('Invoices').getRange(`K${goodIndex+7}`);
  valueCell.values = [[valueCell.values[0][0] + 1]];
  reopened.recalculate();
  assert.equal(reopenedClose.getRange('C12').values[0][0], independent.clearCents/100 + 1);
  assert.equal(reopenedClose.getRange('F24').values[0][0], 'CHECK');
}
console.log(JSON.stringify({reopened:true,allLineRowsVerified:data.lines.length,inMemoryMutationDetected:goodIndex>=0,
  visualRows:{recovered:recoveredIndex+7,cropped:croppedIndex+7},...independent}));
