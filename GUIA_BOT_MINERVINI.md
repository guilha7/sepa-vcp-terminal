# Guia Completo do Bot Trader Autónomo (Estratégia Mark Minervini SEPA / VCP)

Este documento explica **todos os detalhes técnicos e operacionais** de como funciona o módulo **06 · Bot Trader Autónomo** (Paper Trading de **500,00 €**), fiel ao código real em execução no backend (`FastAPI + SQLite + APScheduler`) e no frontend (`React + Tailwind`).

> **Nota sobre o Semáforo Macro:** Por tua decisão atual, o bloqueio e a redução de tamanho por Semáforo Macro (Verde/Amarelo/Vermelho) estão **desativados** no Bot Trader. O Bot opera sempre com alocação normal `1/N` (~14,2% para 7 posições), guiado exclusivamente por critérios técnicos SEPA/VCP, Ranking Ponderado, Risco Técnico Real ≤ 7%, filtros anti-armadilha e diversificação.

---

## 1. Fluxo Completo de um Ciclo do Bot

```mermaid
flowchart TD
    A["APScheduler (15m Ações EUA / 15m Cripto 24/7)"] --> B["1. Monitorizar Posições Abertas (Stop / Gap / 2R / Trailing)"]
    B --> C["2. Recolher Universo: Watchlist (60 EUA + 30 Cripto) + Descoberta ~7.000 Ações EUA"]
    C --> D["3. Filtrar Setups Stage 2 perto do Pivô (-4% a +4,5%) → Top 35"]
    D --> E["4. Atualizar Preço e Volume AO VIVO em Lote (yfinance / Binance)"]
    E --> F["5. Fase 1: Qualificar TODOS os Candidatos (Pivô, Volume >= 1.5x, Stop Real <= 7%, Earnings, Notícias, Cooldown)"]
    F -->|Falha filtro| R1["Registar motivo em bot_decision_log (Oportunidades Rejeitadas)"]
    F -->|Aprovado| G["6. Calcular Priority Score (0–100) e Resolver Setor"]
    G --> H["7. Fase 2: Ordenar do Maior para o Menor Priority Score (Zero Viés Alfabético)"]
    H --> I["8. Fase 3: Verificar Limites (Máx 7 Total / Máx 2 Setor / Máx 3 Cripto)"]
    I -->|Excede limite| R2["Registar: Superado no Ranking / Limite atingido"]
    I -->|Vaga livre| J["9. Comprar (1/7 Equity + 0,15% Slippage) → Guardar SQLite + Snapshot → Alerta Telegram + Backup Cloud"]
```

---

## 2. Horários Automáticos e Universo Pesquisado

O `APScheduler` ([scheduler.py](backend/app/services/scheduler.py)) corre **4 tarefas autónomas** em segundo plano sempre que o Bot está em estado **BOT ATIVO**:

| Tarefa | Frequência | Horário Ativo (Hora de Lisboa) | O que faz |
| :--- | :--- | :--- | :--- |
| **Ciclo de Ações** (`bot_scan_stocks`) | A cada **15 min** | **14:30 – 21:00**, Seg–Sex (Sessão EUA) | Analisa Watchlist + ~7.000 Ações EUA, atualiza preços ao vivo perto do pivô, faz ranking e compra. Fora deste horário não faz pedidos ao `yfinance`. |
| **Ciclo de Cripto** (`bot_scan_crypto`) | A cada **15 min** | **24/7** (inclui noites e fins de semana) | Analisa todas as criptomoedas da Watchlist via Binance pública (`ccxt`) / Yahoo Finance, atualiza ao vivo, faz ranking e compra. |
| **Monitor de Posições** (`bot_monitor_positions`) | A cada **5 min** | Cripto: **24/7** • Ações: **14:30 – 21:25** Seg–Sex | Verifica Gaps de abertura, Stop-Loss, Alvo Parcial 2R (+ Breakeven) e Fecho Diário abaixo da EMA 10 / SMA 20. *(A janela `21:00–21:25` serve para apanhar o fecho diário oficial dos EUA para o Trailing Stop.)* |
| **Backup Cloud** (`cloud_backup_sync`) | A cada **15 min** (+ imediato c/ debounce 6s após trades) | **24/7** | Guarda o estado SQLite na branch isolada `state-backup` do GitHub (só faz commit se houver alterações reais). |

