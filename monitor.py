#!/usr/bin/env python
"""
hf-price-monitor v3 — monitor completo de tudo que varia no tempo (100% HTTP leve).

Fontes coletadas:
  [A cada ~15 min]
  1. Hugging Face Inference Providers (SSR data-props):
     - snapshot.json, history.csv, hf_perf_history.csv
  2. OpenRouter Rankings (SSR Next.js RSC):
     - openrouter_snapshot.json (apps, models_week, performance, task_spend, benchmarks)
     - apps_history.csv, models_ranking_history.csv, models_tool_byok_history.csv
     - openrouter_changes.csv
  3. Provedores dos modelos cabeças (OpenRouter /<model> endpointStats):
     - providers_snapshot.json, provider_volume_history.csv
     (reqs/30m, latência p50/p95, throughput p50/p95, preço/cache/custo efetivo 95%,
      quantização, ZDR — permite cruzar App × Provedor por correlação temporal)

  [A cada ~1 hora (ou com --force)]
  4. Performance individual HF por modelo×provedor:
     - hf_models_perf_hourly.csv
  5. Performance de todos os ~188 modelos OpenRouter + weightedInputPrices/costPerRequest:
     - or_perf_hourly.csv
  6. Uso diário por modelo dos 6 apps reais (pi, omp, strix, hermes-agent, claude-code, codex):
     - app_models_daily.json (merge permanente, nunca perde histórico após 31 dias)
     - app_models_daily.csv (exportado limpo a partir do JSON)

  [A cada ~24 horas (ou com --force)]
  7. Task Spend (participação por categoria de tarefa no OpenRouter):
     - task_spend_daily.csv

Uso:
  python monitor.py          # respeita throttling (MIN_INTERVAL_S = 12 min)
  python monitor.py --force  # ignora throttling e roda todos os coletores agora
"""

import csv
import html as html_mod
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BRT = timezone(timedelta(hours=-3))

HF_PAGE_URL = "https://huggingface.co/inference/models?asc_sort=pricingOutput"
OR_RANKINGS_URL = "https://openrouter.ai/rankings"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) hf-price-monitor/3.0"

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(ROOT, "state")

SNAPSHOT_PATH = os.path.join(STATE_DIR, "snapshot.json")
HISTORY_PATH = os.path.join(STATE_DIR, "history.csv")
HF_PERF_HISTORY_PATH = os.path.join(STATE_DIR, "hf_perf_history.csv")
HF_MODELS_PERF_HOURLY_PATH = os.path.join(STATE_DIR, "hf_models_perf_hourly.csv")

OR_SNAPSHOT_PATH = os.path.join(STATE_DIR, "openrouter_snapshot.json")
APPS_HISTORY_PATH = os.path.join(STATE_DIR, "apps_history.csv")
MODELS_RANKING_HISTORY_PATH = os.path.join(STATE_DIR, "models_ranking_history.csv")
MODELS_TOOL_BYOK_PATH = os.path.join(STATE_DIR, "models_tool_byok_history.csv")
OR_CHANGES_PATH = os.path.join(STATE_DIR, "openrouter_changes.csv")
OR_PERF_HOURLY_PATH = os.path.join(STATE_DIR, "or_perf_hourly.csv")
TASK_SPEND_DAILY_PATH = os.path.join(STATE_DIR, "task_spend_daily.csv")

PROVIDERS_SNAPSHOT_PATH = os.path.join(STATE_DIR, "providers_snapshot.json")
PROVIDER_VOLUME_HISTORY_PATH = os.path.join(STATE_DIR, "provider_volume_history.csv")

APP_MODELS_DAILY_JSON = os.path.join(STATE_DIR, "app_models_daily.json")
APP_MODELS_DAILY_CSV = os.path.join(STATE_DIR, "app_models_daily.csv")

CADENCE_PATH = os.path.join(STATE_DIR, "cadence.json")
LOG_PATH = os.path.join(STATE_DIR, "last_run.log")

# Cadências
MIN_INTERVAL_S = 12 * 60
HOURLY_INTERVAL_S = 55 * 60
DAILY_INTERVAL_S = 23 * 3600

