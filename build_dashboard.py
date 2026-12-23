#!/usr/bin/env python
"""
Gera o dashboard HTML interativo completo do hf-price-monitor v2.

Lê:
  - state/history.csv
  - state/snapshot.json
  - state/openrouter_snapshot.json
  - state/hf_perf_history.csv
  - state/last_run.log

Escreve:
  - dashboard.html (standalone, pronto para abrir no navegador)
"""

import collections
import csv
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(ROOT, "state")
HISTORY_PATH = os.path.join(STATE_DIR, "history.csv")
SNAPSHOT_PATH = os.path.join(STATE_DIR, "snapshot.json")
OR_SNAPSHOT_PATH = os.path.join(STATE_DIR, "openrouter_snapshot.json")
LOG_PATH = os.path.join(STATE_DIR, "last_run.log")
OUTPUT_HTML = os.path.join(ROOT, "dashboard.html")

BRT = timezone(timedelta(hours=-3))


def parse_float(val):
    if val is None:
        return None
    s = str(val).strip()
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_iso_to_brt(ts_str):
    dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    return dt.astimezone(BRT)


def load_json(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def load_data():
    snapshot = load_json(SNAPSHOT_PATH)
    or_snap = load_json(OR_SNAPSHOT_PATH)

    snap_records = snapshot.get("records", {})
    snap_models = {k.split("|", 1)[0] for k in snap_records.keys()}
    snap_providers = {k.split("|", 1)[1] for k in snap_records.keys() if "|" in k}
    snap_ts_brt = (
        parse_iso_to_brt(snapshot["ts"]).strftime("%d/%m/%Y %H:%M")
        if snapshot.get("ts")
        else "-"
    )

    # Snapshot table rows for HF Performance / Cache / Features explorer
    hf_snapshot_rows = []
    for k, rec in snap_records.items():
        if "|" not in k:
            continue
        model, provider = k.split("|", 1)
        hf_snapshot_rows.append({
            "model": model,
            "provider": provider,
            "input": rec.get("input"),
            "output": rec.get("output"),
            "cache_read": rec.get("input_cache_read"),
            "context": rec.get("context_length"),
            "latency_ms": rec.get("latency_ms"),
            "tps": rec.get("throughput_tps"),
            "tools": rec.get("tool_calling"),
            "structured": rec.get("structured_output"),
            "status": rec.get("status"),
        })
    hf_snapshot_rows.sort(key=lambda x: (x["tps"] is None, -(x["tps"] or 0)))

    daily = collections.defaultdict(
        lambda: {"total": 0, "price": 0, "status": 0, "removed": 0, "added": 0, "captures": set()}
    )
    hourly_captures = [set() for _ in range(24)]
    hourly_events = [0] * 24

    provider_counts = collections.defaultdict(
        lambda: {"total": 0, "price": 0, "status": 0, "removed": 0, "added": 0}
    )
    model_counts = collections.defaultdict(
        lambda: {"total": 0, "price": 0, "status": 0, "removed": 0, "added": 0}
    )
    type_counts = collections.Counter()
    unique_captures = set()

    price_series = collections.defaultdict(lambda: {"input": [], "output": []})
    recent_rows = []
    all_providers = set()

    first_dt = None
    last_dt = None
    total_rows = 0

    with open(HISTORY_PATH, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            total_rows += 1
            ts_raw = row["ts"]
            dt_brt = parse_iso_to_brt(ts_raw)
            if first_dt is None or dt_brt < first_dt:
                first_dt = dt_brt
            if last_dt is None or dt_brt > last_dt:
                last_dt = dt_brt

            day_key = dt_brt.strftime("%Y-%m-%d")
            hour = dt_brt.hour
            rtype = row["type"]
            model = row["model"]
            provider = row["provider"]
            field = row["field"]
            old_v = row["old"]
            new_v = row["new"]

            unique_captures.add(ts_raw)
            all_providers.add(provider)
            type_counts[rtype] += 1

            d = daily[day_key]
            d["total"] += 1
            if rtype in ("price", "status", "removed", "added"):
                d[rtype] += 1
            d["captures"].add(ts_raw)

            hourly_captures[hour].add(ts_raw)
            hourly_events[hour] += 1

            p = provider_counts[provider]
            p["total"] += 1
            if rtype in ("price", "status", "removed", "added"):
                p[rtype] += 1

            m = model_counts[model]
            m["total"] += 1
            if rtype in ("price", "status", "removed", "added"):
                m[rtype] += 1

            if rtype == "price" and field in ("input", "output"):
                key = f"{model}|{provider}"
                old_f = parse_float(old_v)
                new_f = parse_float(new_v)
                ts_fmt = dt_brt.strftime("%d/%m %H:%M")
                ts_iso = dt_brt.strftime("%Y-%m-%d %H:%M")
                arr = price_series[key][field]
                if not arr and old_f is not None:
                    arr.append({"t": ts_iso, "lbl": ts_fmt + " (antes)", "v": old_f})
                if new_f is not None:
                    arr.append({"t": ts_iso, "lbl": ts_fmt, "v": new_f})

            recent_rows.append({
                "ts": dt_brt.strftime("%d/%m/%Y %H:%M"),
                "type": rtype,
                "model": model,
                "provider": provider,
                "field": field,
                "old": old_v,
                "new": new_v,
            })

    daily_list = []
    if first_dt and last_dt:
        cur = first_dt.date()
        end = last_dt.date()
        while cur <= end:
            dk = cur.strftime("%Y-%m-%d")
            info = daily.get(dk)
            if info:
                daily_list.append({
                    "date": dk,
                    "label": cur.strftime("%d/%m"),
                    "total": info["total"],
                    "price": info["price"],
                    "status": info["status"],
                    "removed": info["removed"],
                    "added": info["added"],
                    "captures": len(info["captures"]),
                })
            else:
                daily_list.append({
                    "date": dk,
                    "label": cur.strftime("%d/%m"),
                    "total": 0,
                    "price": 0,
                    "status": 0,
                    "removed": 0,
                    "added": 0,
                    "captures": 0,
                })
            cur += timedelta(days=1)

    top_providers = sorted(
        [{"name": k, **v} for k, v in provider_counts.items()],
        key=lambda x: x["total"],
        reverse=True,
    )[:14]

    top_models = sorted(
        [{"name": k, **v} for k, v in model_counts.items()],
        key=lambda x: x["total"],
        reverse=True,
    )[:14]

    price_explorer = {}
    price_rankings = []
    for pair_key, fields_map in price_series.items():
        in_pts = fields_map["input"]
        out_pts = fields_map["output"]
        changes_count = max(0, len(in_pts) - 1) + max(0, len(out_pts) - 1)
        if len(in_pts) < 2 and len(out_pts) < 2:
            continue
        model, provider = pair_key.split("|", 1)
        cur_snap = snap_records.get(pair_key, {})
        price_explorer[pair_key] = {
            "model": model,
            "provider": provider,
            "input": in_pts,
            "output": out_pts,
            "current": {
                "input": cur_snap.get("input"),
                "output": cur_snap.get("output"),
                "cache_read": cur_snap.get("input_cache_read"),
                "latency_ms": cur_snap.get("latency_ms"),
                "tps": cur_snap.get("throughput_tps"),
                "status": cur_snap.get("status"),
            },
        }
        price_rankings.append({
            "key": pair_key,
            "model": model,
            "provider": provider,
            "changes": changes_count,
        })

    price_rankings.sort(key=lambda x: x["changes"], reverse=True)

    log_entries = []
    log_stats = {"total": 0, "ok": 0, "pulado": 0, "forcando": 0, "erro": 0}
    log_re = re.compile(r"^\[([^\]]+)\]\s+(.*)$")
    if os.path.exists(LOG_PATH):
        with open(LOG_PATH, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                log_stats["total"] += 1
                m = log_re.match(line)
                ts_txt, msg = (m.group(1), m.group(2)) if m else ("", line)
                if msg.startswith("ok:"):
                    kind = "ok"
                    log_stats["ok"] += 1
                elif msg.startswith("pulado"):
                    kind = "pulado"
                    log_stats["pulado"] += 1
                elif msg.startswith("forcando"):
                    kind = "forcando"
                    log_stats["forcando"] += 1
                else:
                    kind = "erro"
                    log_stats["erro"] += 1
                log_entries.append({"ts": ts_txt, "kind": kind, "msg": msg})

    log_entries.reverse()
    recent_rows.reverse()
    table_rows = recent_rows[:1200]

    days_with_changes = sum(1 for d in daily_list if d["captures"] > 0)
    total_days_span = len(daily_list)
    peak_day = max(daily_list, key=lambda x: x["total"]) if daily_list else None
    peak_cap_day = max(daily_list, key=lambda x: x["captures"]) if daily_list else None

    app_models_daily = load_json(os.path.join(STATE_DIR, "app_models_daily.json"))
    head_providers = load_json(os.path.join(STATE_DIR, "providers_snapshot.json"))

    return {
        "generatedAt": datetime.now(BRT).strftime("%d/%m/%Y %H:%M:%S"),
        "trackedAppsDaily": app_models_daily.get("apps", {}),
        "headProviders": head_providers.get("models", {}),
        "headProvidersTs": parse_iso_to_brt(head_providers["ts"]).strftime("%d/%m/%Y %H:%M") if head_providers.get("ts") else "-",
        "summary": {
            "totalEvents": total_rows,
            "uniqueCaptures": len(unique_captures),
            "daysWithChanges": days_with_changes,
            "totalDaysSpan": total_days_span,
            "firstDate": first_dt.strftime("%d/%m/%Y") if first_dt else "-",
            "lastDate": last_dt.strftime("%d/%m/%Y %H:%M") if last_dt else "-",
            "priceEvents": type_counts.get("price", 0),
            "statusEvents": type_counts.get("status", 0),
            "removedEvents": type_counts.get("removed", 0),
            "addedEvents": type_counts.get("added", 0),
            "snapMappings": len(snap_records),
            "snapModels": len(snap_models),
            "snapProviders": len(snap_providers),
            "snapTs": snap_ts_brt,
            "avgEventsPerCapture": round(total_rows / len(unique_captures), 1)
            if unique_captures
            else 0,
            "peakDay": peak_day,
            "peakCapDay": peak_cap_day,
        },
        "daily": daily_list,
        "hourly": {
            "labels": [f"{h:02d}h" for h in range(24)],
            "captures": [len(s) for s in hourly_captures],
            "events": hourly_events,
        },
        "topProviders": top_providers,
        "topModels": top_models,
        "priceRankings": price_rankings,
        "priceSeries": price_explorer,
        "providersList": sorted(all_providers),
        "tableRows": table_rows,
        "tableTotal": total_rows,
        "hfSnapshot": hf_snapshot_rows,
        "openrouter": {
            "ts": parse_iso_to_brt(or_snap["ts"]).strftime("%d/%m/%Y %H:%M") if or_snap.get("ts") else "-",
            "apps": or_snap.get("apps", {"day": [], "week": [], "month": []}),
            "modelsWeek": or_snap.get("models_week", []),
            "perfCount": len(or_snap.get("performance", [])),
        },
        "logStats": log_stats,
        "logEntries": log_entries[:250],
    }


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>HF + OpenRouter Monitor v2 — Dashboard</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js"></script>
  <style>
    :root {
      --bg: #0b1020;
      --bg-card: #121931;
      --bg-card-2: #17203d;
      --border: #253156;
      --text: #e6ecff;
      --muted: #93a3c7;
      --accent: #60a5fa;
      --green: #34d399;
      --amber: #fbbf24;
      --rose: #fb7185;
      --purple: #a78bfa;
      --cyan: #22d3ee;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: radial-gradient(circle at top right, #162144 0%, var(--bg) 45%);
      color: var(--text);
      line-height: 1.45;
    }
    .container { max-width: 1440px; margin: 0 auto; padding: 24px 20px 48px; }
    header {
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end;
      gap: 16px; margin-bottom: 24px; padding-bottom: 18px; border-bottom: 1px solid var(--border);
    }
    .title-group h1 {
      margin: 0; font-size: 1.65rem; letter-spacing: -0.02em;
      display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
    }
    .badge-live {
      font-size: 0.72rem; font-weight: 600; padding: 3px 9px; border-radius: 999px;
      background: rgba(52, 211, 153, 0.14); color: var(--green);
      border: 1px solid rgba(52, 211, 153, 0.35);
    }
    .subtitle { margin: 6px 0 0; color: var(--muted); font-size: 0.92rem; }
    .meta-pill {
      font-size: 0.82rem; color: var(--muted); background: var(--bg-card);
      border: 1px solid var(--border); border-radius: 10px; padding: 8px 12px;
    }
    .meta-pill strong { color: var(--text); }

    .kpi-grid {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 14px; margin-bottom: 22px;
    }
    .kpi {
      background: linear-gradient(180deg, var(--bg-card) 0%, #0f162c 100%);
      border: 1px solid var(--border); border-radius: 14px; padding: 16px 18px;
      position: relative; overflow: hidden;
    }
    .kpi::before {
      content: ""; position: absolute; inset: 0 0 auto 0; height: 3px;
      background: var(--kpi-color, var(--accent));
    }
    .kpi-label {
      font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em;
      color: var(--muted); margin-bottom: 6px;
    }
    .kpi-value { font-size: 1.65rem; font-weight: 700; letter-spacing: -0.02em; }
    .kpi-sub { font-size: 0.8rem; color: var(--muted); margin-top: 5px; }

    .card {
      background: var(--bg-card); border: 1px solid var(--border);
      border-radius: 14px; padding: 18px 20px; margin-bottom: 18px;
    }
    .card-header {
      display: flex; flex-wrap: wrap; justify-content: space-between;
      align-items: center; gap: 12px; margin-bottom: 14px;
    }
    .card-title { margin: 0; font-size: 1.05rem; font-weight: 600; }
    .card-desc { margin: 2px 0 0; font-size: 0.83rem; color: var(--muted); }

    .btn-group { display: flex; flex-wrap: wrap; gap: 6px; }
    .btn {
      background: var(--bg-card-2); color: var(--muted); border: 1px solid var(--border);
      border-radius: 8px; padding: 6px 12px; font-size: 0.82rem; cursor: pointer;
    }
    .btn:hover { color: var(--text); border-color: var(--accent); }
    .btn.active {
      background: rgba(96, 165, 250, 0.18); color: #dbeafe;
      border-color: var(--accent); font-weight: 600;
    }

    .grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; }
    @media (max-width: 980px) { .grid-2 { grid-template-columns: 1fr; } }

    .chart-wrap { position: relative; height: 330px; width: 100%; }
    .chart-wrap.tall { height: 370px; }
    .chart-wrap.short { height: 270px; }

    .controls-row {
      display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 12px;
    }
    select, input[type="text"] {
      background: #0d1428; color: var(--text); border: 1px solid var(--border);
      border-radius: 8px; padding: 8px 11px; font-size: 0.86rem; outline: none;
    }
    select:focus, input[type="text"]:focus { border-color: var(--accent); }
    .chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }
    .chip {
      background: #0e162c; color: var(--muted); border: 1px solid var(--border);
      border-radius: 999px; padding: 4px 10px; font-size: 0.76rem; cursor: pointer;
    }
    .chip:hover, .chip.active {
      color: var(--text); border-color: var(--cyan); background: rgba(34, 211, 238, 0.12);
    }

    .mini-stats {
      display: flex; flex-wrap: wrap; gap: 14px; font-size: 0.84rem; color: var(--muted);
      background: #0e1529; border: 1px solid var(--border); border-radius: 10px;
      padding: 10px 14px; margin-bottom: 12px;
    }
    .mini-stats strong { color: var(--text); }

    .table-wrap {
      overflow-x: auto; max-height: 410px; border: 1px solid var(--border); border-radius: 10px;
    }
    table { width: 100%; border-collapse: collapse; font-size: 0.83rem; }
    th, td {
      padding: 8px 11px; text-align: left;
      border-bottom: 1px solid rgba(37, 49, 86, 0.65); white-space: nowrap;
    }
    th {
      position: sticky; top: 0; background: #141d38; color: var(--muted);
      font-weight: 600; font-size: 0.76rem; text-transform: uppercase;
      letter-spacing: 0.04em; z-index: 1;
    }
    tr:hover td { background: rgba(96, 165, 250, 0.05); }
    tr.hl-row td { background: rgba(52, 211, 153, 0.09); }
    a { color: #93c5fd; text-decoration: none; }
    a:hover { text-decoration: underline; }

    .tag {
      display: inline-block; padding: 2px 8px; border-radius: 999px;
      font-size: 0.73rem; font-weight: 600;
    }
    .tag-price { background: rgba(96, 165, 250, 0.18); color: #93c5fd; }
    .tag-status { background: rgba(251, 191, 36, 0.18); color: #fcd34d; }
    .tag-removed { background: rgba(251, 113, 133, 0.18); color: #fda4af; }
    .tag-added { background: rgba(52, 211, 153, 0.22); color: #6ee7b7; }
    .tag-context, .tag-feature { background: rgba(167, 139, 250, 0.2); color: #c4b5fd; }
    .tag-ok { background: rgba(52, 211, 153, 0.18); color: #6ee7b7; }
    .tag-pulado { background: rgba(147, 163, 199, 0.16); color: #cbd5e1; }
    .tag-forcando { background: rgba(167, 139, 250, 0.18); color: #c4b5fd; }
    .tag-erro { background: rgba(251, 113, 133, 0.22); color: #fda4af; }

    .delta-up { color: var(--rose); font-weight: 600; }
    .delta-down { color: var(--green); font-weight: 600; }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.8rem; }
    footer { text-align: center; color: var(--muted); font-size: 0.8rem; margin-top: 24px; }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div class="title-group">
        <h1>HF + OpenRouter Monitor v2 <span class="badge-live">Coleta a cada 15 min · Zero Headless</span></h1>
        <p class="subtitle">Preços dinâmicos, cache, latência, throughput (Hugging Face) + Rankings de Apps (Pi, Hermes, Claude Code…) e Modelos (OpenRouter)</p>
      </div>
      <div class="meta-pill">
        Período HF: <strong id="metaPeriod">-</strong> · OpenRouter: <strong id="metaOr">-</strong> · Gerado: <strong id="metaGen">-</strong>
      </div>
    </header>

    <section class="kpi-grid" id="kpiGrid"></section>

    <div class="grid-2">
      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Top Apps — OpenRouter (Pi, Hermes, Claude Code…)</h2>
            <p class="card-desc">Tokens processados por app (destaque em verde para Pi e Hermes Agent)</p>
          </div>
          <div class="btn-group" id="appPeriodButtons">
            <button class="btn active" data-period="day">Hoje</button>
            <button class="btn" data-period="week">Semana</button>
            <button class="btn" data-period="month">Mês</button>
          </div>
        </div>
        <div class="chart-wrap tall"><canvas id="topAppsChart"></canvas></div>
      </section>

      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Top Modelos da Semana — OpenRouter</h2>
            <p class="card-desc">Trilhões de tokens processados (Prompt + Completion)</p>
          </div>
        </div>
        <div class="chart-wrap tall"><canvas id="orModelsChart"></canvas></div>
      </section>
    </div>

    <section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Tabela Detalhada — Top Apps (OpenRouter)</h2>
          <p class="card-desc" id="appsTableDesc"></p>
        </div>
      </div>
      <div class="table-wrap" style="max-height: 310px;">
        <table>
          <thead>
            <tr>
              <th>Rank</th>
              <th>App</th>
              <th>Tokens</th>
              <th>Requests</th>
              <th>Categorias</th>
              <th>Site</th>
            </tr>
          </thead>
          <tbody id="appsTableBody"></tbody>
        </table>
      </div>
    </section>

    <section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Uso Diário por Modelo — Apps Reais (Histórico Permanente)</h2>
          <p class="card-desc">Adoção diária dos Top 7 modelos dentro de cada agente — alterne entre Volume Absoluto (T) e % Share</p>
        </div>
        <div class="controls" style="margin:0;">
          <select id="trackedAppSelect"></select>
          <div class="btn-group" id="trackedAppModeBtns">
            <button class="btn active" data-mode="pct">% Share</button>
            <button class="btn" data-mode="abs">Volume (T)</button>
          </div>
        </div>
      </div>
      <div class="chart-wrap tall"><canvas id="trackedAppDailyChart"></canvas></div>
    </section>

    <section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Provedores dos Modelos Cabeças (OpenRouter — 30 min)</h2>
          <p class="card-desc" id="headProvDesc">Volume real de requisições por provedor, quantização, ZDR e custo efetivo com 95% de prompt cache</p>
        </div>
        <select id="headModelSelect" style="min-width: 300px;"></select>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Provedor</th>
              <th>Reqs (30m)</th>
              <th>Share</th>
              <th>Quant</th>
              <th>ZDR</th>
              <th>Input</th>
              <th>Cache Read</th>
              <th>Output</th>
              <th>Custo Efet. (95% cache)</th>
              <th>Latência p50</th>
              <th>Vel. p50</th>
            </tr>
          </thead>
          <tbody id="headProvTableBody"></tbody>
        </table>
      </div>
    </section>

    <section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Mudanças Detectadas por Dia — Hugging Face (Linhas)</h2>
          <p class="card-desc">Evolução diária por tipo de evento — clique na legenda para ligar/desligar cada linha</p>
        </div>
        <div class="btn-group" id="rangeButtons">
          <button class="btn active" data-days="0">Tudo</button>
          <button class="btn" data-days="30">30 dias</button>
          <button class="btn" data-days="14">14 dias</button>
          <button class="btn" data-days="7">7 dias</button>
        </div>
      </div>
      <div class="chart-wrap tall"><canvas id="dailyEventsChart"></canvas></div>
    </section>

    <div class="grid-2">
      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Capturas com Mudança por Dia</h2>
            <p class="card-desc">Quantas execuções por dia registraram alteração no CSV</p>
          </div>
        </div>
        <div class="chart-wrap short"><canvas id="dailyCapturesChart"></canvas></div>
      </section>

      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Atividade por Hora do Dia (Brasília)</h2>
            <p class="card-desc">Capturas com mudança e total de eventos por horário</p>
          </div>
        </div>
        <div class="chart-wrap short"><canvas id="hourlyChart"></canvas></div>
      </section>
    </div>

    <section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Evolução de Preço por Modelo × Provedor (USD / 1M tokens)</h2>
          <p class="card-desc">Inspecione a tarifa dinâmica e cortes/altas de preço Input e Output ao longo do tempo</p>
        </div>
      </div>
      <div class="controls-row">
        <select id="pricePairSelect" style="min-width: 340px; flex: 1;"></select>
        <input type="text" id="pricePairSearch" placeholder="Filtrar modelo ou provedor..." style="min-width: 220px;" />
      </div>
      <div class="chips" id="quickChips"></div>
      <div class="mini-stats" id="priceStats"></div>
      <div class="chart-wrap"><canvas id="priceEvolutionChart"></canvas></div>
    </section>

    <section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Snapshot Atual HF — Preço, Cache, Latência, Throughput & Features</h2>
          <p class="card-desc">Todos os pares ativos ordenados por velocidade (tokens/seg) — inclui Cached Input, Tools e Structured Output</p>
        </div>
      </div>
      <div class="controls-row">
        <input type="text" id="snapSearch" placeholder="Buscar modelo ou provedor no snapshot..." style="min-width: 260px; flex: 1;" />
        <select id="snapSort">
          <option value="tps">Ordenar: Maior Throughput (t/s)</option>
          <option value="latency">Ordenar: Menor Latência (ms)</option>
          <option value="output">Ordenar: Menor Preço Output</option>
          <option value="input">Ordenar: Menor Preço Input</option>
        </select>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Modelo</th>
              <th>Provedor</th>
              <th>Input</th>
              <th>Cache Read</th>
              <th>Output</th>
              <th>Contexto</th>
              <th>Latência</th>
              <th>Throughput</th>
              <th>Tools</th>
              <th>Structured</th>
            </tr>
          </thead>
          <tbody id="snapTableBody"></tbody>
        </table>
      </div>
    </section>

    <div class="grid-2">
      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Top Provedores com Mais Mudanças</h2>
            <p class="card-desc">Quebrado por preço, status e remoção</p>
          </div>
        </div>
        <div class="chart-wrap tall"><canvas id="topProvidersChart"></canvas></div>
      </section>

      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Top Modelos com Mais Mudanças</h2>
            <p class="card-desc">Modelos que mais sofreram alterações no período</p>
          </div>
        </div>
        <div class="chart-wrap tall"><canvas id="topModelsChart"></canvas></div>
      </section>
    </div>

    <section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Registro de Mudanças Recentes (HF)</h2>
          <p class="card-desc" id="tableSubtitle"></p>
        </div>
      </div>
      <div class="controls-row">
        <select id="filterType">
          <option value="">Todos os tipos</option>
          <option value="price">Preço (price)</option>
          <option value="added">Novo (added)</option>
          <option value="removed">Remoção (removed)</option>
          <option value="status">Status (status)</option>
          <option value="context">Contexto (context)</option>
          <option value="feature">Feature (feature)</option>
        </select>
        <select id="filterProvider">
          <option value="">Todos os provedores</option>
        </select>
        <input type="text" id="filterText" placeholder="Buscar modelo..." style="min-width: 240px; flex: 1;" />
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Data/Hora (BRT)</th>
              <th>Tipo</th>
              <th>Modelo</th>
              <th>Provedor</th>
              <th>Campo</th>
              <th>Anterior → Novo</th>
              <th>Variação</th>
            </tr>
          </thead>
          <tbody id="historyTableBody"></tbody>
        </table>
      </div>
    </section>

    <section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Auditoria de Execuções Recentes (last_run.log)</h2>
          <p class="card-desc" id="logSubtitle"></p>
        </div>
      </div>
      <div class="table-wrap" style="max-height: 280px;">
        <table>
          <thead>
            <tr>
              <th>Data/Hora</th>
              <th>Status</th>
              <th>Detalhe</th>
            </tr>
          </thead>
          <tbody id="logTableBody"></tbody>
        </table>
      </div>
    </section>

    <footer>
      Gerado por <code>build_dashboard.py</code> · Coletor <code>monitor.py</code> (v2 · 15 min · HTTP leve).
    </footer>
  </div>

  <script>
    const DATA = __DATA_JSON__;

    const fmtInt = (n) => Number(n || 0).toLocaleString('pt-BR');
    const fmtUsd = (n) => n == null ? '-' : '$' + Number(n).toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
    const fmtTokens = (n) => {
      n = Number(n || 0);
      if (n >= 1e12) return (n / 1e12).toFixed(2) + 'T';
      if (n >= 1e9) return (n / 1e9).toFixed(1) + 'B';
      if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M';
      return fmtInt(n);
    };

    Chart.defaults.color = '#93a3c7';
    Chart.defaults.borderColor = 'rgba(37, 49, 86, 0.55)';
    Chart.defaults.font.family = 'Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';

    document.getElementById('metaPeriod').textContent = `${DATA.summary.firstDate} → ${DATA.summary.lastDate}`;
    document.getElementById('metaOr').textContent = DATA.openrouter.ts;
    document.getElementById('metaGen').textContent = DATA.generatedAt;

    const s = DATA.summary;
    const orDayApps = DATA.openrouter.apps.day || [];
    const piApp = orDayApps.find(a => a.slug === 'pi');
    const hermesApp = orDayApps.find(a => a.slug === 'hermes-agent');

    const kpis = [
      {
        label: 'Capturas HF com Mudança',
        value: fmtInt(s.uniqueCaptures),
        sub: `${s.daysWithChanges} dias ativos · agora roda a cada 15 min`,
        color: '#22d3ee'
      },
      {
        label: 'Total de Mudanças HF',
        value: fmtInt(s.totalEvents),
        sub: `${fmtInt(s.priceEvents)} preço · ${fmtInt(s.statusEvents)} status · ${fmtInt(s.removedEvents)} rem.`,
        color: '#60a5fa'
      },
      {
        label: 'Snapshot HF Atual',
        value: `${fmtInt(s.snapMappings)} pares`,
        sub: `${fmtInt(s.snapModels)} modelos · ${fmtInt(s.snapProviders)} provedores (+latência/tps/cache)`,
        color: '#a78bfa'
      },
      {
        label: 'Pi (OpenRouter Hoje)',
        value: piApp ? `#${piApp.rank} · ${fmtTokens(piApp.total_tokens)}` : '-',
        sub: piApp ? `${fmtTokens(piApp.total_requests)} requests hoje` : 'sem dados',
        color: '#34d399'
      },
      {
        label: 'Hermes Agent (Hoje)',
        value: hermesApp ? `#${hermesApp.rank} · ${fmtTokens(hermesApp.total_tokens)}` : '-',
        sub: hermesApp ? `${fmtTokens(hermesApp.total_requests)} requests hoje` : 'sem dados',
        color: '#fbbf24'
      },
      {
        label: 'OpenRouter Coletado',
        value: `${orDayApps.length} apps / ${DATA.openrouter.perfCount} perf`,
        sub: `${(DATA.openrouter.modelsWeek || []).length} top modelos da semana`,
        color: '#fb7185'
      }
    ];

    document.getElementById('kpiGrid').innerHTML = kpis.map(k => `
      <div class="kpi" style="--kpi-color:${k.color}">
        <div class="kpi-label">${k.label}</div>
        <div class="kpi-value">${k.value}</div>
        <div class="kpi-sub">${k.sub}</div>
      </div>
    `).join('');

    // OpenRouter Top Apps Chart + Table
    let topAppsChart = null;
    function renderApps(period) {
      const items = (DATA.openrouter.apps[period] || []).slice(0, 15);
      const labels = items.map(a => `#${a.rank} ${a.title}`);
      const colors = items.map(a => {
        if (a.slug === 'pi') return '#34d399';
        if (a.slug === 'hermes-agent') return '#fbbf24';
        if (a.slug === 'claude-code') return '#a78bfa';
        return '#60a5fa';
      });

      if (topAppsChart) topAppsChart.destroy();
      topAppsChart = new Chart(document.getElementById('topAppsChart'), {
        type: 'bar',
        data: {
          labels,
          datasets: [{
            label: 'Tokens (Trilhões)',
            data: items.map(a => Number((a.total_tokens / 1e12).toFixed(3))),
            backgroundColor: colors
          }]
        },
        options: {
          indexAxis: 'y',
          responsive: true,
          maintainAspectRatio: false,
          plugins: {
            legend: { display: false },
            tooltip: {
              callbacks: {
                label: (ctx) => {
                  const a = items[ctx.dataIndex];
                  return `${fmtTokens(a.total_tokens)} tokens · ${fmtTokens(a.total_requests)} reqs`;
                }
              }
            }
          },
          scales: {
            x: { beginAtZero: true, title: { display: true, text: 'Trilhões de tokens (T)' } }
          }
        }
      });

      const periodLbl = period === 'day' ? 'Hoje' : period === 'week' ? 'Semana' : 'Mês';
      document.getElementById('appsTableDesc').textContent = `Período selecionado: ${periodLbl} · Atualizado em ${DATA.openrouter.ts}`;
      document.getElementById('appsTableBody').innerHTML = (DATA.openrouter.apps[period] || []).map(a => {
        const isHl = a.slug === 'pi' || a.slug === 'hermes-agent';
        return `
          <tr class="${isHl ? 'hl-row' : ''}">
            <td class="mono">#${a.rank}</td>
            <td><strong>${a.title}</strong> ${a.slug ? `<span class="mono" style="color:var(--muted)">(${a.slug})</span>` : ''}</td>
            <td class="mono">${fmtTokens(a.total_tokens)}</td>
            <td class="mono">${fmtTokens(a.total_requests)}</td>
            <td>${(a.categories || []).join(', ') || '-'}</td>
            <td>${a.origin_url ? `<a href="${a.origin_url}" target="_blank" rel="noopener">${a.origin_url.replace(/^https?:\/\//, '').slice(0, 32)}</a>` : '-'}</td>
          </tr>
        `;
      }).join('');
    }

    renderApps('day');
    document.querySelectorAll('#appPeriodButtons .btn').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('#appPeriodButtons .btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        renderApps(btn.dataset.period);
      });
    });

    // OpenRouter Top Models Week Chart
    const orModels = (DATA.openrouter.modelsWeek || []).slice(0, 14);
    new Chart(document.getElementById('orModelsChart'), {
      type: 'bar',
      data: {
        labels: orModels.map(m => {
          const name = m.model + (m.variant && m.variant !== 'standard' ? `:${m.variant}` : '');
          return name.length > 34 ? '…' + name.slice(-33) : name;
        }),
        datasets: [
          {
            label: 'Prompt (T tokens)',
            data: orModels.map(m => Number((m.prompt_tokens / 1e12).toFixed(3))),
            backgroundColor: '#60a5fa'
          },
          {
            label: 'Completion (T tokens)',
            data: orModels.map(m => Number((m.completion_tokens / 1e12).toFixed(3))),
            backgroundColor: '#34d399'
          }
        ]
      },
      options: {
        indexAxis: 'y',
        responsive: true,
        maintainAspectRatio: false,
        scales: {
          x: { stacked: true, beginAtZero: true, title: { display: true, text: 'Trilhões de tokens (T)' } },
          y: { stacked: true }
        },
        plugins: {
          tooltip: {
            callbacks: {
              title: (ctx) => orModels[ctx[0].dataIndex].model,
              afterBody: (ctx) => {
                const m = orModels[ctx[0].dataIndex];
                return `Requests: ${fmtTokens(m.requests)} | Variação: ${m.change_pct != null ? m.change_pct + '%' : '-'}`;
              }
            }
          }
        }
      }
    });

    // Daily Events & Daily Captures (HF)
    let dailyEventsChart = null;
    let dailyCapturesChart = null;

    function renderDailyCharts(daysFilter) {
      const slice = daysFilter > 0 ? DATA.daily.slice(-daysFilter) : DATA.daily;
      const labels = slice.map(d => d.label);

      if (dailyEventsChart) dailyEventsChart.destroy();
      dailyEventsChart = new Chart(document.getElementById('dailyEventsChart'), {
        type: 'line',
        data: {
          labels,
          datasets: [
            {
              label: 'Total de mudanças',
              data: slice.map(d => d.total),
              borderColor: '#60a5fa',
              backgroundColor: 'rgba(96, 165, 250, 0.14)',
              borderWidth: 2.4,
              fill: true,
              tension: 0.25,
              pointRadius: daysFilter && daysFilter <= 30 ? 3 : 1.5
            },
            {
              label: 'Preço (price)',
              data: slice.map(d => d.price),
              borderColor: '#34d399',
              borderWidth: 2,
              tension: 0.25,
              pointRadius: daysFilter && daysFilter <= 30 ? 2.5 : 1
            },
            {
              label: 'Status (status)',
              data: slice.map(d => d.status),
              borderColor: '#fbbf24',
              borderWidth: 1.8,
              tension: 0.25,
              pointRadius: daysFilter && daysFilter <= 30 ? 2.5 : 1
            },
            {
              label: 'Remoções (removed)',
              data: slice.map(d => d.removed),
              borderColor: '#fb7185',
              borderWidth: 1.8,
              tension: 0.25,
              pointRadius: daysFilter && daysFilter <= 30 ? 2.5 : 1
            }
          ]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: 'index', intersect: false },
          scales: { y: { beginAtZero: true, title: { display: true, text: 'Mudanças' } } }
        }
      });

      if (dailyCapturesChart) dailyCapturesChart.destroy();
      dailyCapturesChart = new Chart(document.getElementById('dailyCapturesChart'), {
        type: 'line',
        data: {
          labels,
          datasets: [{
            label: 'Capturas com mudança',
            data: slice.map(d => d.captures),
            borderColor: '#22d3ee',
            backgroundColor: 'rgba(34, 211, 238, 0.16)',
            borderWidth: 2.2,
            fill: true,
            tension: 0.25,
            pointRadius: daysFilter && daysFilter <= 30 ? 3 : 1.5
          }]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: { y: { beginAtZero: true, title: { display: true, text: 'Capturas / dia' } } }
        }
      });
    }

    renderDailyCharts(0);
    document.querySelectorAll('#rangeButtons .btn').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('#rangeButtons .btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        renderDailyCharts(Number(btn.dataset.days));
      });
    });

    new Chart(document.getElementById('hourlyChart'), {
      type: 'line',
      data: {
        labels: DATA.hourly.labels,
        datasets: [
          {
            label: 'Capturas com mudança',
            data: DATA.hourly.captures,
            borderColor: '#a78bfa',
            backgroundColor: 'rgba(167, 139, 250, 0.18)',
            borderWidth: 2.2,
            fill: true,
            tension: 0.3,
            yAxisID: 'y'
          },
          {
            label: 'Total de eventos',
            data: DATA.hourly.events,
            borderColor: '#60a5fa',
            borderDash: [5, 4],
            borderWidth: 1.8,
            tension: 0.3,
            yAxisID: 'y1'
          }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: 'index', intersect: false },
        scales: {
          y: { beginAtZero: true, position: 'left', title: { display: true, text: 'Capturas' } },
          y1: { beginAtZero: true, position: 'right', grid: { drawOnChartArea: false }, title: { display: true, text: 'Eventos' } }
        }
      }
    });

    // Price Evolution Explorer
    const pairSelect = document.getElementById('pricePairSelect');
    const pairSearch = document.getElementById('pricePairSearch');
    const quickChips = document.getElementById('quickChips');
    const priceStats = document.getElementById('priceStats');
    let priceChart = null;

    function populatePairSelect(filterStr = '') {
      const q = filterStr.trim().toLowerCase();
      const filtered = DATA.priceRankings.filter(r =>
        !q || r.model.toLowerCase().includes(q) || r.provider.toLowerCase().includes(q)
      );
      const currentVal = pairSelect.value;
      pairSelect.innerHTML = filtered.map(r =>
        `<option value="${r.key}">${r.model} — ${r.provider} (${r.changes} alterações)</option>`
      ).join('');
      if (filtered.some(r => r.key === currentVal)) pairSelect.value = currentVal;
      else if (filtered.length > 0) pairSelect.value = filtered[0].key;
      if (pairSelect.value) renderPriceChart(pairSelect.value);
    }

    const chipItems = [
      ...DATA.priceRankings.slice(0, 4),
      ...DATA.priceRankings.filter(r => r.provider !== 'primeintellect').slice(0, 5)
    ];
    quickChips.innerHTML = chipItems.map(r =>
      `<button class="chip" data-key="${r.key}">${r.model.split('/').pop()} · ${r.provider} (${r.changes})</button>`
    ).join('');
    quickChips.querySelectorAll('.chip').forEach(ch => {
      ch.addEventListener('click', () => {
        pairSearch.value = '';
        populatePairSelect('');
        pairSelect.value = ch.dataset.key;
        renderPriceChart(ch.dataset.key);
      });
    });

    function renderPriceChart(key) {
      const item = DATA.priceSeries[key];
      if (!item) return;
      quickChips.querySelectorAll('.chip').forEach(c => c.classList.toggle('active', c.dataset.key === key));

      const timeMap = new Map();
      item.input.forEach(p => {
        if (!timeMap.has(p.t)) timeMap.set(p.t, { lbl: p.lbl, input: null, output: null });
        timeMap.get(p.t).input = p.v;
      });
      item.output.forEach(p => {
        if (!timeMap.has(p.t)) timeMap.set(p.t, { lbl: p.lbl, input: null, output: null });
        timeMap.get(p.t).output = p.v;
      });

      const sortedKeys = Array.from(timeMap.keys()).sort();
      const labels = [], inVals = [], outVals = [];
      let lastIn = null, lastOut = null;
      for (const tk of sortedKeys) {
        const e = timeMap.get(tk);
        if (e.input !== null) lastIn = e.input;
        if (e.output !== null) lastOut = e.output;
        labels.push(e.lbl); inVals.push(lastIn); outVals.push(lastOut);
      }

      const validIn = item.input.map(p => p.v);
      const validOut = item.output.map(p => p.v);
      const calcVar = (arr) => {
        if (arr.length < 2 || arr[0] === 0) return '-';
        const pct = ((arr[arr.length - 1] - arr[0]) / arr[0]) * 100;
        return `${pct > 0 ? '+' : ''}${pct.toFixed(1)}%`;
      };

      priceStats.innerHTML = `
        <span><strong>Modelo:</strong> ${item.model}</span>
        <span><strong>Provedor:</strong> ${item.provider}</span>
        <span><strong>Input:</strong> ${validIn.length ? `${fmtUsd(validIn[0])} → ${fmtUsd(validIn[validIn.length - 1])} (${calcVar(validIn)})` : '-'}</span>
        <span><strong>Output:</strong> ${validOut.length ? `${fmtUsd(validOut[0])} → ${fmtUsd(validOut[validOut.length - 1])} (${calcVar(validOut)})` : '-'}</span>
        <span><strong>Cache Read:</strong> ${fmtUsd(item.current.cache_read)}</span>
        <span><strong>Latência / TPS:</strong> ${item.current.latency_ms ? (item.current.latency_ms/1000).toFixed(2)+'s' : '-'} / ${item.current.tps ? item.current.tps+' t/s' : '-'}</span>
      `;

      if (priceChart) priceChart.destroy();
      priceChart = new Chart(document.getElementById('priceEvolutionChart'), {
        type: 'line',
        data: {
          labels,
          datasets: [
            { label: 'Input (USD/1M)', data: inVals, borderColor: '#34d399', borderWidth: 2.2, stepped: true, pointRadius: labels.length > 80 ? 1.5 : 3 },
            { label: 'Output (USD/1M)', data: outVals, borderColor: '#60a5fa', borderWidth: 2.2, stepped: true, pointRadius: labels.length > 80 ? 1.5 : 3 }
          ]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: 'index', intersect: false },
          scales: { y: { beginAtZero: true, title: { display: true, text: 'USD / 1M tokens' } } }
        }
      });
    }

    pairSelect.addEventListener('change', () => renderPriceChart(pairSelect.value));
    pairSearch.addEventListener('input', () => populatePairSelect(pairSearch.value));
    populatePairSelect('');

    // HF Snapshot Table (Performance + Cache + Features)
    const snapSearch = document.getElementById('snapSearch');
    const snapSort = document.getElementById('snapSort');
    const snapBody = document.getElementById('snapTableBody');

    function renderSnapTable() {
      const q = snapSearch.value.trim().toLowerCase();
      const sortBy = snapSort.value;
      let rows = DATA.hfSnapshot.filter(r =>
        !q || r.model.toLowerCase().includes(q) || r.provider.toLowerCase().includes(q)
      );
      rows.sort((a, b) => {
        if (sortBy === 'tps') return (b.tps || -1) - (a.tps || -1);
        if (sortBy === 'latency') return (a.latency_ms ?? 1e9) - (b.latency_ms ?? 1e9);
        if (sortBy === 'output') return (a.output ?? 1e9) - (b.output ?? 1e9);
        if (sortBy === 'input') return (a.input ?? 1e9) - (b.input ?? 1e9);
        return 0;
      });
      snapBody.innerHTML = rows.slice(0, 150).map(r => `
        <tr>
          <td class="mono">${r.model}</td>
          <td>${r.provider}</td>
          <td class="mono">${fmtUsd(r.input)}</td>
          <td class="mono">${fmtUsd(r.cache_read)}</td>
          <td class="mono">${fmtUsd(r.output)}</td>
          <td class="mono">${r.context ? fmtInt(r.context) : '-'}</td>
          <td class="mono">${r.latency_ms != null ? (r.latency_ms / 1000).toFixed(2) + 's' : '-'}</td>
          <td class="mono">${r.tps != null ? r.tps + ' t/s' : '-'}</td>
          <td>${r.tools ? 'Sim' : 'Não'}</td>
          <td>${r.structured ? 'Sim' : 'Não'}</td>
        </tr>
      `).join('');
    }
    snapSearch.addEventListener('input', renderSnapTable);
    snapSort.addEventListener('change', renderSnapTable);
    renderSnapTable();

    function makeStackedBar(canvasId, items) {
      new Chart(document.getElementById(canvasId), {
        type: 'bar',
        data: {
          labels: items.map(i => i.name.length > 34 ? '…' + i.name.slice(-33) : i.name),
          datasets: [
            { label: 'Preço', data: items.map(i => i.price), backgroundColor: '#34d399' },
            { label: 'Status', data: items.map(i => i.status), backgroundColor: '#fbbf24' },
            { label: 'Remoção', data: items.map(i => i.removed), backgroundColor: '#fb7185' }
          ]
        },
        options: {
          indexAxis: 'y',
          responsive: true,
          maintainAspectRatio: false,
          scales: { x: { stacked: true, beginAtZero: true }, y: { stacked: true } }
        }
      });
    }
    makeStackedBar('topProvidersChart', DATA.topProviders);
    makeStackedBar('topModelsChart', DATA.topModels);

    // Recent History Table
    const filterType = document.getElementById('filterType');
    const filterProvider = document.getElementById('filterProvider');
    const filterText = document.getElementById('filterText');
    const tbody = document.getElementById('historyTableBody');
    filterProvider.innerHTML += DATA.providersList.map(p => `<option value="${p}">${p}</option>`).join('');

    function formatDelta(row) {
      if (row.type !== 'price') return '-';
      const o = parseFloat(row.old), n = parseFloat(row.new);
      if (isNaN(o) || isNaN(n) || o === 0) return '-';
      const pct = ((n - o) / o) * 100;
      return `<span class="${pct > 0 ? 'delta-up' : 'delta-down'}">${pct > 0 ? '+' : ''}${pct.toFixed(1)}%</span>`;
    }

    function renderTable() {
      const t = filterType.value, p = filterProvider.value, q = filterText.value.trim().toLowerCase();
      const filtered = DATA.tableRows.filter(r =>
        (!t || r.type === t) && (!p || r.provider === p) &&
        (!q || r.model.toLowerCase().includes(q) || r.provider.toLowerCase().includes(q))
      );
      const shown = filtered.slice(0, 250);
      document.getElementById('tableSubtitle').textContent =
        `Exibindo ${fmtInt(shown.length)} de ${fmtInt(filtered.length)} filtrados (janela das últimas ${fmtInt(DATA.tableRows.length)} de ${fmtInt(DATA.tableTotal)} mudanças totais)`;
      tbody.innerHTML = shown.map(r => `
        <tr>
          <td class="mono">${r.ts}</td>
          <td><span class="tag tag-${r.type}">${r.type}</span></td>
          <td class="mono">${r.model}</td>
          <td>${r.provider}</td>
          <td class="mono">${r.field}</td>
          <td class="mono">${r.old} → ${r.new}</td>
          <td>${formatDelta(r)}</td>
        </tr>
      `).join('');
    }
    filterType.addEventListener('change', renderTable);
    filterProvider.addEventListener('change', renderTable);
    filterText.addEventListener('input', renderTable);
    renderTable();

    // Log Audit
    const ls = DATA.logStats;
    document.getElementById('logSubtitle').textContent =
      `Log: ${fmtInt(ls.ok)} checks OK, ${fmtInt(ls.pulado)} pulados (antigo), ${fmtInt(ls.forcando)} catch-ups, ${fmtInt(ls.erro)} erros`;
    document.getElementById('logTableBody').innerHTML = DATA.logEntries.map(e => `
      <tr>
        <td class="mono">${e.ts}</td>
        <td><span class="tag tag-${e.kind}">${e.kind}</span></td>
        <td class="mono">${e.msg}</td>
      </tr>
    `).join('');

    // Tracked Apps Daily (pi, omp, strix, hermes-agent, claude-code, codex)
    const appDailyData = DATA.trackedAppsDaily || {};
    const appSel = document.getElementById('trackedAppSelect');
    const appKeys = Object.keys(appDailyData);
    const PALETTE = ['#38bdf8', '#34d399', '#fbbf24', '#fb7185', '#a78bfa', '#f97316', '#2dd4bf', '#94a3b8'];
    let appDailyChart = null;
    let appDailyMode = 'pct';

    if (appKeys.length) {
      appSel.innerHTML = appKeys.map(k => `<option value="${k}">${k}</option>`).join('');
      if (appKeys.includes('pi')) appSel.value = 'pi';

      function renderTrackedAppDaily() {
        const key = appSel.value;
        const byDate = appDailyData[key] || {};
        const dates = Object.keys(byDate).sort();
        const totalsByModel = {};
        dates.forEach(dt => {
          Object.entries(byDate[dt] || {}).forEach(([m, v]) => {
            totalsByModel[m] = (totalsByModel[m] || 0) + v;
          });
        });
        const topModels = Object.entries(totalsByModel)
          .filter(([m]) => m !== 'Others')
          .sort((a, b) => b[1] - a[1])
          .slice(0, 7)
          .map(([m]) => m);

        const datasets = topModels.map((m, idx) => ({
          label: m.includes('/') ? m.split('/')[1] : m,
          data: dates.map(dt => {
            const ys = byDate[dt] || {};
            const v = ys[m] || 0;
            if (appDailyMode === 'abs') return +(v / 1e12).toFixed(4);
            const tot = Object.values(ys).reduce((s, x) => s + x, 0) || 1;
            return +(v / tot * 100).toFixed(2);
          }),
          borderColor: PALETTE[idx % PALETTE.length],
          backgroundColor: PALETTE[idx % PALETTE.length] + '22',
          tension: 0.25,
          pointRadius: 2,
          borderWidth: 2,
        }));

        if (appDailyChart) appDailyChart.destroy();
        appDailyChart = new Chart(document.getElementById('trackedAppDailyChart'), {
          type: 'line',
          data: { labels: dates.map(d => d.slice(5)), datasets },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            interaction: { mode: 'index', intersect: false },
            scales: {
              y: {
                beginAtZero: true,
                title: { display: true, text: appDailyMode === 'pct' ? '% Share no App' : 'Trilhões de Tokens (T)' }
              }
            }
          }
        });
      }

      appSel.addEventListener('change', renderTrackedAppDaily);
      document.querySelectorAll('#trackedAppModeBtns .btn').forEach(btn => {
        btn.addEventListener('click', () => {
          document.querySelectorAll('#trackedAppModeBtns .btn').forEach(b => b.classList.remove('active'));
          btn.classList.add('active');
          appDailyMode = btn.dataset.mode;
          renderTrackedAppDaily();
        });
      });
      renderTrackedAppDaily();
    }

    // Head Models Providers (30m)
    const headProvs = DATA.headProviders || {};
    const hmSel = document.getElementById('headModelSelect');
    const hmKeys = Object.keys(headProvs);
    if (hmKeys.length) {
      hmSel.innerHTML = hmKeys.map(k => `<option value="${k}">${k}</option>`).join('');
      function renderHeadProvs() {
        const slug = hmSel.value;
        const info = headProvs[slug] || { providers: [], total_reqs_30m: 0, endpoint_count: 0 };
        document.getElementById('headProvDesc').textContent =
          `Atualizado ${DATA.headProvidersTs} — ${fmtInt(info.total_reqs_30m)} reqs nos últimos 30 min distribuídas em ${info.endpoint_count} endpoints`;
        document.getElementById('headProvTableBody').innerHTML = (info.providers || []).map(p => `
          <tr>
            <td><strong>${p.provider}</strong></td>
            <td class="mono">${fmtInt(p.reqs_30m)}</td>
            <td class="mono">${p.share_pct != null ? p.share_pct.toFixed(1) + '%' : '-'}</td>
            <td class="mono">${p.quantization || '-'}</td>
            <td>${p.is_zdr ? 'Sim' : 'Não'}</td>
            <td class="mono">${fmtUsd(p.input)}</td>
            <td class="mono">${fmtUsd(p.cache_read)}</td>
            <td class="mono">${fmtUsd(p.output)}</td>
            <td class="mono"><strong>${fmtUsd(p.eff_95_cache)}</strong></td>
            <td class="mono">${p.p50_latency_ms != null ? (p.p50_latency_ms / 1000).toFixed(2) + 's' : '-'}</td>
            <td class="mono">${p.p50_tps != null ? Math.round(p.p50_tps) + ' t/s' : '-'}</td>
          </tr>
        `).join('');
      }
      hmSel.addEventListener('change', renderHeadProvs);
      renderHeadProvs();
    }
  </script>
</body>
</html>
"""


def main():
    out_path = OUTPUT_HTML
    if "--out" in sys.argv:
        idx = sys.argv.index("--out")
        if idx + 1 < len(sys.argv):
            out_path = sys.argv[idx + 1]
            if not os.path.isabs(out_path):
                out_path = os.path.join(ROOT, out_path)
    out_dir = os.path.dirname(out_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    data = load_data()
    data_json = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    html_out = HTML_TEMPLATE.replace("__DATA_JSON__", data_json)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html_out)
    size_kb = os.path.getsize(out_path) / 1024
    print(f"Dashboard gerado: {out_path} ({size_kb:.1f} KB)")


if __name__ == "__main__":
    main()