### Que ativos o Bot pesquisa automaticamente?
1. **Watchlist Base (90 ativos + extras):**
   - **60 ações líderes líquidas dos EUA** (NVDA, AAPL, MSFT, PLTR, CRWD, AVGO, LLY, SPOT, COIN, ARM, GE, etc.).
   - **30 criptomoedas líquidas** (BTC-USD, ETH-USD, SOL-USD, TAO-USD, RENDER-USD, LINK-USD, SUI-USD, etc.).
   - Quaisquer ações adicionais que adiciones manualmente à Watchlist (ex.: ações europeias `.DE`/`.PA` ou portuguesas `.LS` do PSI).
2. **Descoberta Automática nas ~7.000 Ações dos EUA** (durante a sessão EUA):
   - **Preset 1 — `sepa_leaders` (Top 60):** pré-filtra todas as ~7.000 ações NYSE/NASDAQ/AMEX em Stage 2 (`Preço ≥ $5`, `Volume médio 30d ≥ 300k`, `Preço ≥ SMA 50 ≥ SMA 200`, `Perf. 6M > +15%`) e corre análise completa SEPA/VCP.
   - **Preset 2 — `volume_breakouts` (Top 35):** caça em todas as ~7.000 ações dos EUA ativos com volume relativo `≥ 1,5x` e alta forte no dia.
   - Ambos ficam em cache SQLite durante 30 minutos para manter velocidade alta e zero bloqueios de API.
3. **Atualização Ao Vivo (Intraday) a cada 15 minutos:**
   - Todos os candidatos da Watchlist + ~7.000 EUA são fundidos e deduplicados por ticker.
   - O Bot escolhe os **Top 35** setups Stage 2 VCP que estejam entre **`-4,0%` e `+4,5%` do seu Pivô**, descarrega em lote o **preço e volume em tempo real** (`force_refresh=True`) e recalcula a distância real ao pivô + volume projetado naquele instante exato. Assim apanha um breakout minutos depois de cruzar o pivô, mesmo que o scanner principal ainda estivesse em cache.

---

## 3. A Estratégia Mark Minervini (SEPA + VCP) no Código

### 3.1. Trend Template — As 8 Regras Obrigatórias de Stage 2
Em [minervini_vcp.py](backend/app/services/minervini_vcp.py), um ativo **só entra em Stage 2** (`trend_template.passed == True`) se cumprir **todas as 8 regras em simultâneo** (8/8):

| # | Regra Minervini | Critério Exato no Código |
| :-: | :--- | :--- |
| 1 | Preço acima das médias de longo prazo | `Preço > SMA 150` **e** `Preço > SMA 200` |
| 2 | Alinhamento de médio/longo prazo | `SMA 150 > SMA 200` |
| 3 | Tendência ascendente sustentada | `SMA 200` a subir há ≥ 22 sessões (~1 mês) **com inclinação linear positiva** |
| 4 | Alinhamento de curto prazo | `SMA 50 > SMA 150` **e** `SMA 50 > SMA 200` |
| 5 | Momentum imediato | `Preço > SMA 50` |
| 6 | Longe dos mínimos | Preço pelo menos **+30% acima** do mínimo das últimas 52 semanas |
| 7 | Perto dos máximos | Preço a **≤ 25% abaixo** do máximo das últimas 52 semanas |
| 8 | Liderança (Força Relativa) | Retorno ponderado (IBD: 40% 3M + 20% 6M + 20% 9M + 20% 12M) **superior ao benchmark** (`SPY` para ações / `BTC-USD` para cripto) |

Adicionalmente, o algoritmo calcula o **RS Rating (1–99)** e deteta o **"Ponto Azul" de Minervini (`RS New High Before Price`)** — quando a linha de Força Relativa faz máximo de 52 semanas *antes* de o próprio preço romper o topo.

