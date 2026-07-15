const fs = require('fs').promises;
const path = require('path');
const crypto = require('crypto');

const RESULTS_DIR = path.join(__dirname, 'results');
const UPLOADS_DIR = path.join(__dirname, 'uploads');

async function ensureDirs() {
  await fs.mkdir(RESULTS_DIR, { recursive: true });
  await fs.mkdir(UPLOADS_DIR, { recursive: true });
}

async function savePdf(originalName, buffer) {
  await ensureDirs();
  const id = `${Date.now()}-${crypto.randomBytes(4).toString('hex')}`;
  const filename = `${id}.pdf`;
  const filepath = path.join(UPLOADS_DIR, filename);
  await fs.writeFile(filepath, buffer);
  return { filepath, filename };
}

async function saveResult(result) {
  await ensureDirs();
  const id = result.id || `${Date.now()}-${crypto.randomBytes(4).toString('hex')}`;
  const filepath = path.join(RESULTS_DIR, `${id}.json`);
  await fs.writeFile(filepath, JSON.stringify(result, null, 2));
  return id;
}

async function getResult(id) {
  const filepath = path.join(RESULTS_DIR, `${id}.json`);
  const data = await fs.readFile(filepath, 'utf-8');
  return JSON.parse(data);
}

async function listResults() {
  await ensureDirs();
  const files = await fs.readdir(RESULTS_DIR);
  const results = [];
  for (const file of files) {
    if (file.endsWith('.json')) {
      const id = file.replace('.json', '');
      try {
        const data = await getResult(id);
        // Skip non-result metadata files (e.g., demo-meta.json) that lack
        // the required result fields. Real results always have question +
        // created_at (set by server.js upload handler and seed_demo.js).
        if (data.question === undefined || data.created_at === undefined) {
          continue;
        }
        results.push({ id, question: data.question, pdf_name: data.pdf_name, created_at: data.created_at });
      } catch (e) { /* skip corrupt */ }
    }
  }
  return results.sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''));
}

module.exports = { savePdf, saveResult, getResult, listResults, ensureDirs };
