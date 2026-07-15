'use strict';

// Simple Excel/CSV export — no external dependencies.
// Generates .csv files (Excel-compatible) to avoid exceljs dependency.
//
// Functions:
//   generateEntitiesCsv(articles)   — wiki articles → CSV
//   generateWatchlistCsv(watchlist) — coverage list → CSV

function escapeCell(value) {
  if (value === null || value === undefined) return '""';
  const s = String(value).replace(/"/g, '""');
  return `"${s}"`;
}

function rowToCsv(row) {
  return row.map(escapeCell).join(',');
}

function generateEntitiesCsv(articles) {
  const headers = ['名称', '类型', '分类', '摘要', '置信度', '来源数', '最后更新', 'Wiki路径'];
  const rows = (articles || []).map((a) => [
    a.title || '',
    a.category || '',
    Array.isArray(a.tags) ? a.tags.join('; ') : (a.tags || ''),
    a.summary || '',
    a.confidence || '',
    Array.isArray(a.sources) ? a.sources.length : 0,
    a.updated || '',
    a.slug || '',
  ]);
  return [headers, ...rows].map(rowToCsv).join('\n');
}

function generateWatchlistCsv(watchlist) {
  const headers = ['Ticker', '名称', '行业', '优先级', '添加日期', 'Topic Slug'];
  const rows = (watchlist || []).map((w) => [
    w.ticker || '',
    w.name || '',
    w.sector || '',
    w.priority || '',
    w.added_date || '',
    w.topic_slug || '',
  ]);
  return [headers, ...rows].map(rowToCsv).join('\n');
}

module.exports = { generateEntitiesCsv, generateWatchlistCsv, escapeCell };
