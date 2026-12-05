# Arena Multi-Bot — Guia Completo das 4 Estratégias Autónomas (4 × 500 €)

Este documento descreve a arquitetura **Arena Multi-Bot** integrada no módulo **06 · Bot Trader**, onde **4 estratégias institucionais independentes** competem lado a lado nas mesmas condições reais de mercado (cada uma com a sua carteira isolada de **500,00 €**, **0,15%** de slippage + comissões por ordem e **gaps de abertura reais**).

---

## 1. Arquitetura "1 Recolha de Dados → 4 Cérebros" (Render Free Tier)

Para manter o consumo de memória e pedidos de rede ultraleve no plano gratuito do Render, **não existem 4 jobs paralelos a descarregar dados**. O `APScheduler` ([scheduler.py](backend/app/services/scheduler.py)) mantém exatamente o ciclo único:

```mermaid
flowchart TD
    S["Ciclo Único APScheduler (15m Ações EUA 14:30–21:00 PT / 15m Cripto 24/7)"] --> F["1. Recolha Única Partilhada: Watchlist (60 EUA + 30 Cripto) + ~7.000 Ações EUA (sepa_leaders, volume_breakouts, small_mid_growth)"]
    F --> L["2. Batch OHLCV Ao Vivo (15mo) nos Top 45 candidatos + Cache partilhada de Fundamentais/Notícias"]
    L --> B1["🟢 Bot 1: Minervini SEPA/VCP (500€)"]
    L --> B2["⚡ Bot 2: Qullamaggie Momentum (500€)"]
    L --> B3["🏛️ Bot 3: Institucional O'Neil/Morales (500€)"]
    L --> B4["🌀 Bot 4: Weinstein & TTM Squeeze (500€)"]
    B1 --> DB["SQLite (5 tabelas com bot_id) + Telegram com Prefixo + Backup Cloud (state-backup)"]
    B2 --> DB
    B3 --> DB
    B4 --> DB
```

- **Monitorização a cada 5 minutos (`bot_monitor_positions`):** agrega todos os tickers únicos abertos nos 4 bots, descarrega cada ticker **uma única vez** e aplica as regras de saída autênticas do respetivo `bot_id`.
- **Semáforo Macro 100% Desativado:** nenhum dos 4 bots bloqueia compras nem reduz o tamanho por cor de semáforo; todos operam sempre com alocação normal `1/7` (~14,2% da equity por posição). O campo `macro_regime` continua gravado no `entry_snapshot_json` apenas para auditoria estatística.
- **Regras Comuns Isoladas por Bot:**
  - Capital inicial independente de **500,00 €** (ações fracionadas + câmbio EUR/USD ao vivo).
  - Limites independentes por bot: **máx. 7 posições totais**, **máx. 2 no mesmo setor**, **máx. 3 em cripto**. Dois bots diferentes *podem* comprar o mesmo ativo em simultâneo.
  - **Slippage + Comissões:** `0,15%` na compra e `0,15%` na venda (configurável por bot).
  - **Gaps Reais (`STOP_LOSS_GAP`):** se um ativo abrir abaixo do stop num novo pregão, fecha obrigatoriamente ao **preço real de abertura**.
  - **Cooldown Independente:** **5 dias** pós-`STOP_LOSS` / `STOP_LOSS_GAP` por `(bot_id, ticker)`.
  - **Alertas Telegram com Prefixo:** `🟢 [MINERVINI]`, `⚡ [QULLAMAGGIE]`, `🏛️ [INSTITUCIONAL]`, `🌀 [WEINSTEIN]`.

---

## 2. Comparativo Rápido dos 4 Bots

