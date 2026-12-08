# Guia Completo — Arena Multi-Bot (6 Estratégias Autónomas)

Este documento descreve em detalhe o funcionamento completo do módulo **06 · Bot Trader**, que executa **6 estratégias autónomas de paper trading realista** em paralelo com carteiras isoladas, **1 única recolha de dados por ciclo** (otimizada para o Render gratuito), **0,15% de slippage + comissões** por ordem, **gaps reais de abertura (`STOP_LOSS_GAP`)**, alertas Telegram por estratégia e persistência automática na nuvem (branch `state-backup`).

---

## 1. Arquitetura Partilhada, Relógio `America/New_York` e Regime 23/5 dos EUA

### 1 Recolha de Dados → 6 Cérebros Sequenciais (Zero Pedidos Extra à API)
Para garantir estabilidade, velocidade e zero bloqueios de *rate-limit* ou picos de RAM no Render Free Tier (512 MB):
- Os jobs pesados do `APScheduler` correm em fuso horário nativo **`America/New_York`** (via módulo `market_clock.py` com `tzdata`) e são serializados com *lock* partilhado + `gc.collect()` para evitar picos de memória.
- **`bot_scan_stocks`** (15 em 15 min, **exclusivamente durante a Sessão Regular EUA** `09:30–16:00 ET`, ou `09:30–13:00 ET` em meias-sessões, nunca em feriados nem em Overnight/Pre/After) e **`bot_scan_crypto`** (15 em 15 min, 24/7):
  1. Recolhe **uma única vez** o universo partilhado (Watchlist + Descoberta ~7.000 ações EUA via `sepa_leaders`, `volume_breakouts` e `small_mid_growth`).
  2. Seleciona em memória até **55 ativos únicos** (reservando até 12 correções acima da SMA 200 para o Connors RSI(2) e até 43 líderes de breakout/momentum/squeeze/Donchian para os restantes 5 bots) e descarrega os históricos OHLCV (`15mo`) num **único pedido em lote com `prepost=False`**.
  3. Calcula em memória (`pandas`/`numpy`) todos os indicadores necessários (Trend Template, VCP, ADR%, Pocket Pivot, 3WT, Weinstein Stage, Mansfield RS, AVWAP, TTM Squeeze, **Wilder RSI(2)**, **SMA 5 / SMA 200**, **ATR(20)** e canais **Donchian 20 / 55 / 10 / 20**).
  4. Alimenta esse mesmo bloco em memória sequencialmente a cada bot em estado **`ATIVO`**, partilhando caches de fundamentais, notícias VADER e dados institucionais dentro do ciclo.
- **`bot_monitor_positions`** (5 em 5 min):
  - **Cripto:** 24/7.
  - **Ações EUA:** apenas durante a **Sessão Regular** (`09:30–16:00 ET`, ou `09:30–13:00 ET` em meias-sessões) e nos **25 minutos pós-fecho oficial** (`16:00–16:25 ET`, ou `13:00–13:25 ET` em meias-sessões) para validar fechos diários completos (Trailing Stops, Connors SMA 5, Turtle Donchian).

### Fuso Horário Dinâmico `America/New_York`, Feriados, Meias-Sessões e Regime 23/5
Em vez de horas fixas em Lisboa (que falhavam durante as semanas de desfasamento da mudança de hora DST em março e outubro/novembro entre Portugal e os EUA), todo o sistema usa `ZoneInfo("America/New_York")` com conversão dinâmica para `Europe/Lisbon` (`WET`/`WEST`):

