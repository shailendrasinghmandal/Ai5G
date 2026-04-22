/**
 * NetSlice API Server
 * 
 * Provides REST API for the NetSlice 5G network slicing backend:
 *   GET  /api/v1/stats                    — Slice metrics (throughput, PDU sessions)
 *   GET  /api/v1/subscriber/:imsi         — Read subscriber info
 *   PATCH /api/v1/subscriber/:imsi        — Switch subscriber to a slice
 *   GET  /api/v1/health                   — Health check
 * 
 * Reads from:
 *   - MongoDB (open5gs database) for subscriber/session data
 *   - Open5GS Prometheus metrics endpoints for live stats
 */

const express = require('express');
const cors = require('cors');
const { MongoClient, ObjectId } = require('mongodb');
const http = require('http');

const app = express();
app.use(cors());
app.use(express.json());

// ─── Configuration ───────────────────────────────────────────────────────────

const PORT = 9999;
const MONGO_URI = 'mongodb://127.0.0.1:27017';
const DB_NAME = 'open5gs';

// Open5GS Prometheus metrics endpoints
const METRICS_ENDPOINTS = {
  amf: { host: '127.0.0.5', port: 9090, path: '/metrics' },
  smf: { host: '127.0.0.4', port: 9090, path: '/metrics' },
  upf: { host: '127.0.0.7', port: 9090, path: '/metrics' },
};

// Slice definitions
const SLICES = [
  { sst: 1, sd: '000001', name: 'eMBB',  description: 'Enhanced Mobile Broadband' },
  { sst: 2, sd: '000002', name: 'URLLC', description: 'Ultra-Reliable Low-Latency' },
];

// ─── MongoDB Connection ──────────────────────────────────────────────────────

let db = null;

async function connectMongo() {
  const client = new MongoClient(MONGO_URI);
  await client.connect();
  db = client.db(DB_NAME);
  console.log(`[MongoDB] Connected to ${DB_NAME}`);
  return client;
}

// ─── Prometheus Metrics Scraper ──────────────────────────────────────────────

function fetchMetrics(endpoint) {
  return new Promise((resolve, reject) => {
    const req = http.get({
      hostname: endpoint.host,
      port: endpoint.port,
      path: endpoint.path,
      timeout: 3000,
    }, (res) => {
      let data = '';
      res.on('data', chunk => data += chunk);
      res.on('end', () => resolve(data));
    });
    req.on('error', (err) => resolve('')); // Return empty on error
    req.on('timeout', () => { req.destroy(); resolve(''); });
  });
}

/**
 * Parse Prometheus text format into a map of metric_name -> [{labels, value}]
 */
function parsePrometheus(text) {
  const metrics = {};
  const lines = text.split('\n');
  for (const line of lines) {
    if (!line || line.startsWith('#')) continue;
    // Match: metric_name{label1="val1",label2="val2"} value
    // or:    metric_name value
    const matchLabeled = line.match(/^(\w+)\{([^}]*)\}\s+(.+)$/);
    const matchPlain = line.match(/^(\w+)\s+(.+)$/);
    
    if (matchLabeled) {
      const [, name, labelsStr, value] = matchLabeled;
      const labels = {};
      labelsStr.split(',').forEach(pair => {
        const [k, v] = pair.split('=');
        if (k && v) labels[k.trim()] = v.replace(/"/g, '').trim();
      });
      if (!metrics[name]) metrics[name] = [];
      metrics[name].push({ labels, value: parseFloat(value) });
    } else if (matchPlain) {
      const [, name, value] = matchPlain;
      if (!metrics[name]) metrics[name] = [];
      metrics[name].push({ labels: {}, value: parseFloat(value) });
    }
  }
  return metrics;
}

// ─── API Routes ──────────────────────────────────────────────────────────────

/**
 * GET /api/v1/health
 */
app.get('/api/v1/health', (req, res) => {
  res.json({
    status: 'ok',
    timestamp: new Date().toISOString(),
    service: 'netslice-api',
    version: '1.0.0',
  });
});