### 3.2. Detetor VCP (*Volatility Contraction Pattern*)
Sobre uma janela de consolidação adaptativa de até 90 sessões (excluindo a vela atual para não contaminar o pivô):
1. **Ponto de Partida Obrigatório:** inicia a contagem de contrações **estritamente no topo mais alto da base atual**, ignorando oscilações antigas anteriores a grandes subidas ou gaps.
2. **Contrações Progressivamente Menores (`T1 > T2 > T3`):**
   - Extrai pernas de contração (*ZigZag Swings* com fallback de segmentos) exigindo que cada nova retração seja **estritamente mais curta** que a anterior (ex.: `-22% → -10% → -4,5%`).
   - Se surgir uma queda mais funda a meio da base, reinicia a contagem a partir desse novo `T1`.
   - Limites de saúde: `T1 ≤ 38%` (ações) / `≤ 55%` (cripto) e última contração apertada `≤ 12%` (ações) / `≤ 18%` (cripto).
3. **Volume Dry-Up (VDU):** confirma se o volume médio dos últimos 5 dias antes do pivô secou face à média de 50 dias (sinal de que os vendedores desapareceram).
4. **Pivô VCP:** nível de resistência formado pelo topo da consolidação recente.
5. **Stop Técnico Real (Nunca uma percentagem cega!):**
   - Usa o **mínimo real da última contração válida** (`last_contraction_low`) com margem de segurança de **-0,5%**:
     $$\text{Stop Técnico Real} = \text{Mínimo da Última Contração} \times 0{,}995$$
   - Se a ação disparou em gap sem consolidar perto do topo (como aconteceu na `CRWD` com gap de +13,5%), o `last_contraction_low` continua longe lá em baixo e o risco real dispara (> 7%), protegendo o Bot de comprar esticado.

### 3.3. Score SEPA / VCP (0–100)
Usado como filtro de qualidade mínima (por omissão `≥ 65`, configurável):
- Até `40 pts` das 8 regras do Trend Template (`5 pts` cada)
- Até `15 pts` do RS Rating (`rs_rating / 99 × 15`)
- Pontuação de qualidade VCP (contrações + VDU + contração de ATR)
- Até `+10 pts` por proximidade ao pivô (`-3%` a `+2,5%`)
- Bónus de confluência (+4 `RS New High Before Price`, +4 `Pocket Pivot`, +4 `TTM Squeeze Fire`, +5 `EP/HTF`, +3 `3WT`)
- Penalizações: `-12 pts` se esticado, `-8 pts` se Earnings ≤ 14d, teto de `35 pts` se falhar liquidez.

---

## 4. Funil de Entrada — Todos os Filtros Obrigatórios

Para um candidato poder ser **qualificado** para o Ranking (em [bot_trader.py](backend/app/services/bot_trader.py)), tem de passar **100% destes filtros por ordem**:

| Passo | Filtro | Condição para Aprovar | Motivo se Rejeitado (`bot_decision_log`) |
| :-: | :--- | :--- | :--- |
| 1 | Posição duplicada | Não existir já posição aberta no mesmo ticker | *(Ignorado silenciosamente)* |
| 2 | **Cooldown Pós-Stop** | Não ter levado `STOP_LOSS` ou `STOP_LOSS_GAP` nesse ativo nos últimos **5 dias** *(configurável)* | `Cooldown ativo: Stop-Loss recente neste ativo (faltam Xd de 5d)` |
| 3 | **Stage 2 + Score VCP** | `Trend Template == 8/8`, `Score ≥ 65` *(configurável)* e estrutura VCP válida | *(Ignorado — fora de setup)* |
| 4 | **Gatilho de Pivô** | Preço atual **≥ Pivô** (`0,0%`) e **≤ +3,0% acima do Pivô** | Se `> +3%`: `Preço demasiado esticado (+X% acima do pivô VCP; limite máximo +3%)` |
| 5 | **Explosão de Volume** | **Volume Projetado Intraday ≥ 1,50x** a média de 50 dias *(usa Run-Rate proporcional ao tempo decorrido da sessão)* | `Volume projetado insuficiente (Xx < 1.50x média 50d)` |
| 6 | **Rigidez do Stop Técnico Real** | Distância entre o **preço efetivo de entrada (já com slippage)** e o **Stop Técnico Real** tem de ser **≤ 7,0%** *(configurável entre 2% e 7%)* | `Base demasiado larga / Risco técnico superior a 7% (X%)` |
| 7 | **Anti-Armadilha: Earnings** *(Ações)* | Não apresentar resultados financeiros nos próximos **14 dias** | `Bloqueio Anti-Armadilha: Earnings em X dias (data)` |
| 8 | **Anti-Armadilha: Notícias (VADER)** | Sentimento médio das últimas 8 notícias não ser **Fortemente Negativo** (`média ≤ -0,25`, ou `Negativo` com `≥ 2` manchetes negativas e `média ≤ -0,18`) | `Sentimento de notícias fortemente negativo (VADER ...)` |

