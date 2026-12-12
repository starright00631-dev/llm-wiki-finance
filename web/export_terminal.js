'use strict';
// Self-contained public financial snapshot. No local topics, weights, or notes are read.
const fs = require('node:fs');
const path = require('node:path');
const read = (name) => fs.readFileSync(path.join(__dirname, 'public', name), 'utf8');
const lab = require('./public/lab/engine');
const rows = lab.validate(JSON.parse(read('lab/disclosures.json')));
const inline = (source) => '<script>\n' + source.replace(/<\/script/gi, '<\\/script') + '\n</script>';
const html = read('terminal.html')
  .replace(
    /<link [^>]*href="lab\/terminal.css"[^>]*>/,
    () => '<style>' + read('lab/terminal.css') + '</style>',
  )
  .replace(/<script defer src="lab\/[^"]+"><\/script>/g, '')
  .replace('<a href="research.html">研报与预期 ↗</a>', '<span>离线快照</span>')
  .replace(
    '</body>',
    () =>
      inline('window.MARCUS_DATA=' + JSON.stringify(rows).replace(/</g, '\\u003c')) +
      inline(read('lab/engine.js')) +
      inline(read('lab/terminal.js')) +
      '</body>',
  );
const output = process.argv[2] || 'Marcus-terminal.html';
fs.writeFileSync(output, html, { flag: 'wx' });
console.log('Created', output);