# Modelos cabeças para coleta de volume/saúde por provedor (a cada 15 min)
HEAD_MODELS = [
    "deepseek/deepseek-v4.1-flash-1214",
    "deepseek/deepseek-v4.1-flash-1017",
    "minimax/minimax-m4",
    "openai/gpt-6.2-sol",
    "anthropic/claude-opus-5.5",
]

# Apps reais de coding/agentes para histórico diário permanente por modelo
TRACKED_APPS = [
    ("pi", "https://openrouter.ai/apps/pi"),
    ("omp", "https://openrouter.ai/apps?url=" + urllib.parse.quote("https://omp.sh/", safe="")),
    ("strix", "https://openrouter.ai/apps?url=" + urllib.parse.quote("https://strix.ai/", safe="")),
    ("hermes-agent", "https://openrouter.ai/apps/hermes-agent"),
    ("claude-code", "https://openrouter.ai/apps/claude-code"),
    ("codex", "https://openrouter.ai/apps/codex"),
]


def read_last_success() -> datetime | None:
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return None
    ts_pat = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] (ok:|baseline)")
    for line in reversed(lines):
        m = ts_pat.match(line.strip())
        if m:
            return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    return None


def log_line(msg: str):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        now = datetime.now(BRT).strftime("%Y-%m-%d %H:%M:%S")
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"[{now}] {msg}\n")
        with open(LOG_PATH, encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) > 1500:
            with open(LOG_PATH, "w", encoding="utf-8") as f:
                f.writelines(lines[-1000:])
    except OSError:
        pass


def http_get(url: str, timeout: int = 45) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/json,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def decode_rsc_chunks(raw_html: str) -> str:
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', raw_html, re.S)
    parts = []
    for c in chunks:
        try:
            parts.append(json.loads('"' + c + '"'))
        except Exception:
            parts.append(c)
    return "".join(parts)


def iter_rsc_queries(full_rsc: str):
    decoder = json.JSONDecoder()
    pos = 0
    while True:
        idx = full_rsc.find('{"state":{"mutations":', pos)
        if idx == -1:
            break
        try:
            obj, end = decoder.raw_decode(full_rsc, idx)
            for q in obj.get("state", {}).get("queries", []):
                yield q.get("queryKey"), q.get("state", {}).get("data")
            pos = end
        except Exception:
            pos = idx + 20


def _tok_share(cat: dict):
    """O bloco 'tokens' do taskSpend reutiliza a chave spendShare para a fatia de tokens."""
    v = cat.get("tokenShare")
    if v is None:
        v = cat.get("spendShare")
    return round(float(v), 6) if v is not None else ""


def fmt_val(v):
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def append_csv(path: str, header: list[str], rows: list[list]):
    if not rows:
        return
    os.makedirs(STATE_DIR, exist_ok=True)
    is_new = not os.path.exists(path)
    with open(path, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(header)
        w.writerows(rows)


def load_json(path: str):
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def save_json(path: str, payload: dict):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)


# ---------------------------------------------------------------------------
# FONTE 1: Hugging Face Inference Providers
# ---------------------------------------------------------------------------

def extract_hf_props(raw: str) -> dict:
    i = raw.find('data-target="InferenceProvidersTable"')
    if i == -1:
        raise ValueError("componente InferenceProvidersTable não encontrado na página")
    j = raw.find('data-props="', i)
    if j == -1:
        raise ValueError("data-props não encontrado no InferenceProvidersTable")
    end = raw.find('"', j + 12)
    if end == -1:
        raise ValueError("fim do atributo data-props não encontrado")
    props = json.loads(html_mod.unescape(raw[j + 12 : end]))
    if "mappings" not in props:
        raise ValueError("data-props sem campo 'mappings'")
    return props


def normalize_hf(mappings: list[dict]) -> dict:
    records = {}
    for m in mappings:
        model = m.get("model", {}).get("id") or m.get("model", {}).get("name") or "?"
        provider = m.get("provider", "?")
        details = m.get("details") or {}
        pricing = details.get("pricing") or {}
        features = m.get("features") or {}
        perf = m.get("performance") or {}
        key = f"{model}|{provider}"
        records[key] = {
            "input": pricing.get("input"),
            "output": pricing.get("output"),
            "input_cache_read": pricing.get("input_cache_read"),
            "input_cache_write": pricing.get("input_cache_write"),
            "status": m.get("status"),
            "context_length": details.get("context_length"),
            "max_completion_tokens": details.get("max_completion_tokens"),
            "tool_calling": features.get("toolCalling"),
            "structured_output": features.get("structuredOutput"),
            "latency_ms": perf.get("firstTokenLatencyMs"),
            "throughput_tps": perf.get("tokensPerSecond"),
            "last_validation_ts": m.get("lastValidationTimestamp"),
        }
    return records