> **Anti-Spam nos Logs:** Rejeições idênticas para o mesmo ativo são deduplicadas durante 45 minutos para manter o separador *Oportunidades Rejeitadas* limpo e legível.

---

## 5. Motor de Ranking Ponderado (Priority Score 0–100) e Diversificação

O Bot **nunca compra o primeiro ativo por ordem alfabética**. Em cada ciclo executa **2 fases distintas**:

### Fase A — Pontuação de Todos os Aprovados (`Priority Score` 0–100)
Todos os ativos que passaram o funil acima recebem uma pontuação de **0 a 100**:

| Fator | Peso Máx. | Fórmula Exata |
| :--- | :---: | :--- |
| **Força Relativa (RS)** | **35 pts** | `(RS Rating / 99) × 30` + **`+5 pts` de bónus** se estiver em `RS New High` |
| **Aperto do Risco Técnico** | **25 pts** | `clamp((7,5 - RiscoReal%) / 5,5) × 25` *(stop de 2% → 25 pts; stop de 4% → 15,9 pts; stop de 7% → 2,3 pts)* |
| **Força do Volume no Breakout** | **20 pts** | `min(1,0, VolumeProjetado / 3,5) × 20` *(1,5x → 8,6 pts; 2,5x → 14,3 pts; ≥ 3,5x → 20 pts)* |
| **Rotação Setorial (Módulo 1)** | **15 pts** | Setor #1 líder → **15,0 pts** • #2 → **13,5 pts** • #3 → **12,0 pts** • #4–#5 → **5,0 pts** • Restantes → **0 pts** |
| **Proximidade ao Pivô** | **5 pts** | `((3,0 - DistânciaPivô%) / 3,0) × 5` *(0,0% exato no pivô → 5 pts; +1,5% → 2,5 pts; +3,0% → 0 pts)* |

### Fase B — Ordenação e Limites de Concentração
Os candidatos aprovados são ordenados por `Priority Score` decrescente (desempate por `Score VCP`) e o Bot preenche as vagas livres respeitando **3 limites simultâneos**:
1. **Máximo de Posições Abertas:** **7 posições** no total (carteira única partilhada entre ações e cripto).
2. **Máximo por Setor:** **2 posições** em simultâneo no mesmo setor (ex.: se já tem 2 ações de *Tecnologia* abertas, a 3.ª de Tecnologia é bloqueada mesmo que tenha bom score). *(Configurável de 1 a 7.)*
3. **Máximo em Criptomoedas:** **3 posições** de cripto em simultâneo. *(Configurável de 1 a 7.)*

Qualquer ativo aprovado nos filtros que fique de fora por falta de vaga ou limite setorial/cripto é registado no log com:
> `Superado no Ranking (Score XX.X) / Limite de posições ou setor atingido — ...`

---

## 6. Dimensionamento, Câmbio EUR/USD e Slippage Realista

- **Capital Inicial:** `500,00 €` (reiniciável na interface com confirmação).
- **Tamanho de Cada Posição:**
  $$\text{Alocação (€)} = \min\left(\frac{\text{Equity Total}}{7},\ \text{Saldo Disponível}\right)$$
  Numa conta de `500,00 €`, cada posição recebe ~**`71,43 €`** (~14,2% da equity). Suporta **ações fracionadas** (até 6 casas decimais) e exige mínimo de `5,00 €` de saldo livre.
- **Câmbio Real:** ativos europeus (`.LS`, `.DE`, `.PA`, `.AS`, `.MC`, `.MI`, `.L`, `.SW`, `.ST`) usam `FX = 1,0` (EUR); ações EUA e cripto em USD convertem pela taxa **EUR/USD** ao vivo.
- **Slippage + Comissões (`0,15%` por defeito, configurável):**
  - **Na Compra:** o Bot compra mais caro:
    $$\text{Preço Efetivo Compra} = \text{Preço Mercado} \times (1 + 0{,}0015)$$
  - **Na Venda (Parcial 2R ou Fecho Final):** o Bot vende mais barato:
    $$\text{Preço Efetivo Venda} = \text{Preço Mercado} \times (1 - 0{,}0015)$$