| Sessão (23/5 EUA) | Horário Oficial (`America/New_York`) | Ações nos 6 Bots | Radar Visual no Site |
|---|---|---|---|
| 🟢 `REGULAR` | Seg–Sex `09:30–16:00 ET` (`09:30–13:00 ET` meias-sessões) | **ATIVO** (compras, piramidação, stops, parciais) | Badge verde + contagem decrescente |
| 🌅 `PRE_MARKET` | Seg–Sex `04:00–09:30 ET` | **EM ESPERA** (bloqueado) | Preço `Estendido (23/5)` + `⚠️ Risco de Gap` |
| 🌆 `AFTER_HOURS` | Seg–Sex `16:00–20:00 ET` (`13:00–17:00 ET` meias-sessões) | **EM ESPERA** (só fecho diário oficial nos 1.ºs 25m) | Preço `Estendido (23/5)` + `⚠️ Risco de Gap` |
| 🌙 `OVERNIGHT_23_5` | Dom–Qui `21:00–04:00 ET` (pausa 5m `03:55–04:00`) | **EM ESPERA** (bloqueado) | Preço `Estendido (23/5)` + `⚠️ Risco de Gap` |
| ⏸️ `DAILY_PAUSE` | Seg–Qui `20:00–21:00 ET` (pausa técnica 1h) | **EM ESPERA** (Cripto 24/7) | Badge pausa técnica |
| 🔴 `WEEKEND_CLOSED` | Sex `20:00 ET` → Dom `21:00 ET` | **EM ESPERA** (Cripto 24/7) | Badge fim de semana |
| 🏖️ `HOLIDAY_CLOSED` | Feriados oficiais NYSE/Nasdaq | **EM ESPERA** (Cripto 24/7) | Badge feriado oficial |