def diff_hf(prev_records: dict, cur_records: dict, now_iso: str):
    rows = []
    summary_counts = {"price": 0, "status": 0, "context": 0, "feature": 0, "added": 0, "removed": 0}
    report_lines = []

    for key, cur in cur_records.items():
        model, provider = key.split("|", 1)
        if key not in prev_records:
            summary_counts["added"] += 1
            rows.append([
                now_iso,
                "added",
                model,
                provider,
                "-",
                "ausente",
                f"in={fmt_val(cur.get('input'))},out={fmt_val(cur.get('output'))}",
            ])
            continue

        prev = prev_records[key]

        for field in ("input", "output", "input_cache_read", "input_cache_write"):
            old_v = prev.get(field)
            new_v = cur.get(field)
            if field not in prev and field in ("input_cache_read", "input_cache_write"):
                continue
            if old_v != new_v:
                summary_counts["price"] += 1
                rows.append([now_iso, "price", model, provider, field, fmt_val(old_v), fmt_val(new_v)])

        if prev.get("status") != cur.get("status"):
            summary_counts["status"] += 1
            rows.append([now_iso, "status", model, provider, "status", fmt_val(prev.get("status")), fmt_val(cur.get("status"))])

        for field in ("context_length", "max_completion_tokens"):
            if field not in prev:
                continue
            if prev.get(field) != cur.get(field):
                summary_counts["context"] += 1
                rows.append([now_iso, "context", model, provider, field, fmt_val(prev.get(field)), fmt_val(cur.get(field))])

        for field in ("tool_calling", "structured_output"):
            if field not in prev:
                continue
            if prev.get(field) != cur.get(field):
                summary_counts["feature"] += 1
                rows.append([now_iso, "feature", model, provider, field, fmt_val(prev.get(field)), fmt_val(cur.get(field))])

    for key in prev_records:
        if key not in cur_records:
            model, provider = key.split("|", 1)
            summary_counts["removed"] += 1
            rows.append([now_iso, "removed", model, provider, "-", "presente", "ausente"])

    append_csv(
        HISTORY_PATH,
        ["ts", "type", "model", "provider", "field", "old", "new"],
        rows,
    )

    latencies = [r["latency_ms"] for r in cur_records.values() if isinstance(r.get("latency_ms"), (int, float))]
    tps_vals = [r["throughput_tps"] for r in cur_records.values() if isinstance(r.get("throughput_tps"), (int, float))]
    in_prices = [r["input"] for r in cur_records.values() if isinstance(r.get("input"), (int, float))]
    out_prices = [r["output"] for r in cur_records.values() if isinstance(r.get("output"), (int, float))]
    n_models = len({k.split("|", 1)[0] for k in cur_records})
    n_providers = len({k.split("|", 1)[1] for k in cur_records if "|" in k})

    def median(vals):
        if not vals:
            return ""
        s = sorted(vals)
        mid = len(s) // 2
        return round((s[mid - 1] + s[mid]) / 2 if len(s) % 2 == 0 else s[mid], 4)

    append_csv(
        HF_PERF_HISTORY_PATH,
        [
            "ts",
            "mappings",
            "models",
            "providers",
            "median_input",
            "median_output",
            "median_latency_ms",
            "median_tps",
            "changes_total",
        ],
        [[
            now_iso,
            len(cur_records),
            n_models,
            n_providers,
            median(in_prices),
            median(out_prices),
            median(latencies),
            median(tps_vals),
            len(rows),
        ]],
    )

    if rows:
        report_lines.append(
            f"HF: {len(rows)} mudança(s) "
            f"(price={summary_counts['price']}, added={summary_counts['added']}, "
            f"removed={summary_counts['removed']}, status={summary_counts['status']}, "
            f"ctx={summary_counts['context']}, feat={summary_counts['feature']})"
        )

    return len(rows), len(cur_records), n_models, "\n".join(report_lines)