- **Alvos Calculados no Momento da Compra:**
  - $\text{Risco por Unidade } (1R) = \text{Entrada Efetiva} - \text{Stop Técnico Real}$
  - $\text{Alvo Parcial } 2R = \text{Entrada Efetiva} + 2 \times 1R$
  - $\text{Breakeven (com custos)} = \text{Entrada Efetiva} \times (1 + 0{,}0015)$

### Exemplo Numérico Real
Imagina que o Bot compra `NVDA` a `$100,00` (FX `1,08`, slippage `0,15%`, alocação `71,43 €`) com último mínimo de contração em `$96,00`:
- **Entrada Efetiva:** `$100,00 × 1,0015 = $100,15` (recebe `0,7703` ações fracionadas).
- **Stop Técnico Real:** `$96,00 × 0,995 = $95,52` → risco real = **`4,62%`** (`≤ 7%` ✅) → risco em dinheiro ≈ **`-3,30 €`**.
- **Alvo Parcial 2R (50%):** `$100,15 + 2 × ($100,15 - $95,52) = $109,41` (`+9,25%`).
- **Stop de Breakeven (pós-2R):** `$100,15 × 1,0015 = $100,30`.

---

## 7. Gestão Ativa de Saída em 3 Fases (A Cada 5 Minutos)

Em cada ciclo de 5 minutos (`monitor_open_positions`), o Bot avalia **por esta ordem estrita de prioridade**:

### Prioridade 1 — Stop-Loss Inicial & Gaps Reais (Proteção de Capital)
- **Gap de Abertura Real (`STOP_LOSS_GAP`):** se num novo dia de negociação o ativo **abrir abaixo do stop atual** (`bar_open < current_stop_price`), o Bot **não finge** saída no stop — fecha 100% obrigatoriamente ao **preço real de abertura** (menos slippage de venda), assumindo o prejuízo real do gap.
- **Stop Normal (`STOP_LOSS` ou `BREAKEVEN`):** se o preço atual ou o mínimo da sessão após o dia de entrada tocar `≤ current_stop_price`, fecha 100% da posição remanescente.
- **Consequência:** se fechou em `STOP_LOSS` ou `STOP_LOSS_GAP`, o ticker entra automaticamente em **Cooldown de 5 dias**.

### Prioridade 2 — Saída Parcial em 2R (50%) + Breakeven
Assim que o preço atinge o **Alvo 2R** (e ainda não fez parcial):
1. Vende automaticamente **50% da quantidade** (já descontando `0,15%` de slippage).
2. Credita imediatamente o valor líquido no **Saldo Disponível (`cash_eur`)** (libertando capital para novas oportunidades).
3. Move o Stop-Loss dos restantes 50% para **Breakeven (`entrada + custos`)** — a trade fica protegida contra perdas (*free-roll*).
4. Envia alerta **Telegram `BOT PARCIAL 2R (50%)`**.

### Prioridade 3 — Trailing Stop na 2.ª Metade (`EMA 10` ou `SMA 20`)
Para os restantes **50%** após a Parcial 2R (para apanhar grandes tendências de semanas/meses):
- O Bot verifica apenas **velas diárias já fechadas** (nunca fecha a meio do dia por um pavio temporário!):
  - Para ações durante a sessão aberta dos EUA, verifica o fecho do dia anterior completo; após as 21:00 de Lisboa, verifica o fecho do próprio dia.
  - Para cripto, verifica o fecho do último dia UTC completo.
- Se `fecho diário completo < EMA 10` (ou `< SMA 20`, configurável nas Definições), fecha os restantes 50% (`TRAILING_EMA10` ou `TRAILING_SMA20`) e grava o resultado líquido total da trade (1.ª metade + 2.ª metade − taxas/slippage totais).

### Emergência Manual
Na tabela de posições abertas existe sempre o botão **Fechar Agora** (com confirmação de 2 cliques) que fecha 100% imediatamente ao preço atual menos slippage (`MANUAL_CLOSE`).

---

## 8. Notificações Telegram, SQLite e Persistência 24/7

