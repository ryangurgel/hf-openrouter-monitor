# HF & OpenRouter Monitor

Monitor contínuo e 100% em nuvem de **preços, latência, throughput, provedores e adoção real por apps** no **Hugging Face Inference Providers** e no **OpenRouter**.

- **Dashboard ao vivo (GitHub Pages):** https://ryangurgel.github.io/hf-openrouter-monitor/
- **Execução:** 100% automática via **GitHub Actions** a cada **15 minutos** (zero dependência de PC local, zero custo, zero browser headless).

---

## Decisões de arquitetura

1. **Repositório público + 100% GitHub Actions (mais seguro para o free tier):**
   - Em repositórios públicos, o GitHub Actions tem **minutos gratuitos ilimitados** — sem risco de estourar a cota mensal de 2.000 minutos de repositórios privados.
   - Todas as fontes coletadas são **dados públicos** (SSR HTML/JSON do Hugging Face e do OpenRouter), sem credenciais, tokens ou dados pessoais.
   - Evita o limite de **10 ms de CPU** do Cloudflare Worker gratuito, já que páginas de modelos do OpenRouter (`endpointStats`) chegam a ~2,8 MB de HTML cada.
   - O mesmo script `monitor.py` (Python puro, biblioteca padrão, zero dependências externas) roda em ~15s no runner `ubuntu-latest`.

2. **Cadência em 3 camadas (controlada por `state/cadence.json`):**
   - **A cada 15 min (`--scheduled`):** mudanças de preço/status/contexto/features no HF, rankings de apps/modelos no OpenRouter (incluindo tool calls, erros de tool e BYOK) e volume de requisições (janela 30 min) por provedor nos modelos cabeças.
   - **A cada 1 hora:** performance individual de todos os mapeamentos HF (`modelo × provedor`), performance dos ~188 modelos do OpenRouter (`p50_latency`, `p50_throughput`, `weighted_input_price`, `cost_per_request`) e merge permanente do uso diário por modelo nos principais agentes de código.
   - **A cada 24 horas:** participação de gasto e tokens por categoria de tarefa (`taskSpend`).

3. **Preservação permanente do histórico diário por app:**
   - O OpenRouter expõe apenas uma janela rolante de **31 dias** por app. O coletor faz merge/upsert em `state/app_models_daily.json` e exporta `state/app_models_daily.csv`, preservando o histórico permanentemente mesmo depois que o site descarta dias antigos.

4. **Base para cruzamento `App × Provedor`:**
   - Como o OpenRouter não publica diretamente a matriz `app × provedor`, coletamos em paralelo a cada 15 min o volume dos apps (`apps_history.csv`) e o volume/preço/custo efetivo com 95% de cache por provedor (`provider_volume_history.csv`), permitindo análise de correlação temporal e filtro técnico (`tool_calling`, contexto longo, `is_zdr`).

---

## Estrutura de dados em `state/`

| Arquivo | Cadência | Conteúdo |
|---|---|---|
| `history.csv` | 15 min | Histórico de mudanças HF (`price`, `status`, `context`, `feature`, `added`, `removed`) |
| `snapshot.json` | 15 min | Estado atual completo do HF Inference Providers |
| `hf_perf_history.csv` | 15 min | Mediana agregada de preço, latência e throughput no HF |
| `apps_history.csv` | 15 min | Série temporal Top Apps do OpenRouter (`day`, `week`, `month`) |
| `models_ranking_history.csv` | 15 min | Top 20 modelos da semana no OpenRouter (prompt, completion, reasoning, cached, requests) |
| `models_tool_byok_history.csv` | 15 min | Tool calls, erros de tool calling, tokens BYOK, preço ponderado e custo/req |
| `openrouter_changes.csv` | 15 min | Mudanças de posição no ranking diário de apps |
| `openrouter_snapshot.json` | 15 min | Snapshot completo do OpenRouter `/rankings` |
| `provider_volume_history.csv` | 15 min | Volume (`reqs_30m`), `% share`, quantização, ZDR, custo efetivo (95% cache) e p50/p95 por provedor dos modelos cabeças |
| `providers_snapshot.json` | 15 min | Estado atual dos provedores dos modelos cabeças |
| `hf_models_perf_hourly.csv` | 1 hora | Série horária individual de latência e throughput por `modelo × provedor` no HF |
| `or_perf_hourly.csv` | 1 hora | Série horária dos ~188 modelos do OpenRouter + preços ponderados |
| `app_models_daily.json` / `.csv` | 1 hora | Histórico diário permanente por modelo em `pi`, `omp`, `strix`, `hermes-agent`, `claude-code` e `codex` |
| `task_spend_daily.csv` | 24 horas | Participação de gasto e tokens por categoria de tarefa no OpenRouter |
| `last_run.log` | 15 min | Log enxuto das últimas 1.000 execuções |

---

## Uso local (opcional)

```bash
# Coleta respeitando cadências (ignora throttling de 12 min)
python monitor.py --scheduled

# Força todos os coletores (15m + 1h + 24h)
python monitor.py --force

# Gera o dashboard HTML
python build_dashboard.py --out docs/index.html
```