def collect_hf(now_iso: str, do_hourly: bool):
    raw = http_get(HF_PAGE_URL, timeout=60)
    props = extract_hf_props(raw)
    records = normalize_hf(props["mappings"])
    providers = [p.get("provider") for p in props.get("orderedInferenceProviders", [])]
    sort_key = props.get("ascSortKey")

    prev = load_json(SNAPSHOT_PATH)
    save_json(
        SNAPSHOT_PATH,
        {
            "ts": now_iso,
            "schema_version": 3,
            "providers": providers,
            "sort_key": sort_key,
            "records": records,
        },
    )

    if do_hourly:
        hourly_rows = []
        for key, r in sorted(records.items()):
            model, provider = key.split("|", 1)
            hourly_rows.append([
                now_iso,
                model,
                provider,
                r.get("status") or "",
                "" if r.get("input") is None else r.get("input"),
                "" if r.get("input_cache_read") is None else r.get("input_cache_read"),
                "" if r.get("output") is None else r.get("output"),
                "" if r.get("latency_ms") is None else r.get("latency_ms"),
                "" if r.get("throughput_tps") is None else r.get("throughput_tps"),
            ])
        append_csv(
            HF_MODELS_PERF_HOURLY_PATH,
            ["ts", "model", "provider", "status", "input", "cache_read", "output", "latency_ms", "tps"],
            hourly_rows,
        )

    if prev is None or "records" not in prev:
        n_models = len({k.split("|", 1)[0] for k in records})
        return 0, len(records), n_models, f"HF baseline: {len(records)} mapeamentos / {n_models} modelos"

    return diff_hf(prev["records"], records, now_iso)


# ---------------------------------------------------------------------------
# FONTE 2: OpenRouter Rankings (Apps, Models, Performance, TaskSpend, Benchmarks)
# ---------------------------------------------------------------------------

def extract_openrouter_rankings(raw_html: str) -> dict:
    full = decode_rsc_chunks(raw_html)
    result = {
        "apps": {},
        "models_week": [],
        "performance": [],
        "task_spend": {},
        "benchmarks": {},
    }
    for qk, data in iter_rsc_queries(full):
        if qk == ["rankings", "apps"] and isinstance(data, dict):
            result["apps"] = data
        elif qk == ["rankings", "performance"] and isinstance(data, list):
            result["performance"] = data
        elif qk == ["rankings", "taskSpend"] and isinstance(data, dict):
            result["task_spend"] = data
        elif qk == ["rankings", "benchmarks"] and isinstance(data, dict):
            result["benchmarks"] = data
        elif (
            isinstance(qk, list)
            and len(qk) >= 2
            and qk[0] == "rankings"
            and qk[1] == "models"
            and isinstance(data, list)
        ):
            result["models_week"] = data
    return result