### Alertas Telegram Automáticos (100% Gratuitos)
Sempre que `TELEGRAM_BOT_TOKEN` e `TELEGRAM_CHAT_ID` estiverem configurados (confirmável em **Definições → Testar Telegram**), recebes 3 tipos de mensagem (com fallback silencioso se não estiver configurado):
1. **🟢 `BOT COMPRA: <TICKER>`:** Mercado, Setor, Entrada c/ slippage, Valor alocado (€ e unidades), Stop Técnico (preço, % e € em risco), Alvo Parcial 2R, Priority Score, Score VCP e motivo resumido.
2. **🟢 `BOT PARCIAL 2R (50%): <TICKER>`:** Preço entrada vs. parcial, lucro líquido realizado (€ e %), novo Stop Breakeven, Trailing ativo (`EMA 10`/`SMA 20`), duração e Saldo/Equity atualizados.
3. **🟢/🔴 `BOT FECHO (<TIPO>): <TICKER>`:** Tipo de fecho (`Stop-Loss`, `Gap Real`, `Breakeven`, `Trailing EMA 10/SMA 20`, `Fecho Manual`), Entrada vs. Saída, **Resultado Líquido (€, % e R-múltiplo)**, taxas/slippage totais, duração, motivo e Saldo/Equity finais.

### As 5 Tabelas SQLite + Snapshot de Entrada
- `bot_config`: estado (`ATIVO`/`PAUSADO`), capital inicial (500 €), saldo livre (`cash_eur`) e todos os parâmetros configuráveis.
- `bot_positions`: posições atualmente abertas, stop atual, alvo 2R, estado da parcial, trailing MA atual e P&L em tempo real.
- `bot_trades_history`: histórico completo de trades fechadas + **`entry_snapshot_json`** (guarda as contrações VCP, pivô, volume projetado, RS Rating, breakdown do Priority Score, setor e as 3 manchetes/sentimento VADER exatamente como estavam no minuto da compra — visível clicando na trade no *Journal*).
- `bot_equity_history`: registo diário da evolução da conta para a Curva de Capital e cálculo de **Drawdown Máximo**.
- `bot_decision_log`: auditoria completa (`EXECUTED_BUY`, `PARTIAL_2R`, `EXECUTED_SELL`, `REJECTED`, `SYSTEM`).

### Funcionamento 24/7 no Render Gratuito
- **UptimeRobot:** faz ping a `/api/health` a cada 5 minutos para manter o servidor acordado 24/7.
- **Sem Redeploys Fantasma:** o workflow `cloud-alerts.yml` guarda o estado anti-spam na branch isolada `alerts-state` (nunca toca na `main`).
- **Auto-Start no Render:** em reinícios limpos no Render, o Bot arranca automaticamente `ATIVO` se não houver backup anterior em estado pausado.
- **Backup Cloud Automático ([cloud_backup.py](backend/app/services/cloud_backup.py)):** com `GITHUB_BACKUP_TOKEN` definido no Render, todo o SQLite (Bot + Paper Trading dos amigos + Alertas + Watchlist, excluindo sempre chaves/tokens secretos) é guardado automaticamente na branch órfã `state-backup` e restaurado sozinho em qualquer futuro deploy.

---

## 9. Parâmetros Configuráveis na Aba "Bot Trader"

| Definição | Valor Padrão | Intervalo | Efeito |
| :--- | :---: | :---: | :--- |
| **Estado do Bot** | `PAUSADO` *(local)* / `ATIVO` *(Render)* | Ligado / Pausado | Liga ou pausa toda a execução autónoma |
| **Slippage + Taxas (%)** | `0,15%` | `0% – 2%` | Aplicado em cada compra e cada venda |
| **Trailing 2.ª Metade** | `EMA 10` | `EMA 10` / `SMA 20` | Média móvel usada no fecho diário após Parcial 2R |
| **Stop Técnico Máx (%)** | `7,0%` | `2% – 7%` | Distância máxima permitida até ao suporte real |
| **Cooldown Stop (dias)** | `5` | `0 – 30` | Dias de bloqueio num ativo após Stop-Loss |
| **Score VCP Mínimo** | `65` | `40 – 95` | Nota mínima SEPA/VCP para entrar no funil |
| **Máx. por Setor** | `2` | `1 – 7` | Limite de posições simultâneas no mesmo setor |
| **Máx. Cripto** | `3` | `1 – 7` | Limite de criptomoedas abertas em simultâneo |
| **Máx. Posições Totais** | `7` | `1 – 15` | Número máximo de vagas na carteira de 500 € |