| Característica | 🟢 `minervini` | ⚡ `qullamaggie` | 🏛️ `institucional` | 🌀 `weinstein_squeeze` |
| :--- | :--- | :--- | :--- | :--- |
| **Gatilhos** | VCP Breakout (`0%..+3%`, Vol ≥ 1,5x) | **EP** (Gap ≥ +8%, Vol ≥ 3x) ou **HTF** (Impulso ≥ +30%, ATR50 ≤ 5x) | **Pocket Pivot** (Vol > máx. queda 10d) ou **3WT** (≤ 1,5% ações / ≤ 3% cripto) | **TTM Squeeze Fire** (≥ 4 barras) ou **Stage 1→2** (Vol ≥ 2,0x) |
| **Pré-Filtros Chave** | Stage 2 (8/8), Score VCP ≥ 65, VDU | ADR% ≥ 4% (ações) / ≥ 5% (cripto) | Volume Rating **A ou B**, sem venda massiva de insiders | Stage 2 / 1→2A (SMA 150), **Mansfield RS > 0**, Preço **> AVWAP** |
| **Earnings** | Bloqueia ≤ 14d | **EP:** permite dia 0/+1 (catalisador!); bloqueia 2–14d. **HTF:** bloqueia ≤ 14d | Bloqueia ≤ 14d | Bloqueia ≤ 14d |
| **Stop Técnico Real** | Última contração VCP × `0,995` (**≤ 7%**) | Mínimo do Dia **LOD × `0,995`** (**≤ 1× ADR%** e **≤ 7,5%/8%**) | Abaixo EMA 10/SMA 50 (`× 0,992`) ou mínimo 3WT (**≤ 7%**) | Mais apertado entre **AVWAP** e Swing Low × `0,995` (**≤ 7%**) |
| **Saída Parcial** | **50% em 2,0R** + Breakeven | **40% ou 50%** em **2,0R** *ou* após **4 sessões ≥ 1,5R** + Breakeven | **🏆 8-Week Hold** se +20% em 15d úteis; senão **50% em +20% ou 2,5R** + Breakeven | **50% em 2,0R** + Breakeven |
| **Trailing (2.ª Metade)** | Fecho diário `< EMA 10` *(ou `SMA 20`)* | Fecho diário `< SMA 10` *(ou `SMA 20`)* | **2 fechos consecutivos `< EMA 10`** *(ou `< SMA 50`)* | Fecho `< SMA 50` *(ou `SMA 150` / `AVWAP`)* **ou Stage 3/4** |

---

## 3. Especificação Detalhada de Cada Estratégia

### 🟢 BOT 1: `minervini` — Minervini SEPA / VCP
Mantido 100% fiel à implementação original ([GUIA_BOT_MINERVINI.md](GUIA_BOT_MINERVINI.md)):
- **Critérios:** Trend Template Stage 2 (8/8), contrações VCP progressivamente menores desde o topo da base (`T1 > T2 > T3`) + VDU, rompimento `0%..+3%` do pivô, Volume Projetado `≥ 1,5x`, Stop Técnico Real abaixo da última contração `≤ 7%`, Earnings `> 14d` e VADER não fortemente negativo.
- **Priority Score (0–100):** 35% RS (+5 pts `RS New High`) • 25% Aperto do Stop • 20% Volume • 15% Setor Top 3 • 5% Proximidade ao Pivô.
- **Saídas:** Stop Inicial (c/ Gaps) → 50% em `2,0R` + Breakeven → Fecho diário abaixo de `EMA 10` (ou `SMA 20`).

---

### ⚡ BOT 2: `qullamaggie` — Qullamaggie Momentum (EP & HTF)
Focado em líderes explosivos de elevado `ADR%` reutilizando `quant_signals.py`:
- **Pré-Filtros:** Liquidez aprovada; `ADR% (20d) ≥ 4,0%` em ações e `≥ 5,0%` em cripto (ativos lentos rejeitados com `"ADR% insuficiente"`); VADER não fortemente negativo.
- **Setup A — Episodic Pivot (`EP`):**
  - Gap de abertura (ou arranque intraday em cripto) `≥ +8,0%` vindo de uma base não-parabólica (`ganho prévio 60d ≤ 120%`).
  - Volume Projetado `≥ 3,0x` média 50d (mínimo `2,5x` na primeira hora dos EUA, `14:30–15:30` Lisboa).
  - Preço a segurar na metade superior da vela e acima da abertura.
  - **Exceção de Earnings:** **não bloqueia** se os resultados forem hoje/ontem (`days_to_earnings` em `0..1`); bloqueia apenas resultados futuros agendados a `2–14` dias.