def collect_openrouter(now_iso: str, do_hourly: bool, do_daily: bool):
    raw = http_get(OR_RANKINGS_URL, timeout=60)
    extracted = extract_openrouter_rankings(raw)

    apps_clean = {"day": [], "week": [], "month": []}
    apps_csv_rows = []

    for period in ("day", "week", "month"):
        items = sorted(
            extracted.get("apps", {}).get(period, []),
            key=lambda x: x.get("rank", 9999),
        )
        for item in items:
            app_info = item.get("app") or {}
            entry = {
                "rank": item.get("rank"),
                "app_id": item.get("app_id"),
                "slug": app_info.get("slug") or "",
                "title": app_info.get("title") or "",
                "total_tokens": int(item.get("total_tokens") or 0),
                "total_requests": int(item.get("total_requests") or 0),
                "categories": app_info.get("categories") or [],
                "origin_url": app_info.get("origin_url") or "",
            }
            apps_clean[period].append(entry)
            apps_csv_rows.append([
                now_iso,
                period,
                entry["rank"],
                entry["app_id"],
                entry["slug"],
                entry["title"],
                entry["total_tokens"],
                entry["total_requests"],
                "|".join(entry["categories"]),
                entry["origin_url"],
            ])

    bench = extracted.get("benchmarks") or {}
    weighted_in = bench.get("weightedInputPrices") or {}
    cost_per_req = bench.get("costPerRequest") or {}

    models_clean = []
    models_csv_rows = []
    models_extras_rows = []
    for m in extracted.get("models_week", []):
        prompt_t = int(m.get("total_prompt_tokens") or 0)
        comp_t = int(m.get("total_completion_tokens") or 0)
        reas_t = int(m.get("total_native_tokens_reasoning") or 0)
        cached_t = int(m.get("total_native_tokens_cached") or 0)
        reqs = int(m.get("count") or 0)
        tool_calls = int(m.get("total_tool_calls") or 0)
        tool_errs = int(m.get("requests_with_tool_call_errors") or 0)
        byok_in = int(m.get("total_byok_prompt_tokens") or 0)
        byok_out = int(m.get("total_byok_completion_tokens") or 0)
        slug = m.get("model_permaslug") or m.get("variant_permaslug") or "?"
        w_in = weighted_in.get(slug)
        c_req = cost_per_req.get(slug)
        entry = {
            "model": slug,
            "variant": m.get("variant") or "standard",
            "date": m.get("date") or "",
            "prompt_tokens": prompt_t,
            "completion_tokens": comp_t,
            "total_tokens": prompt_t + comp_t,
            "reasoning_tokens": reas_t,
            "cached_tokens": cached_t,
            "requests": reqs,
            "tool_calls": tool_calls,
            "tool_call_errors": tool_errs,
            "byok_prompt_tokens": byok_in,
            "byok_completion_tokens": byok_out,
            "weighted_input_price": w_in,
            "cost_per_request": c_req,
            "change_pct": round(float(m["change"]) * 100, 2) if m.get("change") is not None else None,
        }
        models_clean.append(entry)
        models_csv_rows.append([
            now_iso,
            entry["model"],
            entry["variant"],
            entry["prompt_tokens"],
            entry["completion_tokens"],
            entry["reasoning_tokens"],
            entry["cached_tokens"],
            entry["requests"],
            entry["change_pct"] if entry["change_pct"] is not None else "",
        ])
        models_extras_rows.append([
            now_iso,
            entry["model"],
            entry["variant"],
            tool_calls,
            tool_errs,
            byok_in,
            byok_out,
            "" if w_in is None else round(float(w_in), 6),
            "" if c_req is None else round(float(c_req), 6),
        ])

    models_clean.sort(key=lambda x: x["total_tokens"], reverse=True)

    perf_clean = []
    perf_hourly_rows = []
    for p in extracted.get("performance", []):
        slug = p.get("slug") or p.get("id")
        w_in = weighted_in.get(slug)
        c_req = cost_per_req.get(slug)
        row = {
            "slug": slug,
            "name": p.get("name"),
            "author": p.get("author"),
            "request_count": p.get("request_count"),
            "p50_latency": p.get("p50_latency"),
            "p50_throughput": p.get("p50_throughput"),
            "best_latency_provider": p.get("best_latency_provider"),
            "best_latency_price": p.get("best_latency_price"),
            "best_throughput_provider": p.get("best_throughput_provider"),
            "best_throughput_price": p.get("best_throughput_price"),
            "provider_count": p.get("provider_count"),
            "weighted_input_price": w_in,
            "cost_per_request": c_req,
        }
        perf_clean.append(row)
        if do_hourly:
            perf_hourly_rows.append([
                now_iso,
                slug,
                "" if row["request_count"] is None else row["request_count"],
                "" if row["p50_latency"] is None else row["p50_latency"],
                "" if row["p50_throughput"] is None else row["p50_throughput"],
                row["best_latency_provider"] or "",
                "" if row["best_latency_price"] is None else row["best_latency_price"],
                row["best_throughput_provider"] or "",
                "" if row["best_throughput_price"] is None else row["best_throughput_price"],
                "" if row["provider_count"] is None else row["provider_count"],
                "" if w_in is None else round(float(w_in), 6),
                "" if c_req is None else round(float(c_req), 6),
            ])

    # Task spend (diário)
    task_spend = extracted.get("task_spend") or {}
    if do_daily and task_spend:
        ts_rows = []
        spend_cats = {c.get("key"): c for c in (task_spend.get("spend") or {}).get("macroCategories", [])}
        tok_cats = {c.get("key"): c for c in (task_spend.get("tokens") or {}).get("macroCategories", [])}
        for key in sorted(set(spend_cats) | set(tok_cats)):
            sc = spend_cats.get(key) or {}
            tc = tok_cats.get(key) or {}
            ts_rows.append([
                now_iso[:10],
                now_iso,
                key,
                sc.get("label") or tc.get("label") or key,
                round(float(sc["spendShare"]), 6) if sc.get("spendShare") is not None else "",
                _tok_share(tc),
            ])
        append_csv(
            TASK_SPEND_DAILY_PATH,
            ["date", "ts", "category", "label", "spend_share", "token_share"],
            ts_rows,
        )

    # Detectar mudanças de ranking de Apps (day)
    prev_or = load_json(OR_SNAPSHOT_PATH)
    change_rows = []
    if prev_or:
        prev_day = {(a.get("slug") or a.get("title")): a for a in prev_or.get("apps", {}).get("day", [])}
        cur_day = {(a.get("slug") or a.get("title")): a for a in apps_clean["day"]}
        for k, cur_a in cur_day.items():
            if k not in prev_day:
                change_rows.append([now_iso, "app_entered", k, "rank", "fora", cur_a["rank"]])
            elif prev_day[k].get("rank") != cur_a.get("rank"):
                change_rows.append([now_iso, "app_rank", k, "rank", prev_day[k].get("rank"), cur_a["rank"]])
        for k, prev_a in prev_day.items():
            if k not in cur_day:
                change_rows.append([now_iso, "app_left", k, "rank", prev_a.get("rank"), "fora"])

    save_json(
        OR_SNAPSHOT_PATH,
        {
            "ts": now_iso,
            "apps": apps_clean,
            "models_week": models_clean,
            "performance": perf_clean,
            "task_spend": task_spend,
            "benchmarks_pricing": {
                "weighted_input_count": len(weighted_in),
                "cost_per_request_count": len(cost_per_req),
            },
        },
    )

    append_csv(
        APPS_HISTORY_PATH,
        ["ts", "period", "rank", "app_id", "slug", "title", "total_tokens", "total_requests", "categories", "origin_url"],
        apps_csv_rows,
    )
    append_csv(
        MODELS_RANKING_HISTORY_PATH,
        ["ts", "model", "variant", "prompt_tokens", "completion_tokens", "reasoning_tokens", "cached_tokens", "requests", "change_pct"],
        models_csv_rows,
    )
    append_csv(
        MODELS_TOOL_BYOK_PATH,
        ["ts", "model", "variant", "total_tool_calls", "tool_call_errors", "byok_prompt_tokens", "byok_completion_tokens", "weighted_input_price", "cost_per_request"],
        models_extras_rows,
    )
    append_csv(
        OR_CHANGES_PATH,
        ["ts", "type", "entity", "field", "old", "new"],
        change_rows,
    )
    if do_hourly and perf_hourly_rows:
        append_csv(
            OR_PERF_HOURLY_PATH,
            ["ts", "slug", "request_count", "p50_latency", "p50_throughput", "best_latency_provider", "best_latency_price", "best_throughput_provider", "best_throughput_price", "provider_count", "weighted_input_price", "cost_per_request"],
            perf_hourly_rows,
        )

    return len(apps_clean["day"]), len(models_clean), len(perf_clean), len(change_rows)