/**
 * GET /api/v1/stats
 * Returns throughput, PDU session count per slice, and live metrics
 */
app.get('/api/v1/stats', async (req, res) => {
  try {
    // 1. Get subscriber/session counts from MongoDB
    const subscribers = await db.collection('subscribers').find({}).toArray();
    
    // Build per-slice stats from subscriber data
    const sliceStats = SLICES.map(sliceDef => {
      let subscriberCount = 0;
      let sessionCount = 0;
      
      for (const sub of subscribers) {
        if (!sub.slice) continue;
        for (const sl of sub.slice) {
          const slSst = sl.sst;
          const slSd = sl.sd || '';
          if (slSst === sliceDef.sst && 
              (slSd === sliceDef.sd || slSd === '' || !sliceDef.sd)) {
            subscriberCount++;
            sessionCount += (sl.session ? sl.session.length : 0);
          }
        }
      }
      
      return {
        sst: sliceDef.sst,
        sd: sliceDef.sd,
        name: sliceDef.name,
        description: sliceDef.description,
        subscribers: subscriberCount,
        pdu_sessions: sessionCount,
        qos: sliceDef.sst === 1
          ? { index: 9, arp_priority: 8, label: 'best-effort' }
          : { index: 2, arp_priority: 2, label: 'low-latency' },
      };
    });

    // 2. Scrape Prometheus metrics from Open5GS components
    const [amfRaw, smfRaw, upfRaw] = await Promise.all([
      fetchMetrics(METRICS_ENDPOINTS.amf),
      fetchMetrics(METRICS_ENDPOINTS.smf),
      fetchMetrics(METRICS_ENDPOINTS.upf),
    ]);

    const amfMetrics = parsePrometheus(amfRaw);
    const smfMetrics = parsePrometheus(smfRaw);
    const upfMetrics = parsePrometheus(upfRaw);

    // Extract key metrics
    const liveMetrics = {
      amf: {
        connected_gnb: extractMetricValue(amfMetrics, 'amf_gnb_count') ??
                       extractMetricValue(amfMetrics, 'ran_ue_count') ?? 0,
        registered_ue: extractMetricValue(amfMetrics, 'amf_ue_count') ??
                       extractMetricValue(amfMetrics, 'amf_session_count') ?? 0,
      },
      smf: {
        active_pdu_sessions: extractMetricValue(smfMetrics, 'smf_session_count') ??
                             extractMetricValue(smfMetrics, 'pdu_session_count') ?? 0,
      },
      upf: {
        rx_bytes: extractMetricValue(upfMetrics, 'upf_rx_bytes') ??
                  extractMetricValue(upfMetrics, 'upf_session_rx_bytes') ?? 0,
        tx_bytes: extractMetricValue(upfMetrics, 'upf_tx_bytes') ??
                  extractMetricValue(upfMetrics, 'upf_session_tx_bytes') ?? 0,
        rx_pkts:  extractMetricValue(upfMetrics, 'upf_rx_pkts') ??
                  extractMetricValue(upfMetrics, 'upf_session_rx_pkts') ?? 0,
        tx_pkts:  extractMetricValue(upfMetrics, 'upf_tx_pkts') ??
                  extractMetricValue(upfMetrics, 'upf_session_tx_pkts') ?? 0,
      },
    };

    // Estimate throughput from UPF bytes (simple delta-based estimation)
    const throughput = {
      rx_bps: liveMetrics.upf.rx_bytes * 8, // Cumulative — client can compute delta
      tx_bps: liveMetrics.upf.tx_bytes * 8,
      unit: 'bits (cumulative — compute delta for rate)',
    };

    res.json({
      timestamp: new Date().toISOString(),
      slices: sliceStats,
      throughput,
      live_metrics: liveMetrics,
      total_subscribers: subscribers.length,
    });
  } catch (err) {
    console.error('[/api/v1/stats] Error:', err.message);
    res.status(500).json({ error: 'Failed to fetch stats', detail: err.message });
  }
});

/**
 * GET /api/v1/subscriber/:imsi
 */
