#!/usr/bin/env python
"""
Gera o dashboard estático (GitHub Pages) do hf-openrouter-monitor.

Lê todos os arquivos de state/, agrega em um payload JSON compacto e injeta
no template HTML (dashboard_template.html). Zero dependências externas.

Uso:
  python build_dashboard.py                    # escreve docs/index.html
  python build_dashboard.py --out caminho.html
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
TEMPLATE_PATH = os.path.join(ROOT, "dashboard_template.html")
DEFAULT_OUT = os.path.join(ROOT, "docs", "index.html")

BRT = timezone(timedelta(hours=-3))
REPO_URL = "https://github.com/ryangurgel/hf-openrouter-monitor"

APP_LABELS = {
    "pi": "Pi",
    "omp": "oh-my-pi (omp)",
    "strix": "Strix",
    "hermes-agent": "Hermes Agent",
    "claude-code": "Claude Code",
    "codex": "Codex",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def read_csv(name: str) -> list[dict]:
    path = os.path.join(STATE_DIR, name)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def read_json(name: str, default):
    path = os.path.join(STATE_DIR, name)
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def num(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if s in ("", "-", "None", "null"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def rnd(v, n=4):
    return None if v is None else round(v, n)


def parse_ts(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def brt(dt, fmt="%d/%m %H:%M"):
    return dt.astimezone(BRT).strftime(fmt)


def median(vals):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2


def short_model(slug: str) -> str:
    if not slug:
        return "?"
    name = slug.split("/")[-1]
    # deepseek-v4.1-flash-20261214 -> deepseek-v4.1-flash-1214 (mesma convenção do OpenRouter)
    return re.sub(r"-20\d{2}(\d{4})$", r"-\1", name)


def hourly(points):
    """points: lista ordenada de (dt, payload). Mantém o último ponto de cada hora."""
    out = {}
    for dt, payload in points:
        out[dt.astimezone(BRT).strftime("%Y%m%d%H")] = (dt, payload)
    return [out[k] for k in sorted(out)]


# ---------------------------------------------------------------------------
# Blocos
# ---------------------------------------------------------------------------

def build_pipeline(now):
    perf = read_csv("hf_perf_history.csv")
    caps = sorted(c for c in (parse_ts(r["ts"]) for r in perf) if c)
    last = caps[-1] if caps else None

    buckets = []
    start = (now - timedelta(hours=47)).replace(minute=0, second=0, microsecond=0)
    counts = collections.Counter(c.astimezone(BRT).strftime("%Y%m%d%H") for c in caps if c >= start)
    for i in range(48):
        h = start + timedelta(hours=i)
        buckets.append({"label": brt(h, "%d/%m %Hh"), "count": counts.get(h.astimezone(BRT).strftime("%Y%m%d%H"), 0)})

    series = []
    pts = [(parse_ts(r["ts"]), r) for r in perf]
    pts = [(d, r) for d, r in pts if d and d >= now - timedelta(days=14)]
    for dt, r in hourly(pts):
        series.append({
            "t": brt(dt),
            "tps": num(r.get("median_tps")),
            "lat": num(r.get("median_latency_ms")),
            "out": num(r.get("median_output")),
            "inp": num(r.get("median_input")),
        })

    log_entries = []
    errors_recent = 0
    try:
        with open(os.path.join(STATE_DIR, "last_run.log"), encoding="utf-8", errors="replace") as f:
            lines = [l.strip() for l in f if l.strip()]
    except OSError:
        lines = []
    for line in lines[-96:]:
        if "ERRO" in line:
            errors_recent += 1
    for line in reversed(lines[-40:]):
        m = re.match(r"^\[([^\]]+)\]\s*(.*)$", line)
        if not m:
            continue
        msg = m.group(2)
        kind = "erro" if "ERRO" in msg else ("ok" if msg.startswith("ok") else "info")
        log_entries.append({"ts": m.group(1), "kind": kind, "msg": msg.removeprefix("ok: ")})

    files = []
    for name in sorted(os.listdir(STATE_DIR)) if os.path.isdir(STATE_DIR) else []:
        path = os.path.join(STATE_DIR, name)
        if os.path.isfile(path):
            files.append({"name": name, "kb": round(os.path.getsize(path) / 1024, 1)})

    return {
        "lastCapture": last.isoformat() if last else None,
        "firstCapture": caps[0].isoformat() if caps else None,
        "captures24h": sum(1 for c in caps if now - c <= timedelta(hours=24)),
        "capturesTotal": len(caps),
        "errorsRecent": errors_recent,
        "hourly": buckets,
        "hfSeries": series,
        "log": log_entries,
        "files": files,
    }


def build_apps(or_snap, now):
    current = or_snap.get("apps") or {}
    rows = [r for r in read_csv("apps_history.csv") if r.get("period") == "day"]
    by_ts = collections.defaultdict(dict)
    for r in rows:
        dt = parse_ts(r["ts"])
        if not dt:
            continue
        key = r.get("slug") or r.get("title")
        by_ts[dt][key] = {"rank": int(num(r["rank"]) or 0), "tokens": num(r["total_tokens"]) or 0}
    ts_sorted = sorted(by_ts)

    ref = {}
    if ts_sorted:
        target = ts_sorted[-1] - timedelta(hours=24)
        ref_ts = min(ts_sorted, key=lambda t: abs((t - target).total_seconds()))
        if ref_ts != ts_sorted[-1]:
            ref = by_ts[ref_ts]

    out = {}
    for period in ("day", "week", "month"):
        lst = []
        for a in current.get(period, []):
            key = a.get("slug") or a.get("title")
            tokens = a.get("total_tokens") or 0
            reqs = a.get("total_requests") or 0
            item = {
                "key": key,
                "rank": a.get("rank"),
                "title": a.get("title") or key,
                "url": a.get("origin_url") or "",
                "categories": a.get("categories") or [],
                "tokens": tokens,
                "requests": reqs,
                "tpr": round(tokens / reqs) if reqs else None,
                "rankDelta": None,
                "growth": None,
            }
            if period == "day" and key in ref:
                item["rankDelta"] = ref[key]["rank"] - (a.get("rank") or 0)
                if ref[key]["tokens"]:
                    item["growth"] = round((tokens / ref[key]["tokens"] - 1) * 100, 1)
            elif period == "day" and ref:
                item["rankDelta"] = "new"
            lst.append(item)
        out[period] = lst

    top_keys = [a["key"] for a in sorted(out.get("day", []), key=lambda x: -x["tokens"])[:8]]
    pts = [(t, by_ts[t]) for t in ts_sorted if t >= now - timedelta(days=14)]
    hp = hourly(pts)
    series = {
        "labels": [brt(t) for t, _ in hp],
        "datasets": [
            {
                "key": k,
                "label": next((a["title"] for a in out["day"] if a["key"] == k), k),
                "data": [rnd((p.get(k) or {}).get("tokens", 0) / 1e12, 3) if k in p else None for _, p in hp],
            }
            for k in top_keys
        ],
    }
    return {"current": out, "series": series}


def build_tracked(now):
    store = read_json("app_models_daily.json", {}).get("apps", {})
    today = now.date().isoformat()
    apps = {}
    model_tokens_7d = collections.defaultdict(dict)

    for app, dates in store.items():
        ds = sorted(dates)[-60:]
        if not ds:
            continue
        totals = collections.Counter()
        for d in ds:
            for m, v in dates[d].items():
                totals[m] += v
        top = [m for m, _ in totals.most_common() if m != "Others"][:8]
        datasets = []
        for m in top:
            datasets.append({"slug": m, "label": short_model(m), "data": [dates[d].get(m, 0) for d in ds]})
        rest = [sum(dates[d].values()) - sum(dates[d].get(m, 0) for m in top) for d in ds]
        datasets.append({"slug": "Others", "label": "Outros", "data": rest})

        complete = [d for d in ds if d < today]
        last7, prev7 = complete[-7:], complete[-14:-7]
        tot7 = sum(sum(dates[d].values()) for d in last7)
        totp = sum(sum(dates[d].values()) for d in prev7)
        agg7 = collections.Counter()
        for d in last7:
            for m, v in dates[d].items():
                agg7[m] += v
        top7 = [(m, v) for m, v in agg7.most_common() if m != "Others"][:3]
        for m, v in agg7.items():
            if m != "Others" and tot7:
                model_tokens_7d[m][app] = v / tot7 * 100

        apps[app] = {
            "label": APP_LABELS.get(app, app),
            "dates": ds,
            "datasets": datasets,
            "tokens7d": tot7,
            "growth7d": round((tot7 / totp - 1) * 100, 1) if totp else None,
            "top7d": [{"slug": m, "label": short_model(m), "share": round(v / tot7 * 100, 1)} for m, v in top7] if tot7 else [],
            "window": f"{last7[0]} → {last7[-1]}" if last7 else "",
        }

    ranked = sorted(model_tokens_7d.items(), key=lambda kv: -sum(kv[1].values()))[:12]
    heat = {
        "apps": [a for a in APP_LABELS if a in apps],
        "models": [{"slug": m, "label": short_model(m), "shares": {a: round(s, 1) for a, s in sh.items()}} for m, sh in ranked],
    }
    return {"apps": apps, "heatmap": heat}


def build_providers(now):
    snap = read_json("providers_snapshot.json", {})
    models = snap.get("models") or {}
    hist = read_csv("provider_volume_history.csv")
    by_model = collections.defaultdict(lambda: collections.defaultdict(dict))
    for r in hist:
        dt = parse_ts(r["ts"])
        if not dt or dt < now - timedelta(days=14):
            continue
        by_model[r["model_slug"]][dt][r["provider"]] = num(r.get("share_pct")) or 0

    out = {}
    for slug, info in models.items():
        provs = info.get("providers") or []
        active = [p for p in provs if (p.get("reqs_30m") or 0) > 0]
        sig = [p for p in active if (p.get("share_pct") or 0) >= 1]
        lead = max(active, key=lambda p: p["reqs_30m"], default=None)
        cheap = min(sig, key=lambda p: p.get("eff_95_cache") if p.get("eff_95_cache") is not None else 1e9, default=None)
        fast = min((p for p in sig if p.get("p50_latency_ms")), key=lambda p: p["p50_latency_ms"], default=None)
        thr = max((p for p in sig if p.get("p50_tps")), key=lambda p: p["p50_tps"], default=None)

        top_names = [p["provider"] for p in provs[:8]]
        pts = sorted(by_model.get(slug, {}).items())
        hp = hourly(pts)
        series = {
            "labels": [brt(t) for t, _ in hp],
            "datasets": [{"label": n, "data": [rnd(p.get(n), 2) if n in p else 0 for _, p in hp]} for n in top_names],
        }
        out[slug] = {
            "label": short_model(slug),
            "totalReqs": info.get("total_reqs_30m") or 0,
            "endpoints": info.get("endpoint_count") or len(provs),
            "providers": provs,
            "leader": lead and {"name": lead["provider"], "share": lead.get("share_pct")},
            "cheapest": cheap and {"name": cheap["provider"], "eff": cheap.get("eff_95_cache"), "share": cheap.get("share_pct")},
            "fastest": fast and {"name": fast["provider"], "lat": fast.get("p50_latency_ms")},
            "throughput": thr and {"name": thr["provider"], "tps": thr.get("p50_tps")},
            "series": series,
        }
    return {"ts": snap.get("ts"), "models": out}


def build_models(or_snap):
    week = or_snap.get("models_week") or []
    total = sum(m.get("total_tokens") or 0 for m in week) or 1
    rows = []
    for m in week:
        prompt = m.get("prompt_tokens") or 0
        reqs = m.get("requests") or 0
        tok = m.get("total_tokens") or 0
        rows.append({
            "slug": m.get("model"),
            "label": short_model(m.get("model")),
            "tokens": tok,
            "share": round(tok / total * 100, 2),
            "requests": reqs,
            "tpr": round(tok / reqs) if reqs else None,
            "completion": m.get("completion_tokens") or 0,
            "byok": round(((m.get("byok_prompt_tokens") or 0) / prompt) * 100, 2) if prompt else None,
            "change": m.get("change_pct"),
            "costReq": m.get("cost_per_request"),
            "wIn": m.get("weighted_input_price"),
        })
    perf = []
    for p in or_snap.get("performance") or []:
        perf.append({
            "slug": p.get("slug"),
            "name": (p.get("name") or p.get("slug") or "").split(": ", 1)[-1],
            "author": p.get("author"),
            "reqs": p.get("request_count") or 0,
            "lat": p.get("p50_latency"),
            "tps": p.get("p50_throughput"),
            "providers": p.get("provider_count"),
            "wIn": p.get("weighted_input_price"),
            "costReq": p.get("cost_per_request"),
            "bestLat": p.get("best_latency_provider"),
            "bestTps": p.get("best_throughput_provider"),
        })
    return {"week": rows, "perf": perf}


def build_tasks(or_snap):
    ts = or_snap.get("task_spend") or {}
    spend = ts.get("spend") or {}
    tokens = ts.get("tokens") or {}
    tok_map = {c.get("key"): c.get("spendShare") or c.get("tokenShare") for c in tokens.get("macroCategories", [])}
    cats = []
    for c in spend.get("macroCategories", []):
        cats.append({
            "key": c.get("key"),
            "label": c.get("label"),
            "spend": rnd((c.get("spendShare") or 0) * 100, 2),
            "tokens": rnd((tok_map.get(c.get("key")) or 0) * 100, 2),
        })
    tasks = []
    for t in sorted(spend.get("tasks", []), key=lambda x: -(x.get("spendShareOfTotal") or 0))[:12]:
        tasks.append({
            "tag": t.get("tag"),
            "category": t.get("macroCategory"),
            "share": rnd((t.get("spendShareOfTotal") or 0) * 100, 2),
            "models": [
                {"label": short_model(m.get("model")), "slug": m.get("model"), "share": rnd((m.get("share") or 0) * 100, 1), "delta": rnd(m.get("deltaPp"), 1)}
                for m in (t.get("models") or [])[:5]
            ],
        })
    return {"window": spend.get("windowDays"), "categories": cats, "tasks": tasks}


def build_hf(now):
    snap = read_json("snapshot.json", {})
    records = snap.get("records") or {}
    rows = []
    for key, r in records.items():
        model, provider = key.split("|", 1)
        rows.append({
            "model": model,
            "provider": provider,
            "status": r.get("status"),
            "in": r.get("input"),
            "out": r.get("output"),
            "cache": r.get("input_cache_read"),
            "ctx": r.get("context_length"),
            "lat": r.get("latency_ms"),
            "tps": r.get("throughput_tps"),
            "tools": bool(r.get("tool_calling")),
            "json": bool(r.get("structured_output")),
        })

    by_prov = collections.defaultdict(list)
    for r in rows:
        by_prov[r["provider"]].append(r)
    leaderboard = []
    for prov, lst in by_prov.items():
        leaderboard.append({
            "provider": prov,
            "models": len(lst),
            "live": sum(1 for x in lst if x["status"] == "live"),
            "medOut": rnd(median([x["out"] for x in lst]), 4),
            "medIn": rnd(median([x["in"] for x in lst]), 4),
            "medTps": rnd(median([x["tps"] for x in lst]), 1),
            "medLat": rnd(median([x["lat"] for x in lst]), 0),
            "tools": round(sum(1 for x in lst if x["tools"]) / len(lst) * 100),
        })
    leaderboard.sort(key=lambda x: -x["models"])

    history = read_csv("history.csv")
    daily = collections.defaultdict(collections.Counter)
    start = now - timedelta(days=60)
    feed = []
    drops24 = raises24 = 0
    price7 = 0
    series = collections.defaultdict(lambda: {"in": [], "out": []})
    for h in history:
        dt = parse_ts(h["ts"])
        if not dt:
            continue
        typ = h.get("type")
        if dt >= start:
            daily[dt.astimezone(BRT).strftime("%Y-%m-%d")][typ] += 1
        old_v, new_v = num(h.get("old")), num(h.get("new"))
        pct = None
        if typ == "price" and old_v and new_v is not None and old_v > 0:
            pct = (new_v - old_v) / old_v * 100
        if typ == "price" and dt >= now - timedelta(days=7):
            price7 += 1
        if typ == "price" and dt >= now - timedelta(hours=24) and pct is not None:
            if pct < 0:
                drops24 += 1
            elif pct > 0:
                raises24 += 1
        if typ == "price" and h.get("field") in ("input", "output") and new_v is not None:
            key = f"{h['model']}|{h['provider']}"
            if key in records:
                fld = "in" if h["field"] == "input" else "out"
                series[key][fld].append([dt.isoformat(), old_v, new_v])
        if dt >= now - timedelta(days=14) and typ in ("price", "added", "removed"):
            if typ == "price" and old_v is not None and old_v >= 9.99:
                continue  # placeholders do HF (9.99) não são mudança real
            feed.append({
                "ts": dt.isoformat(),
                "type": typ,
                "model": h.get("model"),
                "provider": h.get("provider"),
                "field": h.get("field"),
                "old": h.get("old"),
                "new": h.get("new"),
                "pct": rnd(pct, 1),
            })
    feed.sort(key=lambda x: x["ts"], reverse=True)

    days = []
    for i in range(60, -1, -1):
        d = (now - timedelta(days=i)).astimezone(BRT).strftime("%Y-%m-%d")
        c = daily.get(d, {})
        days.append({"d": d[5:], "price": c.get("price", 0), "status": c.get("status", 0), "added": c.get("added", 0), "removed": c.get("removed", 0)})

    explorer = {k: v for k, v in series.items() if len(v["in"]) + len(v["out"]) >= 2}

    return {
        "ts": snap.get("ts"),
        "rows": rows,
        "summary": {
            "mappings": len(rows),
            "models": len({r["model"] for r in rows}),
            "providers": len(by_prov),
            "live": sum(1 for r in rows if r["status"] == "live"),
            "price7d": price7,
            "drops24": drops24,
            "raises24": raises24,
            "totalEvents": len(history),
            "since": history[0]["ts"] if history else None,
        },
        "leaderboard": leaderboard,
        "daily": days,
        "feed": feed[:250],
        "explorer": explorer,
    }


def build_insights(apps, tracked, providers, models, hf):
    out = []
    day = apps["current"].get("day") or []
    if day:
        top = min(day, key=lambda a: a["rank"] or 999)
        out.append({
            "tone": "indigo", "kicker": "Apps · hoje",
            "title": f"{top['title']} lidera o tráfego das últimas 24h",
            "text": f"{fmt_tok(top['tokens'])} tokens em {fmt_compact(top['requests'])} requisições (posição #{top['rank']} no ranking geral do OpenRouter).",
        })
        movers = [a for a in day if isinstance(a.get("growth"), (int, float))]
        if movers:
            best = max(movers, key=lambda a: a["growth"])
            worst = min(movers, key=lambda a: a["growth"])
            out.append({
                "tone": "green", "kicker": "Apps · momentum 24h",
                "title": f"{best['title']} {best['growth']:+.1f}% vs. 24h atrás",
                "text": f"Maior aceleração do top 20. Na outra ponta, {worst['title']} variou {worst['growth']:+.1f}%.",
            })
    week = models.get("week") or []
    if week:
        top = week[0]
        top5 = sum(m["share"] for m in week[:5])
        out.append({
            "tone": "cyan", "kicker": "Modelos · semana",
            "title": f"{top['label']} concentra {top['share']:.1f}% do top 20",
            "text": f"Os 5 maiores modelos somam {top5:.1f}% dos tokens da semana — mercado altamente concentrado.",
        })
    pmods = providers.get("models") or {}
    head = pmods.get("deepseek/deepseek-v4.1-flash-1214") or (next(iter(pmods.values())) if pmods else None)
    if head and head.get("leader") and head.get("cheapest"):
        out.append({
            "tone": "amber", "kicker": f"Provedores · {head['label']}",
            "title": f"{head['leader']['name']} lidera com {head['leader']['share']:.1f}% do volume",
            "text": f"Menor custo efetivo (95% cache) entre os relevantes: {head['cheapest']['name']} a ${head['cheapest']['eff']:.4f}/1M tokens.",
        })
    pi = (tracked.get("apps") or {}).get("pi")
    if pi and pi["top7d"]:
        t = pi["top7d"][0]
        g = pi.get("growth7d")
        out.append({
            "tone": "pink", "kicker": "Pi · últimos 7 dias",
            "title": f"{t['label']} é {t['share']:.1f}% do uso no Pi",
            "text": f"Volume de {fmt_tok(pi['tokens7d'])} tokens em 7 dias" + (f" ({g:+.1f}% vs. semana anterior)." if g is not None else "."),
        })
    s = hf.get("summary") or {}
    out.append({
        "tone": "slate", "kicker": "Hugging Face · preços",
        "title": f"{s.get('price7d', 0)} mudanças de preço em 7 dias",
        "text": f"Últimas 24h: {s.get('drops24', 0)} quedas e {s.get('raises24', 0)} altas em {s.get('mappings', 0)} endpoints de {s.get('providers', 0)} provedores.",
    })
    return out


def fmt_tok(n):
    n = n or 0
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= div:
            return f"{n / div:.2f}{suf}"
    return str(int(n))


def fmt_compact(n):
    n = n or 0
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= div:
            return f"{n / div:.1f}{suf}"
    return str(int(n))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def load_payload():
    now = datetime.now(timezone.utc)
    or_snap = read_json("openrouter_snapshot.json", {})
    pipeline = build_pipeline(now)
    apps = build_apps(or_snap, now)
    tracked = build_tracked(now)
    providers = build_providers(now)
    models = build_models(or_snap)
    tasks = build_tasks(or_snap)
    hf = build_hf(now)
    return {
        "generatedAt": now.isoformat(timespec="seconds"),
        "repo": REPO_URL,
        "orTs": or_snap.get("ts"),
        "pipeline": pipeline,
        "apps": apps,
        "tracked": tracked,
        "providers": providers,
        "models": models,
        "tasks": tasks,
        "hf": hf,
        "insights": build_insights(apps, tracked, providers, models, hf),
    }


def main():
    out_path = DEFAULT_OUT
    if "--out" in sys.argv:
        i = sys.argv.index("--out")
        if i + 1 < len(sys.argv):
            out_path = sys.argv[i + 1]
            if not os.path.isabs(out_path):
                out_path = os.path.join(ROOT, out_path)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)

    payload = load_payload()
    data_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    with open(TEMPLATE_PATH, encoding="utf-8") as f:
        template = f.read()
    html_out = template.replace("__DATA_JSON__", data_json)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html_out)
    print(f"Dashboard gerado: {out_path} ({os.path.getsize(out_path) / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