# ---------------------------------------------------------------------------
# FONTE 3: Provedores dos Modelos Cabeças (endpointStats — a cada 15 min)
# ---------------------------------------------------------------------------

def collect_head_providers(now_iso: str):
    snap_models = {}
    csv_rows = []
    ok_models = 0

    for slug in HEAD_MODELS:
        try:
            raw = http_get(f"https://openrouter.ai/{slug}", timeout=40)
            full = decode_rsc_chunks(raw)
            eps = None
            for qk, data in iter_rsc_queries(full):
                if isinstance(qk, list) and len(qk) >= 2 and qk[1] == "endpointStats" and isinstance(data, list):
                    eps = data
                    break
            if not eps:
                continue

            ok_models += 1
            parsed = []
            for it in eps:
                st = it.get("stats") or {}
                pr = it.get("pricing") or {}
                reqs = int(st.get("request_count") or 0)
                in_p = float(pr["prompt"]) * 1e6 if pr.get("prompt") else 0.0
                out_p = float(pr["completion"]) * 1e6 if pr.get("completion") else 0.0
                cache_p = float(pr["input_cache_read"]) * 1e6 if pr.get("input_cache_read") else None
                eff_in = 0.05 * in_p + 0.95 * (cache_p if cache_p is not None else in_p)
                eff_95 = round(eff_in + 0.02 * out_p, 6)
                prov = it.get("provider_display_name") or it.get("provider_name") or "?"
                entry = {
                    "provider": prov,
                    "quantization": it.get("quantization") or "",
                    "is_zdr": bool(it.get("is_zdr")),
                    "tools": bool(it.get("supports_tool_parameters")),
                    "context_length": it.get("context_length"),
                    "input": round(in_p, 6),
                    "cache_read": round(cache_p, 6) if cache_p is not None else None,
                    "output": round(out_p, 6),
                    "eff_95_cache": eff_95,
                    "reqs_30m": reqs,
                    "p50_latency_ms": st.get("p50_latency"),
                    "p95_latency_ms": st.get("p95_latency"),
                    "p50_tps": st.get("p50_throughput"),
                    "p95_tps": st.get("p95_throughput"),
                }
                parsed.append(entry)

            parsed.sort(key=lambda x: x["reqs_30m"], reverse=True)
            tot_reqs = sum(x["reqs_30m"] for x in parsed) or 1
            for x in parsed:
                x["share_pct"] = round(x["reqs_30m"] / tot_reqs * 100, 2)

            # Salva top 25 no snapshot e todos os ativos (>0 reqs, cap 25) no CSV
            snap_models[slug] = {
                "total_reqs_30m": sum(x["reqs_30m"] for x in parsed),
                "endpoint_count": len(parsed),
                "providers": parsed[:25],
            }
            for x in parsed[:25]:
                if x["reqs_30m"] <= 0:
                    continue
                csv_rows.append([
                    now_iso,
                    slug,
                    x["provider"],
                    x["quantization"],
                    "true" if x["is_zdr"] else "false",
                    "true" if x["tools"] else "false",
                    "" if x["context_length"] is None else x["context_length"],
                    x["input"],
                    "" if x["cache_read"] is None else x["cache_read"],
                    x["output"],
                    x["eff_95_cache"],
                    x["reqs_30m"],
                    x["share_pct"],
                    "" if x["p50_latency_ms"] is None else round(float(x["p50_latency_ms"]), 2),
                    "" if x["p95_latency_ms"] is None else round(float(x["p95_latency_ms"]), 2),
                    "" if x["p50_tps"] is None else round(float(x["p50_tps"]), 2),
                    "" if x["p95_tps"] is None else round(float(x["p95_tps"]), 2),
                ])
        except Exception:
            continue

    if snap_models:
        save_json(PROVIDERS_SNAPSHOT_PATH, {"ts": now_iso, "models": snap_models})
    append_csv(
        PROVIDER_VOLUME_HISTORY_PATH,
        [
            "ts", "model_slug", "provider", "quantization", "is_zdr", "tools",
            "context_length", "input_usd", "cache_read_usd", "output_usd",
            "eff_95_cache_usd", "reqs_30m", "share_pct", "p50_latency_ms",
            "p95_latency_ms", "p50_tps", "p95_tps",
        ],
        csv_rows,
    )
    return ok_models, len(csv_rows)