- **Calendário Oficial Automático:** Reconhece todos os feriados oficiais NYSE/Nasdaq (*New Year, MLK, Presidents' Day, Good Friday, Memorial Day, Juneteenth, Independence Day, Labor Day, Thanksgiving, Christmas*) e **Meias-Sessões** com fecho às **`13:00 ET`** (Black Friday, 24 de dezembro, véspera de 4 de julho), ajustando automaticamente o cálculo de **Volume Projetado (Run-Rate)** para `210 min` (vs `390 min` normais).
- **Porque os 6 Bots NUNCA Executam em Overnight 23/5 / Pre-Market / After-Hours:** Fora da Sessão Regular a liquidez é reduzida, os spreads são largos e não existem ordens de mercado reais com execução fiável — disparar stops ou breakouts nessas janelas causaria falsos *stop-outs* e derrapagens artificiais. Todas as séries `yfinance` dos bots forçam **`prepost=False`** e os gaps reais (`STOP_LOSS_GAP`) são sempre avaliados à abertura oficial das **`09:30 ET`**. Fora de horas, o site mostra apenas o preço indicativo `Estendido (23/5)` e o aviso visual `⚠️ Risco de Gap na Abertura` caso o preço indicativo esteja abaixo do stop.

### Regras Transversais Comuns
- **Semáforo Macro 100% Desativado:** Nenhum dos 6 bots bloqueia ou reduz entradas consoante o Semáforo Macro (Verde/Amarelo/Vermelho). O `macro_regime` continua gravado no `entry_snapshot_json` apenas para auditoria estatística.
- **Realismo de Execução:** `0,15%` de slippage/comissões na compra e na venda + execução ao preço real de abertura em gaps abaixo do stop (`STOP_LOSS_GAP`).
- **Cooldown Pós-Stop:** `5` dias independentes por `(bot_id, ticker)` após `STOP_LOSS` ou `STOP_LOSS_GAP`.
- **Anti-Spam nos Logs:** Deduplicação de `45` minutos por `(bot_id, ticker, motivo)` em `bot_decision_log`.
- **Carteiras Isoladas:** Dois ou mais bots podem comprar o mesmo ativo em simultâneo sem interferirem entre si.

---

## 2. Comparação Rápida das 6 Estratégias (`500€` vs `1.000€`)

| Bot (`bot_id`) | Estratégia | Capital Base | Perfil | Gatilho Principal | Dimensionamento | Stop-Loss | Parcial / Pirâmide | Saída Final |
|---|---|---:|---|---|---|---|---|---|
| 🟢 `minervini` | **Minervini SEPA / VCP** | **500 €** | Padrão | Stage 2 (8/8) + VCP + Pivô `0..+3%` + Vol `≥ 1,5x` | `1/7` (~14,2%) | Última contração × `0,995` (`≤ 7%`) | 50% em `2R` + BE | Fecho `< EMA 10` ou `SMA 20` |
| ⚡ `qullamaggie` | **Qullamaggie (EP & HTF)** | **500 €** | Padrão | ADR ≥ 4% + EP (gap ≥ 8%, vol ≥ 3x) ou HTF | `1/7` (~14,2%) | LOD × `0,995` (`≤ 1×ADR`, `≤ 7,5%`) | 50% em `2R` ou 4d ≥ `1,5R` + BE | Fecho `< SMA 10` ou `SMA 20` |
| 🏛️ `institucional` | **O'Neil / CAN SLIM** | **500 €** | Padrão | Volume Rating A/B + Pocket Pivot ou 3WT | `1/7` (~14,2%) | Suporte EMA10/SMA50/3WT (`≤ 7%`) | Regra 8 Semanas (+20% ≤ 15d) ou 50% em `min(+20%, 2,5R)` | 2 fechos `< EMA 10` ou `< SMA 50` |
| 🌀 `weinstein_squeeze` | **Weinstein & TTM Squeeze** | **500 €** | Padrão | Stage 1→2 (`SMA 150`), MRS `> 0`, `> AVWAP` + Squeeze ≥ 4b ou Vol ≥ 2x | `1/7` (~14,2%) | AVWAP / Swing × `0,995` (`≤ 7%`) | 50% em `2R` + BE | Fecho `< SMA 50 / 150 / AVWAP` ou Stage 3/4 |
| 🩸 `connors_rsi2` | **Connors RSI(2) Mean Reversion** | **1.000 €** | **ALTO RISCO** | Contra-tendência: `Preço > SMA 200`, `RSI(2) < 10` (`8` cripto), `Preço < SMA 5`, queda recente | `1/7` (~142,85 €) | Catástrofe `-12%` (5–25%) ou **Modo Puro Sem Stop** | **Sem parcial** (fecha 100%) | Fecho diário `> SMA 5` (`CONNORS_SMA5_EXIT`) ou Time Stop opcional |
| 🐢 `turtle_pyramid` | **Turtle Trading (Piramidação)** | **1.000 €** | **ALTO RISCO** | Rompimento `Donchian High 20` (S1) ou `55` (S2) (`0..+4%`) | Volatilidade `2%` risco sobre `2×N` (teto `15%` / un.) | Conjunto **`2 × N`** (`N = ATR(20)`) | **Piramidação automática** até **4 unidades** (`+0,5×N`) | 100% no fecho `< Donchian Low 10` (S1) ou `20` (S2) |

### Porque `500€` vs `1.000€` e Comparação Justa na Arena?
- As 4 estratégias clássicas de swing/breakout mantêm **500,00 €** base.
- **Connors RSI(2)** (contra-tendência com drawdowns profundos ocasionais) e **Turtle Piramidação** (que empilha até 4 unidades por ativo e até 12 unidades simultâneas na carteira) têm **1.000,00 €** de capital inicial para permitir fracionamento realista e piramidação completa sem ficar bloqueadas pelo mínimo de `10 €` por unidade.
- Para garantir comparação justa entre contas de tamanhos diferentes:
  - O gráfico sobreposto da Arena (`MultiEquityCurveChart`) abre **por defeito em `% Retorno`**, normalizando todas as 6 curvas a partir de **`0,0%`** no dia 1 (com botão toggle **`% Retorno | € Equity`** no canto superior direito).
  - A tabela **Leaderboard** apresenta a coluna **`Capital Base`** (`500€` / `1.000€`) e ordena por defeito por **`P&L %`**.

---

## 3. Detalhe dos 4 Bots Padrão (`500 €` cada)

1. **`minervini` (Minervini SEPA / VCP):** Trend Template 8/8, contrações VCP progressivas + VDU, entrada `0%` a `+3%` acima do pivô com Volume Projetado `≥ 1,5x`, Stop Técnico Real abaixo da última contração (`≤ 7%`), bloqueio de Earnings `≤ 14d` e VADER fortemente negativo. Parcial 50% em `2R` + Breakeven + trailing EMA 10 / SMA 20.
2. **`qullamaggie` (Qullamaggie Momentum — EP & HTF):** Exige `ADR% ≥ 4%` (`≥ 5%` cripto). Compra *Episodic Pivots* (gap/dia `≥ 8%`, vol `≥ 3x` ou `≥ 2,5x` na 1.ª hora EUA, isento de bloqueio de Earnings do próprio dia) ou *High Tight Flags* (`≤ 5 ATR` da SMA 50). Stop no mínimo do dia (`LOD × 0,995`, limitado a `≤ 1×ADR` e `≤ 7,5%`). Parcial 40–50% em `2R` ou após 4 sessões se `≥ 1,5R`, restante em trailing SMA 10 / SMA 20.
3. **`institucional` (O'Neil / CAN SLIM / Gil Morales):** Exige `Volume Rating A/B` e acumulação institucional. Compra *Pocket Pivots* junto à EMA 10 / SMA 50 ou *3 Weeks Tight*, bloqueando vendas massivas de insiders. Aplica a **Regra das 8 Semanas** (`+20%` em `≤ 15` dias úteis move stop para Breakeven e segura sem parcial até 8 semanas ou perda da SMA 50); caso contrário faz parcial em `min(+20%, 2,5R)` e trailing por 2 fechos consecutivos `< EMA 10` (`EMA10_2D`) ou `< SMA 50`.
4. **`weinstein_squeeze` (Weinstein & TTM Squeeze):** Exige Stage 1→2 (`Preço > SMA 150` sem inclinação negativa), `Mansfield RS > 0` sem deterioração e `Preço > AVWAP`. Entra em *TTM Squeeze Fire* (`≥ 4` barras em compressão + momentum positivo crescente + vol `≥ 1,4x`) ou rompimento clássico Stage 1→2 (`vol ≥ 2,0x`). Stop estrutural em AVWAP/Swing Low; parcial 50% em `2R` + trailing `SMA 50 / SMA 150 / AVWAP` ou saída imediata em transição para Stage 3/4.

---

## 4. Bot 5 (`connors_rsi2`) — Larry Connors RSI(2) Mean Reversion (`1.000 €` · Alto Risco)

Estratégia **contra-tendência** desenhada para comprar pânico extremo de curto prazo em ativos que mantêm tendência primária de alta.

### Pré-Filtros e Gatilho de Entrada
1. **Liquidez mínima** cumprida.
2. **Proteção Estrutural (`Preço > SMA 200`):** Nunca compra ativos em Stage 4 abaixo da média de 200 dias.
3. **Earnings (Ações):** Bloqueia apenas se houver Earnings nos próximos **7 dias** (janela curta porque os ressaltos duram tipicamente 2 a 5 sessões).
4. **Notícias (VADER):** **NÃO bloqueia** por sentimento negativo (os melhores sinais de pânico surgem em dias de más notícias). O score VADER e as 3 manchetes ficam guardados no `entry_snapshot_json` para auditoria.
5. **Sobrevenda Extrema:** Wilder's **`RSI(2) < 10,0`** (configurável `2` a `15`; padrão `10,0` em ações e `8,0` em cripto).
6. **Abaixo da Média Curta:** **`Preço Atual < SMA 5`** (garante espaço de ressalto até ao alvo).
7. **Pressão Vendedora:** Variação diária negativa (`< 0%`) ou queda acumulada nos últimos 2–3 dias.

### Priority Score (0–100)
- **45 pts:** Profundidade do `RSI(2)` (`≤ 2` → 45 pts; `5` → 33 pts; `9,9` → ~5 pts).
- **25 pts:** Distância negativa abaixo da `SMA 5`.
- **15 pts:** Margem estrutural acima da `SMA 200` (zona ótima `+5%` a `+35%`).
- **15 pts:** RS Rating + Liquidez/Qualidade.

### Gestão de Saída
- **Alocação:** `min(Equity / 7, Saldo Disponível)` (~`142,85 €` na conta de `1.000 €`), máx. 7 posições, máx. 2/setor, máx. 3 cripto.
- **Sem Parcial 2R:** Fecha sempre **100%** numa única ordem.
- **Saída Principal (`CONNORS_SMA5_EXIT`):** Fecha 100% assim que houver **fecho diário completo acima da `SMA 5`** (`fecho > SMA 5`).
- **Stop de Catástrofe (`STOP_LOSS` / `STOP_LOSS_GAP`):** Padrão **`-12,0%`** (configurável `5%` a `25%`).
- **Toggle "Modo Connors Puro (Sem Stop-Loss)":** Desligado por defeito. Quando ativado nas Definições, desativa o stop-loss por completo para testar a regra original pura de Larry Connors.
- **Time Stop Opcional (`max_hold_days`):** Padrão `0` (desativado). Se configurado (ex.: `10` dias úteis), encerra 100% como `CONNORS_TIME_STOP` se o ativo não recuperar a `SMA 5`.

---

## 5. Bot 6 (`turtle_pyramid`) — Turtle Trading com Piramidação (`1.000 €` · Alto Risco)

Adaptação fiel das regras de Richard Dennis e Curtis Faith para ações e cripto, focada em capturar grandes tendências empilhando até **4 unidades** na mesma posição vencedora.

### Limites de Carteira (Unidades vs. Ativos)
- Máximo **6 ativos distintos** (configurável).
- Máximo **4 unidades por ativo** (`max_pyramid_units`, configurável `1` a `4`).
- Máximo **12 unidades totais abertas** em simultâneo na carteira (`max_total_units`, configurável).
- Máximo **2 ativos / 6 unidades por setor** e **4 ativos / 8 unidades em cripto**.

### Gatilho de Entrada (Unidade 1 de 4)
Todos os canais Donchian excluem a vela atual (`iloc[:-1]`) para nunca contaminar o rompimento:
- **Sistema 1 (`S1`, padrão):** Rompimento `0%` a `+4,0%` acima do **`Donchian High 20`** → saída no fecho `< Donchian Low 10`.
- **Sistema 2 (`S2`):** Rompimento `0%` a `+4,0%` acima do **`Donchian High 55`** → saída no fecho `< Donchian Low 20`.
- **Modo `S1+S2`:** Aceita rompimentos `55d` (com saída `20d`) ou `20d` (com saída `10d`).
- Bloqueia nova Unidade 1 se houver Earnings `≤ 14d` (ações) ou sentimento VADER fortemente negativo.

### Fórmula de Dimensionamento por Volatilidade (`N = ATR(20)`)
Com `N = ATR(20)` (suavização de Wilder) e stop inicial a `2,0 × N` abaixo da entrada efetiva:

$$\text{Valor da Unidade (€)} = \frac{\text{Equity} \times \text{risk\_per\_unit\_pct}}{\frac{2 \times N}{\text{Preço Entrada}}}$$

- **`risk_per_unit_pct` padrão:** `2,0%` (`20,00 €` de risco por unidade na conta de `1.000 €`).
- **Teto de Segurança:** Cada unidade é limitada a **`15%` da Equity** (~`150 €` na conta inicial, permitindo que 4 unidades cheguem a ~`60%` num mega-vencedor sem esgotar a conta numa ação lenta) e mínimo de **`10,00 €`**.

### Motor de Piramidação Automática (Monitor 5m + Ciclo 15m)
Enquanto `pyramid_units < max_pyramid_units` (máx. 4):
1. **Gatilho de Nova Unidade:** Preço ao vivo atinge:
   $$\text{Preço Gatilho} = \text{last\_add\_price} + 0{,}5 \times N$$
2. Valida saldo disponível (`≥ 10 €`) e limites de unidades (`< 12` totais, `< 6` setor, `< 8` cripto).
3. **Execução da Nova Unidade (com `0,15%` slippage):**
   - Soma a nova quantidade e valor alocado à posição existente.
   - Recalcula o **preço médio ponderado de entrada** (`avg_entry_price`).
   - Incrementa `pyramid_units += 1`, atualiza `last_add_price` e regista o degrau em `entry_snapshot_json["pyramid_history"]`.
   - **Puxa o Stop-Loss Conjunto da posição inteira para cima:**
     $$\text{Novo Stop Conjunto} = \max\left(\text{Stop Atual},\ \text{novo\_preco\_efetivo} - 2{,}0 \times N\right)$$
   - Regista `PYRAMID_ADD` no log e envia alerta Telegram `🐢 [TURTLE] PIRAMIDAÇÃO (X/4)`.

### Gestão de Saída (Sem Parcial 2R)
- **Stop de Volatilidade (`STOP_LOSS` / `STOP_LOSS_GAP`):** Fecha **100% de todas as unidades acumuladas** ao atingir ou abrir em gap abaixo do stop conjunto (`2N`).
- **Saída Canal Donchian (`TURTLE_DONCHIAN_EXIT`):** Fecha **100% de todas as unidades** no fecho diário completo abaixo de **`Donchian Low 10`** (Sistema 1) ou **`Donchian Low 20`** (Sistema 2).

---

## 6. Alertas Telegram e Persistência na Nuvem

| Bot | Compra | Evento Intermédio | Fecho |
|---|---|---|---|
| Minervini | `🟢 [MINERVINI] COMPRA (VCP): <TICKER>` | `🟢 [MINERVINI] PARCIAL (50%): <TICKER>` | `🟢 [MINERVINI] FECHO (...): <TICKER>` |
| Qullamaggie | `⚡ [QULLAMAGGIE] COMPRA (EP/HTF): <TICKER>` | `⚡ [QULLAMAGGIE] PARCIAL (...): <TICKER>` | `⚡ [QULLAMAGGIE] FECHO (...): <TICKER>` |
| Institucional | `🏛️ [INSTITUCIONAL] COMPRA (PP/3WT): <TICKER>` | `🏛️ [INSTITUCIONAL] 🏆 8-WEEK HOLD ATIVADO` / `PARCIAL` | `🏛️ [INSTITUCIONAL] FECHO (...): <TICKER>` |
| Weinstein | `🌀 [WEINSTEIN] COMPRA (SQUEEZE_FIRE): <TICKER>` | `🌀 [WEINSTEIN] PARCIAL (50%): <TICKER>` | `🌀 [WEINSTEIN] FECHO (...): <TICKER>` |
| Connors RSI(2) | `🩸 [CONNORS RSI2] COMPRA (PÂNICO): <TICKER>` | *(sem parcial)* | `✅ [CONNORS RSI2] FECHO (SMA 5): <TICKER>` / `🔴 [CONNORS RSI2] STOP CATÁSTROFE` |
| Turtle Piramidação | `🐢 [TURTLE] COMPRA (1/4): <TICKER>` | `🐢 [TURTLE] PIRAMIDAÇÃO (X/4): <TICKER>` | `🏁 [TURTLE] FECHO (DONCHIAN 10D / STOP 2N): <TICKER>` |

### Migração Segura e Cloud Backup (`state-backup`)
- A migração de 4 para 6 bots usa apenas `ALTER TABLE ... ADD COLUMN` idempotente e `INSERT OR IGNORE` em `bot_config`, preservando **100% das posições abertas, saldos e histórico** dos 4 bots existentes.
- Ao reiniciar no Render (disco efémero), o serviço `cloud_backup.py` restaura automaticamente o último snapshot da branch `state-backup` com interseção dinâmica de colunas e garante que os 6 bots ficam sempre prontos com os respetivos capitais base (`500 €` e `1.000 €`).