app.get('/api/v1/subscriber/:imsi', async (req, res) => {
  try {
    const { imsi } = req.params;
    const subscriber = await db.collection('subscribers').findOne({ imsi });
    if (!subscriber) {
      return res.status(404).json({ error: `Subscriber ${imsi} not found` });
    }
    res.json({
      imsi: subscriber.imsi,
      slice: subscriber.slice,
      security: {
        k: subscriber.security?.k,
        amf: subscriber.security?.amf,
        opc: subscriber.security?.opc ? '***' : null,
        sqn: subscriber.security?.sqn?.toString(),
      },
      ambr: subscriber.ambr,
    });
  } catch (err) {
    res.status(500).json({ error: 'Failed to fetch subscriber', detail: err.message });
  }
});

/**
 * PATCH /api/v1/subscriber/:imsi
 * Body: { "slice": { "sst": 2, "sd": "000002" } }
 * 
 * Sets the subscriber's default_indicator to the specified slice.
 */
app.patch('/api/v1/subscriber/:imsi', async (req, res) => {
  try {
    const { imsi } = req.params;
    const { slice: targetSlice } = req.body;

    if (!targetSlice || !targetSlice.sst) {
      return res.status(400).json({ error: 'Missing slice.sst in request body' });
    }

    const subscriber = await db.collection('subscribers').findOne({ imsi });
    if (!subscriber) {
      return res.status(404).json({ error: `Subscriber ${imsi} not found` });
    }

    // Update default_indicator: set to true for the target slice, false for others
    const updatedSlices = (subscriber.slice || []).map(sl => {
      const isTarget = sl.sst === targetSlice.sst && 
                       ((!targetSlice.sd && !sl.sd) || sl.sd === targetSlice.sd);
      return {
        ...sl,
        default_indicator: isTarget ? true : false,
      };
    });

    // Check if target slice exists in subscriber's profile
    const targetFound = updatedSlices.some(sl => 
      sl.sst === targetSlice.sst && 
      ((!targetSlice.sd && !sl.sd) || sl.sd === targetSlice.sd)
    );

    if (!targetFound) {
      return res.status(400).json({
        error: `Slice SST:${targetSlice.sst} SD:${targetSlice.sd || 'none'} not found in subscriber profile`,
        available_slices: subscriber.slice?.map(s => ({ sst: s.sst, sd: s.sd })),
      });
    }

    await db.collection('subscribers').updateOne(
      { imsi },
      { $set: { slice: updatedSlices } }
    );

    res.json({
      message: `Subscriber ${imsi} switched to slice SST:${targetSlice.sst} SD:${targetSlice.sd || 'none'}`,
      imsi,
      active_slice: targetSlice,
      all_slices: updatedSlices.map(s => ({
        sst: s.sst,
        sd: s.sd,
        default: s.default_indicator,
      })),
    });
  } catch (err) {
    res.status(500).json({ error: 'Failed to update subscriber', detail: err.message });
  }
});

// ─── ML Integration Endpoints ────────────────────────────────────────────────

const path = require('path');
const { execSync } = require('child_process');

const SQLITE_DB = path.join(__dirname, 'netslice_history.db');
const PYTHON = path.join(__dirname, 'venv', 'bin', 'python3');

/**
 * Helper: query SQLite via Python (since Node sqlite3 requires native bindings)
 */
function querySqlite(sql, params = []) {
  const script = `
import sqlite3, json, sys
conn = sqlite3.connect("${SQLITE_DB}")
conn.row_factory = sqlite3.Row
rows = conn.execute("""${sql}""", ${JSON.stringify(params)}).fetchall()
print(json.dumps([dict(r) for r in rows]))
conn.close()
`;
  try {
    const result = execSync(`${PYTHON} -c '${script.replace(/'/g, "'\\''")}'`, {
      timeout: 5000,
      encoding: 'utf-8',
    });
    return JSON.parse(result.trim());
  } catch (err) {
    return [];
  }
}