# ---------------------------------------------------------------------------
# FONTE 4: Uso diário por modelo dos 6 apps reais (merge permanente — 1×/hora)
# ---------------------------------------------------------------------------

def collect_tracked_apps_daily(now_iso: str):
    store = load_json(APP_MODELS_DAILY_JSON) or {"updated_at": now_iso, "apps": {}}
    apps_store = store.setdefault("apps", {})
    decoder = json.JSONDecoder()
    ok_apps = 0

    for app_key, url in TRACKED_APPS:
        try:
            raw = http_get(url, timeout=40)
            full = decode_rsc_chunks(raw)
            idx = full.find('{"data":{"daily":[')
            if idx == -1:
                continue
            daily = decoder.raw_decode(full, idx)[0]["data"]["daily"]
            app_dates = apps_store.setdefault(app_key, {})
            for d in daily:
                dt = str(d.get("x", ""))[:10]
                if not dt:
                    continue
                ys = d.get("ys") or {}
                app_dates[dt] = {k: int(v) for k, v in ys.items() if v}
            ok_apps += 1
        except Exception:
            continue

    store["updated_at"] = now_iso
    save_json(APP_MODELS_DAILY_JSON, store)

    # Exporta CSV limpo (deduplicado por app × date × model)
    os.makedirs(STATE_DIR, exist_ok=True)
    total_rows = 0
    with open(APP_MODELS_DAILY_CSV, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["app", "date", "model", "tokens", "share_pct"])
        for app_key in sorted(apps_store):
            for dt in sorted(apps_store[app_key]):
                ys = apps_store[app_key][dt]
                tot = sum(ys.values()) or 1
                for model, tok in sorted(ys.items(), key=lambda kv: kv[1], reverse=True):
                    w.writerow([app_key, dt, model, tok, round(tok / tot * 100, 3)])
                    total_rows += 1

    return ok_apps, total_rows


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main(force: bool = False):
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat(timespec="seconds")
    now_ts = now_dt.timestamp()

    cadence = load_json(CADENCE_PATH) or {}
    do_hourly = force or (now_ts - float(cadence.get("last_hourly_ts") or 0) >= HOURLY_INTERVAL_S)
    do_daily = force or (now_ts - float(cadence.get("last_daily_ts") or 0) >= DAILY_INTERVAL_S)

    parts_log = []
    reports = []
    any_ok = False

    # 1. Hugging Face
    try:
        n_changes, n_map, n_mod, rep = collect_hf(now_iso, do_hourly=do_hourly)
        any_ok = True
        parts_log.append(f"HF {n_map} map/{n_mod} mod ({n_changes} chg)")
        if rep:
            reports.append(rep)
    except Exception as e:
        parts_log.append(f"HF ERRO({type(e).__name__}: {e})")

    # 2. OpenRouter Rankings
    try:
        n_apps, n_or_mod, n_perf, n_or_chg = collect_openrouter(now_iso, do_hourly=do_hourly, do_daily=do_daily)
        any_ok = True
        parts_log.append(f"OR {n_apps} apps/{n_or_mod} mod/{n_perf} perf ({n_or_chg} rank-chg)")
        if n_or_chg:
            reports.append(f"OR: {n_or_chg} mudança(s) de ranking de apps")
    except Exception as e:
        parts_log.append(f"OR ERRO({type(e).__name__}: {e})")

    # 3. Provedores dos Modelos Cabeças (15 min)
    try:
        n_hm, n_prov_rows = collect_head_providers(now_iso)
        any_ok = True
        parts_log.append(f"PROV {n_hm}m/{n_prov_rows}r")
    except Exception as e:
        parts_log.append(f"PROV ERRO({type(e).__name__}: {e})")

    # 4. Uso diário por modelo dos 6 apps reais (1h)
    if do_hourly:
        try:
            n_ta, n_ta_rows = collect_tracked_apps_daily(now_iso)
            any_ok = True
            parts_log.append(f"APPS-DAILY {n_ta}a/{n_ta_rows}r")
        except Exception as e:
            parts_log.append(f"APPS-DAILY ERRO({type(e).__name__}: {e})")

    if any_ok:
        if do_hourly:
            cadence["last_hourly_ts"] = now_ts
        if do_daily:
            cadence["last_daily_ts"] = now_ts
        save_json(CADENCE_PATH, cadence)

    prefix = "ok:" if any_ok else "ERRO:"
    log_line(f"{prefix} " + " | ".join(parts_log))

    if reports:
        print(f"Capture {now_iso}\n" + "\n".join(reports))


def run():
    force = "--force" in sys.argv
    scheduled = "--scheduled" in sys.argv
    if not force and not scheduled:
        last = read_last_success()
        if last is not None:
            age = (datetime.now(BRT).replace(tzinfo=None) - last).total_seconds()
            if age < MIN_INTERVAL_S:
                return
    main(force=force)


if __name__ == "__main__":
    run()