- **Setup B — High Tight Flag / Momentum (`HTF`):**
  - Impulso prévio `≥ +30%` nos últimos 1–3 meses acima de `SMA 20` e `SMA 50` ascendentes (ou sinal `HTF` ativo).
  - Bandeira ordenada de 5–25 sessões junto à EMA 10/SMA 20.
  - **Filtro de Extensão ATR:** `(Preço - SMA 50) / ATR(14) ≤ 5,0` (se acima, rejeita com `"Extensão ATR acima da SMA 50 excessiva"`).
  - Rompimento `0%..+3,5%` do topo da bandeira com Volume Projetado `≥ 1,5x` e sem Earnings nos próximos 14 dias.
- **Stop LOD Real:** `Mínimo do Dia × 0,995`, com travão rígido duplo: **`Risco Real ≤ 1,0 × ADR%`** **E** **`≤ 7,5%`** (configurável até `8,0%`).
- **Priority Score (0–100):** 25 pts Qualidade `ADR%` (pico 5%–10%) • 25 pts Volume Projetado (até 4,5x) • 25 pts Momentum/RS • 15 pts Eficiência `Stop / ADR%` • 10 pts Setup (`EP` extremo) + Setor Top 3.
- **Saídas:** Stop LOD → Parcial (`40%` ou `50%`, configurável) no que vier primeiro: **`2,0R`** ou **4 sessões com lucro aberto `≥ 1,5R`** + Breakeven → Fecho diário abaixo de **`SMA 10`** (padrão) ou `SMA 20`.

---

### 🏛️ BOT 3: `institucional` — Institucional (O'Neil / CAN SLIM / Morales)
Focado em pegadas de acumulação institucional precoce reutilizando `quant_signals.py` e `advanced_analytics.py`:
- **Pré-Filtros:** Preço `> SMA 50` com `SMA 50 > SMA 200` (ou `SMA 200` ascendente) e RS positivo; **Volume Rating `A` ou `B`** (`compute_volume_quality` — rejeita `C/D/E`); Earnings `> 14d`; VADER não fortemente negativo; sem venda massiva de insiders / distribuição severa (`fetch_institutional_and_quarterly`).
- **Setup A — Pocket Pivot (`PP`):**
  - Vela de alta a arrancar junto à `EMA 10` ou `SMA 50` (distância `≤ +2,5%`, não esticada acima do pivô).
  - **Regra exata de volume:** `Volume Projetado de hoje > maior volume de um dia de queda nos últimos 10 pregões`.
- **Setup B — 3 Weeks Tight (`3WT`):**
  - 3 fechos semanais consecutivos com amplitude `≤ 1,5%` (ações) ou `≤ 3,0%` (cripto), rompendo `0%..+3,0%` acima do máximo das 3 semanas com Volume Projetado `≥ 1,4x`.
- **Stop Técnico Real:** Em `PP`, abaixo da média de apoio (`EMA 10`/`SMA 50 × 0,992`) ou mínimo da vela; em `3WT`, abaixo do mínimo das 3 semanas (`× 0,995`). Limite rígido **`≤ 7,0%`** (configurável até `8,0%`).
- **Priority Score (0–100):** 25 pts Volume Rating A/B + Up/Down Ratio • 25 pts **Code 33 + Insiders** *(em cripto redistribuídos: +15 pts Volume/PP dominance + 10 pts RS Rating)* • 25 pts Força do Gatilho (margem `Vol / MaxDown10d` ou aperto `3WT`) • 15 pts RS + Setor Top 3 • 10 pts Aperto do Stop.
- **Saídas:**
  1. Stop Inicial (c/ Gaps).
  2. **Regra das 8 Semanas (`🏆 8-WEEK HOLD`):** se ganhar **`≥ +20%`** nos primeiros **15 dias úteis** (21 dias de calendário), ativa a badge `🏆 8-WEEK HOLD`, move o stop para **Breakeven** e **não faz venda parcial antecipada** — segura até 8 semanas (56 dias) saindo apenas se perder a `SMA 50` em fecho diário (ou Breakeven).
  3. Caso contrário: vende **50%** no que atingir primeiro entre **`+20%`** e **`2,5R`** + Breakeven.
  4. **Trailing (Morales 7-Week Rule):** **2 fechos diários consecutivos abaixo da `EMA 10`** (`EMA10_2D`, padrão) ou fecho diário abaixo da **`SMA 50`**.