/**
 * GET /api/v1/ml/status
 * Returns ML model status: sample counts, last thresholds used, classifier state
 */
app.get('/api/v1/ml/status', (req, res) => {
  try {
    const kpiCount = querySqlite('SELECT COUNT(*) as count FROM kpi_history');
    const switchCount = querySqlite('SELECT COUNT(*) as count FROM switch_outcomes');
    const lastSwitch = querySqlite(
      'SELECT * FROM switch_outcomes ORDER BY timestamp DESC LIMIT 1'
    );
    const recentKpi = querySqlite(
      'SELECT nssai, COUNT(*) as samples, AVG(throughput_mbps) as avg_throughput, AVG(drop_rate) as avg_drop_rate, AVG(latency_ms) as avg_latency FROM kpi_history GROUP BY nssai'
    );

    const fs = require('fs');
    const classifierExists = fs.existsSync(path.join(__dirname, 'switch_classifier.pkl'));

    res.json({
      timestamp: new Date().toISOString(),
      kpi_samples_total: kpiCount[0]?.count || 0,
      switch_outcomes_total: switchCount[0]?.count || 0,
      classifier_trained: classifierExists,
      classifier_min_samples: 50,
      threshold_model_min_samples: 30,
      per_slice_stats: recentKpi,
      last_switch_event: lastSwitch[0] || null,
    });
  } catch (err) {
    res.status(500).json({ error: 'Failed to get ML status', detail: err.message });
  }
});

/**
 * GET /api/v1/ml/kpi-history?limit=50&nssai=1-000001
 */
app.get('/api/v1/ml/kpi-history', (req, res) => {
  try {
    const limit = parseInt(req.query.limit) || 50;
    const nssai = req.query.nssai;

    let rows;
    if (nssai) {
      rows = querySqlite(
        `SELECT * FROM kpi_history WHERE nssai = ? ORDER BY timestamp DESC LIMIT ${limit}`,
        [nssai]
      );
    } else {
      rows = querySqlite(
        `SELECT * FROM kpi_history ORDER BY timestamp DESC LIMIT ${limit}`
      );
    }

    res.json({ count: rows.length, samples: rows });
  } catch (err) {
    res.status(500).json({ error: 'Failed to get KPI history', detail: err.message });
  }
});

/**
 * GET /api/v1/ml/switch-outcomes?limit=20
 */
app.get('/api/v1/ml/switch-outcomes', (req, res) => {
  try {
    const limit = parseInt(req.query.limit) || 20;
    const rows = querySqlite(
      `SELECT * FROM switch_outcomes ORDER BY timestamp DESC LIMIT ${limit}`
    );
    res.json({ count: rows.length, outcomes: rows });
  } catch (err) {
    res.status(500).json({ error: 'Failed to get switch outcomes', detail: err.message });
  }
});

// ─── Helpers ─────────────────────────────────────────────────────────────────

function extractMetricValue(metrics, name) {
  const entries = metrics[name];
  if (!entries || entries.length === 0) return null;
  // Sum all values for this metric (across labels)
  return entries.reduce((sum, e) => sum + (isNaN(e.value) ? 0 : e.value), 0);
}

// ─── Start Server ────────────────────────────────────────────────────────────

async function main() {
  try {
    await connectMongo();
    
    app.listen(PORT, '0.0.0.0', () => {
      console.log(`\n╔══════════════════════════════════════════════════╗`);
      console.log(`║  NetSlice API Server running on port ${PORT}        ║`);
      console.log(`╠══════════════════════════════════════════════════╣`);
      console.log(`║  GET  /api/v1/stats              — Slice metrics ║`);
      console.log(`║  GET  /api/v1/subscriber/:imsi    — Read sub     ║`);
      console.log(`║  PATCH /api/v1/subscriber/:imsi   — Switch slice ║`);
      console.log(`║  GET  /api/v1/health              — Health check ║`);
      console.log(`╚══════════════════════════════════════════════════╝\n`);
    });
  } catch (err) {
    console.error('Failed to start server:', err);
    process.exit(1);
  }
}

main();
