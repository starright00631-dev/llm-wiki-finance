#!/usr/bin/env node
/**
 * seed_demo.js — Pre-compute demo results using existing broker PDFs.
 *
 * This script:
 * 1. Calls `python web/run_pipeline_demo.py` to run the pipeline on existing data
 * 2. Saves the result to web/results/<demo-id>.json
 * 3. Prints the demo result ID so it can be linked from the landing page
 *
 * Run: node seed_demo.js
 *
 * The demo uses the EXISTING raw/papers/ data in topics/company-600353/
 * (e.g., 2026-05-21_国泰海通_旭光电子-600353.md)
 */

const { execFile } = require('child_process');
const path = require('path');
const fs = require('fs').promises;
const storage = require('./storage');

const PROJECT_ROOT = path.resolve(__dirname, '..');
const DEMO_QUESTION = '旭光电子 (600353) 的目标价是多少？什么条件下证伪？';
const DEMO_PDF_NAME = '2026-05-21_国泰海通_旭光电子-600353.md';

async function seedDemo() {
    console.log('Seeding demo data...');

    // Call Python pipeline demo script
    const scriptPath = path.join(__dirname, 'run_pipeline_demo.py');

    return new Promise((resolve, reject) => {
        execFile('python', [scriptPath], {
            cwd: PROJECT_ROOT,
            timeout: 120000,
            maxBuffer: 10 * 1024 * 1024
        }, async (err, stdout, stderr) => {
            if (err) {
                console.error('Python pipeline failed:', err.message);
                console.error('stderr:', stderr);
                reject(err);
                return;
            }

            try {
                const result = JSON.parse(stdout);

                if (result.error) {
                    console.error('Pipeline returned error:', result.error);
                    reject(new Error(result.error));
                    return;
                }

                // Add metadata
                result.id = 'demo-600353-' + Date.now();
                result.question = DEMO_QUESTION;
                result.pdf_name = DEMO_PDF_NAME;
                result.created_at = new Date().toISOString();

                // Save to storage
                const id = await storage.saveResult(result);
                console.log(`Demo result saved with ID: ${id}`);
                console.log(`View at: http://localhost:3000/result/${id}`);

                // Also save the demo ID to a file for the landing page to reference
                const demoMetaPath = path.join(__dirname, 'results', 'demo-meta.json');
                await fs.writeFile(demoMetaPath, JSON.stringify({
                    demo_result_id: id,
                    demo_question: DEMO_QUESTION,
                    demo_pdf_name: DEMO_PDF_NAME,
                    seeded_at: result.created_at
                }, null, 2));

                resolve(id);
            } catch (parseErr) {
                console.error('Failed to parse pipeline output:', parseErr.message);
                console.error('stdout (first 500):', stdout.substring(0, 500));
                reject(parseErr);
            }
        });
    });
}

// Run if called directly
if (require.main === module) {
    seedDemo().then(id => {
        console.log('Done. Demo ID:', id);
        process.exit(0);
    }).catch(err => {
        console.error('Seed failed:', err);
        process.exit(1);
    });
}

module.exports = { seedDemo };