---

### 🌀 BOT 4: `weinstein_squeeze` — Weinstein & TTM Squeeze
Focado em transições estruturais Stage 1→2 e explosões de volatilidade pós-compressão:
- **Pré-Filtros:** **Stage 2** (ou transição limpa **Stage 1→2A** com `Preço > SMA 150` e `SMA 150` plana/ascendente; rejeita Stage 3 e Stage 4); **Mansfield RS `> 0`** com inclinação positiva/estável face a há 5 sessões; **Preço `> Anchored VWAP`** e não esticado (`≤ +6%` do AVWAP ou `≤ +3,5%` do pivô); Earnings `> 14d`; VADER não fortemente negativo.
- **Modo A — TTM Squeeze Fire (`SQUEEZE_FIRE`):**
  - Mínimo de **4 barras consecutivas em Squeeze** (Bollinger 20,2 dentro de Keltner 20,1.5) seguidas de disparo na vela atual ou anterior, com histograma de momentum **positivo e ascendente**, e Volume Projetado `≥ 1,4x`.
- **Modo B — Breakout Clássico Weinstein (`STAGE_1_2`):**
  - Rompimento `0%..+3,5%` acima da resistência da base Stage 1 com `SMA 150` a virar para cima e **Volume Projetado `≥ 2,0x`**.
- **Stop Estrutural AVWAP/Swing:** suporte técnico mais limpo entre `AVWAP × 0,995` e o último *swing low* × `0,995`, com limite rígido **`≤ 7,0%`** (configurável até `8,0%`).
- **Priority Score (0–100):** 30 pts Qualidade Squeeze (barras comprimidas + momentum) ou transição Stage 1→2A • 25 pts Mansfield RS (nível + inclinação) • 20 pts Volume Projetado • 15 pts Proximidade ao AVWAP + Aperto do Stop • 10 pts Setor Top 3.
- **Saídas:** Stop Inicial (c/ Gaps) → **50% em `2,0R`** + Breakeven → Fecho diário abaixo da **`SMA 50`** (padrão swing), **`SMA 150`** (posicional clássico 30 semanas) ou **`AVWAP`**, **OU** deteção de transição para **Stage 3/4 de Weinstein** (`fecho < SMA 150` com inclinação negativa).

---

## 4. Persistência, Migração e Interface (`06 · Bot Trader`)

- **Base de Dados SQLite:** as 5 tabelas (`bot_config`, `bot_positions`, `bot_trades_history`, `bot_equity_history`, `bot_decision_log`) isolam cada estratégia por `bot_id` (`UNIQUE(bot_id, ticker)` em `bot_positions` e `PRIMARY KEY(bot_id, date)` em `bot_equity_history`). A migração é automática e idempotente — todo o histórico anterior fica preservado em `bot_id = 'minervini'`.
- **Cloud Backup (`state-backup`):** [cloud_backup.py](backend/app/services/cloud_backup.py) exporta e restaura automaticamente as 4 carteiras em conjunto (compatível inclusive com backups antigos de 1 único bot).
- **Frontend Unificado:** uma única entrada **06 · Bot Trader** na barra lateral com 5 separadores internos (`🏆 Arena (Comparativo)` + os 4 bots), incluindo gráfico interativo das 4 curvas sobrepostas a partir dos 500 €, tabela de classificação (*Leaderboard*), botões globais (**Ligar Todos / Pausar Todos / Executar Ciclo (4 Bots)**), feed cronológico da Arena e modais de snapshot com os indicadores exatos de cada estratégia.
