# Expected-Cost Routing Engine

Steven Claudeberg routes delegated tasks across heterogeneous AI providers (flat-rate cloud subscriptions plus a local LLM) by minimizing **expected total cost** $E[C]$ subject to a minimum quality threshold $q_{\min}$.

All routing parameters live in `config.json` under `instradamento` (with model profiles in `profili`). Setting `instradamento.attivo` to `false` falls back to deterministic score-based routing (`_instrada_classico` in `scripts/regista.py`).

---

## 1. End-to-End Pipeline

```mermaid
flowchart TD
    A["Task + Category + Rubric (A,D,R)"] --> B["Step 1: Difficulty Rubric (0-10)"]
    B --> C["Step 2: Hard Filters & Circuit Breaker"]
    C --> D["Step 3: Quality Estimate q (Beta-Bernoulli)"]
    D --> E["Step 4: Quota Shadow Price lambda"]
    E --> F["Step 5: Expected Cost E[C]"]
    F --> G{"Eligible arms (q >= q_min & P10)? "}
    G -- Yes --> H["Pick min E[C] -> safe arm (sicuro)"]
    G -- No --> I["Fallback: max q (tie-break min E[C]) + warning"]
    H --> J{"P8 Exploration? (P7 on, easy/med, auto-check, p=0.1)"}
    I --> K["Execute chosen arm"]
    J -- Triggered --> L["Thompson sample q_t ~ Beta(alpha, beta)"]
    J -- No --> M{"P6 Cascade start? (auto-check, not hard, E_casc < E_safe)"}
    L --> K
    M -- Yes --> N["Start with cheapest C1 arm (q >= q_min - 0.15)"]
    M -- No --> K
    N --> K
    K --> O{"Technical outcome?"}
    O -- "quota / stall / error / busy / login" --> P["Technical handover (pass partial work)"]
    P --> K
    O -- "network error" --> Q["Backoff retry [60,120,240]s or exit 3"]
    O -- ok --> R{"Quality check (--verify / --criteria)"}
    R -- "ok or manual" --> S["Save output + return RIASSUNTO (exit 0)"]
    R -- ko --> T{"Cascade jump left (<= 2)?"}
    T -- Yes --> U["Jump to higher-q (+0.05) or other-family arm (last jump -> safe)"]
    U --> K
    T -- No --> V["Save output + exit 4 (controllo-fallito)"]
```

---

## 2. Prior Art and Why Flat-Rate Subscriptions Differ

Expected-cost LLM routing builds on prior work on cost-quality tradeoffs and cascading:

- **FrugalGPT** (Chen, Zaharia, Zou, 2023) introduced LLM cascades that query cheaper models first and escalate to stronger models only when a learned scorer rejects the answer, minimizing expected dollar cost per query.
- **RouteLLM** (Ong et al., 2024) trains preference-based routers on pairwise evaluation data to pick between a weak and strong model at a user-chosen cost-quality operating point.

Both frameworks assume **pay-per-token API billing**, where each token has a fixed, time-invariant dollar price and unused capacity does not expire. Multi-subscription orchestration violates both assumptions:

1. **Expiring quota windows**: Flat-rate plans renew on rolling or fixed horizons (`5h`, `weekly`, `30d`). Leaving 40% unused two hours before reset has near-zero opportunity cost; burning the last 15% three days before reset has a steep opportunity cost.
2. **Heterogeneous resource scarcity**: A local LLM costs zero remote quota ($\lambda = 0$, paid only in wall-clock time), a secondary subscription may sit mostly idle, while the primary account must keep capacity reserved for the interactive director.
3. **Zero external ML dependencies**: Instead of training neural routers, Steven Claudeberg combines domain capability priors (`profili.modelli.punteggi`), conjugate Beta-Bernoulli updates with exponential decay, and a closed-form shadow price $\lambda_g$ computed from observed burn rates.

---

## 3. Mathematical Formulation

### 3.1 Arms (`bracci`)

An **arm** is a `(profile_id, effort)` pair listed in `instradamento.bracci`, e.g., `sonnet-agy:low` or `gemini-neon:medium`. Each profile in `profili.modelli` maps to a provider (`fornitore`), a model template (`modello`), and per-category scores (`punteggi`, scale `1–5`). Per-profile capabilities (`famiglia`, `strumenti`, `visione`, `contesto_k`, `peso`, `velocita`, `effort_cambia_modello`) live in `instradamento.capacita`.

### 3.2 Difficulty Rubric (0–10)

Implemented in `leggi_rubrica()`, `stima_contesto()`, and `calcola_rubrica()` (`scripts/estensioni.py`).

- **Three judgment scores** supplied via `--rubric A,D,R` (each $\in \{0, 1, 2\}$):
  - $a$ (`apertura`): openness / ambiguity of the specification.
  - $d$ (`dominio`): domain / technical complexity.
  - $r$ (`rischio`): cost of errors. If `categoria == "esami"` and `ruolo == "normale"`, the effective role becomes `"esame"`. Whenever `ruolo_eff` $\in \{\text{"esame"}, \text{"finale"}\}$, $r$ is forced to $2$.
- **Two automatic scores** computed from `--input` files plus any absolute/`~` file paths mentioned in the task text (before any `--input` or data markers):
  - File count $n_{\text{file}}$ (union of `--input` and referenced files):
    $$f = \begin{cases} 0 & n_{\text{file}} \le 1 \\ 1 & 1 < n_{\text{file}} \le 4 \\ 2 & n_{\text{file}} > 4 \end{cases}$$
  - Context size $C_k = \text{ctx\_tok} / 1000$, where $\text{ctx\_tok} = \operatorname{round}(\text{len}(\text{task\_utf8}) / 3.5) + \text{tokens}(\text{extra referenced files})$ (using $\operatorname{round}(\text{bytes} / 3.5)$):
    $$c = \begin{cases} 0 & C_k < 20 \\ 1 & 20 \le C_k \le 100 \\ 2 & C_k > 100 \end{cases}$$
- **Total and difficulty mapping**:
  $$\text{tot} = f + c + a + d + r \in [0, 10]$$
  $$\text{difficulty} = \begin{cases} \text{facile} & \text{tot} \le \text{facile\_max} \;(2) \\ \text{media} & \text{facile\_max} < \text{tot} \le \text{media\_max} \;(5) \\ \text{difficile} & \text{tot} > \text{media\_max} \end{cases}$$
  If `difficile_se_giudizio_pieno` is `true` and $a + d + r = 6$, difficulty is promoted to `difficile` regardless of $f$ and $c$.
- **Precedence**: `--difficulty` overrides `--rubric`; if both are omitted, difficulty defaults to `media` with a warning.

### 3.3 Hard Filters and Circuit Breaker

Before scoring, `_filtro_braccio()` (`scripts/estensioni.py`) eliminates an arm if any of the following hold:

1. Provider listed in `--exclude`, does not match `--provider`, is missing from `fornitori`, or profile has `attivo: false`.
2. **Model inventory (P1)**: `stato_inventario()` finds `esito == "ko"` from a live ping within `instradamento.inventario.giorni_validita` (`7` days). Missing, stale, or `incerto` pings do not exclude an arm.
3. **Tools requirement**: tools are required when `categoria` $\in$ `categorie_con_strumenti` (`codice`, `remotion`, `3d`, `ricerche`), or `controllo == "script"` (`--verify`, unless `macro == "testi"`, `--input` is provided, and the task does not match `pattern_strumenti_compito` — in which case the response file path is passed to `--verify` via `REGISTA_RISPOSTA`), or the task matches `pattern_strumenti_compito`. Arms with `capacita.strumenti == false` (such as `qwen-locale`) are excluded.
4. **Vision requirement**: if `categoria` $\in$ `categorie_con_visione` (`visione`), arms with `capacita.visione == false` are excluded.
5. **Context cap**: excluded if $\text{ctx\_tok} > \text{contesto\_frazione\_max} \cdot \text{contesto\_k} \cdot 1000$ (default fraction `0.6`).
6. **Provider availability** (`disponibile()` in `scripts/regista.py`): provider `attivo`, binary present in `PATH` (bypassed in `--demo`), not `login_scaduto`, not `esaurito_fino`, remaining quota $> 0\%$, director reserves satisfied, and level allowed by `livelli_ammessi`.
7. **Circuit breaker** (`instradamento.interruttore`): if an arm records $\ge 3$ technical failures (`errore`, `fermo`, `login`; excluding `rete`, `quota`, `occupato`) within `30` minutes, the arm is paused for `30` minutes from the timestamp of its latest error.

### 3.4 Quality Probability $q$ (Beta-Bernoulli Prior + P7 Learning)

`pianifica()` resolves the prior $p_0$ in order: (1) calibrated `instradamento.capacita.<pid>.q_braccio.<effort>.<category>`, (2) `instradamento.capacita.<pid>.q.<category>` shifted in log-odds space by $\Delta_{\text{effort}}$ relative to `medium`, (3) `p0_da_margine()`. Pairwise preferences from `regista bench --pairwise` (`preferenze.jsonl`) are fused into `statistiche()` as weighted Beta pseudo-observations (`instradamento.preferenze.peso`, default `0.75`).

For each surviving arm on `(categoria, macro, difficulty)`:

1. **Effort-adjusted score and margin**:
   $$s = \text{punteggio}(\text{categoria}) + \delta_{\text{effort}}, \qquad m = s - \text{soglia}(d)$$
   Defaults: $\delta_{\text{effort}}$ is `-0.5` (`low`/`basso`), `0` (`medium`/`medio`), `+0.5` (`high`/`alto`), `+0.75` (`xhigh`/`massimo`); thresholds `soglie` are `facile = 3`, `media = 4`, `difficile = 4.5`.
2. **Prior success probability $p_0$** (`tabella_p0` descending lookup):
   | Margin $m$ | $p_0$ |
   |---|---:|
   | $m \ge 1.0$ | `0.93` |
   | $0.0 \le m < 1.0$ | `0.85` |
   | $-0.5 \le m < 0.0$ | `0.75` |
   | $-1.0 \le m < -0.5$ | `0.60` |
   | $-2.0 \le m < -1.0$ | `0.35` |
   | $m < -2.0$ (`p0_altrimenti`) | `0.15` |
3. **Beta-Bernoulli posterior**:
   $$\alpha_0 = n_0 \cdot p_0, \qquad \beta_0 = n_0 \cdot (1 - p_0) \qquad (n_0 = 6)$$
   When the **P7 learning gate** is active, historical quality outcomes for `(arm, macro, difficulty)` are accumulated from newest to oldest with geometric decay $\gamma = 0.98$ per event (`peso *= 0.98`) in fractional Beta-Bernoulli form using continuous score $v_i \in [0, 1]$ and information weight $u_i \in (0, 1]$:
   $$\alpha = \alpha_0 + \sum_{i} w_i \cdot u_i \cdot v_i, \qquad \beta = \beta_0 + \sum_{i} w_i \cdot u_i \cdot (1 - v_i), \qquad q = \frac{\alpha}{\alpha + \beta}$$
   - Outcome mapping: rich `--verify` pass $\to v_i=1, u_i=1$; trivial `--verify` pass (existence/syntax pattern or minimal output $\le 16$ chars without test-runner indicators) $\to v_i=1, u_i=0.35$ (`peso_controllo_banale`); `ko`/`rifatto`/`scartato` $\to v_i=0, u_i=1$. Outcomes `controllo-rotto` and `controllo-sospetto` (and earlier `ko` attempts of the same suspect delegation) are excluded from $\alpha$/$\beta$, implicit acceptance, and the P7 gate window unless overridden by an explicit director outcome (`regista outcome ID ...`). An explicit director outcome overrides any automatic check on the last `ok` attempt of that delegation.
   - **Sampled cross-family judge (FrugalGPT-style scorer)**: on a deterministic fraction (`campione_probabilita`, default `0.2`, subject to `budget_campione_giorno` = `10` and `verificatore.categorie`) of passing `--verify` delegations, a different-family verifier scores the response and modified files on `[0.0, 1.0]` (`voto_continuo: true`, `peso_giudice: 0.8`) before `registra()` writes the record and returns exit code `0`. By default (`cascata_su_campione: false`), this judge is purely observational: it updates the fractional Beta posterior and prints a warning if $v < 0.5$, without triggering cascades or altering the exit code (if the judge does not respond, `giudizio_campione: "non giudicato"` is recorded). When both a rich `--verify` and a sampled judge score exist, they are blended with weights `1.0` and `peso_giudice`.
   - **Implicit acceptance**: if a delegation's last `ok` attempt has no explicit quality outcome after `accettazione_implicita_ore` (`24` h), it contributes $+0.5$ (`accettazione_implicita_peso`) to $\alpha$ when P7 is active, but does **not** count toward the P7 gate's explicit-outcome coverage.
4. **P7/P8 learning gate** (`instradamento.apprendimento`): inspects the last `finestra_deleghe` (`30`) completed delegations with technical outcome `ok` (excluding `ruolo == "verificatore"` and `prova: true`). Trivial `--verify` passes without a judge score or director outcome count as `peso_controllo_banale` (`0.35`) rather than `1.0` toward coverage. Learning and exploration activate only when at least `30` completed delegations exist **and** at least `soglia_esiti_percento` (`80%`) weighted coverage has an explicit quality outcome. Otherwise $q = p_0$ and exploration is disabled.
5. **Minimum quality threshold $q_{\min}$**:
   `facile = 0.70`, `media = 0.80`, `difficile = 0.88`, `esame = 0.92`, `finale = 0.92`.
6. **Base-effort cap (P10)** (`instradamento.qualita.effort_base`): for `media`, the base effort is `medium`. If a profile's `medium` arm is already eligible ($q \ge q_{\min}$), higher-multiplier efforts of the same profile (e.g., `high`) are marked ineligible (`"sopra l'effort di base"`) and demoted to reserve so medium tasks do not over-spend on reasoning effort.

### 3.5 Quota Shadow Price $\lambda_g$ (P4, P9, P12)

Computed per provider $g$ in `lambda_gruppi()` (`scripts/estensioni.py`). For every active quota window $w$ of provider $g$ (e.g., `5h`, `weekly`, or `unica`):

- $R \in [0, 100]$: remaining quota percentage.
- $H = \max((\text{reset}_w - \text{now}) / 3600,\; 0.1)$ hours until reset (falls back to `ore_finestra[w]`: `5h = 5`, `weekly = 168`, `unica = 720` if missing or past).
- $\text{riserva}$: director reserve percentage on window $w$ from `instradamento.riserva_regista` (`25%` on `weekly` for `claude-principale` and `claude2`) and legacy `profili.riserva_regista` (`15%` on `agy-gemini` `weekly` when Claude weekly usage $> 90\%$).
- $\text{prenotato}$ (P9, parallel in-flight delegations):
  $$\text{prenotato}_g = n_{\text{in-flight},g} \cdot \Delta q_{\text{per-task},g}$$
  where $n_{\text{in-flight},g}$ counts live PID marker files in `<cartella_dati>/in-corso/`, and $\Delta q_{\text{per-task},g}$ is the empirical median of observed $\max(0, \max_w(\text{quota\_prima}_w - \text{quota\_dopo}_w))$ when $\ge 3$ samples exist, else `quota_per_delega_percento[g]`.
- **Burn rate $B$ (%/h)**, first source that has data (shown in the route Lambda line as `history` / `delegations` / `neutral`):
  1. **Quota history**: every quota reading is appended to `quote.json -> storia` (bounded to `storia_ore`, `48` h), so it includes interactive use outside `regista`. Points preceding a quota reset ($r > r_{\text{prev}} + 1$) are discarded. If the remaining segment spans at least `storia_ore_min` (`1` h):
  $$B = \max\!\left(0,\; \frac{r_{\text{start}} - r_{\text{end}}}{\Delta\text{hours}}\right)$$
  2. **Delegations**: sum of `quota_prima - quota_dopo` of logged delegations in the last `storia_ore`, divided by `storia_ore`.
  3. **Neutral**: $B = R / H$ (when $H > 0$).
- **Window scarcity multiplier $\sigma_w$**:
  $$\sigma_w = \operatorname{clamp}\!\left(\frac{B \cdot H + \text{prenotato}_g + 1.0}{\max(R - \text{riserva},\; 0.5)},\; \sigma_{\min},\; \sigma_{\max}\right)$$
  with $\sigma_{\min} = 0.1$ and $\sigma_{\max} = 5$. **Scarcity floor**: for a non-local provider, a window with $R <$ `soglia_scarsita` (`20`) gets $\sigma_w \ge$ `sigma_scarsita_min` (`1.0`), so a nearly empty weekly quota never looks free just because recent burn was low. When projected usage $B \cdot H$ is far below remaining quota $R$, $\sigma_w$ drops toward $0.1$ (encouraging use before reset); when quota is tight relative to $B \cdot H$ or close to the director reserve, $\sigma_w$ rises up to $5$.
- **Final shadow price**:
  $$\lambda_g = \text{base\_lambda}_g \cdot \max_{w} \sigma_w$$
  (or $\text{base\_lambda}_g \cdot 1.0$ if the provider exposes no windows, e.g., `locale-qwen` with $\text{base\_lambda} = 0$).

### 3.6 Expected Cost $E[C]$ (P3, P5)

Cost is measured in **1K token-equivalents at $\lambda = 1$**.

1. **Observed token-equivalents** in `registro.jsonl`:
   $$T_{\text{eq}} = \frac{\text{output} + 0.1 \cdot \text{input}}{1000}$$
2. **Estimation of $T$ (K token-eq) and $t$ (minutes)** via `_stima()`:
   - If `(arm, macro)` has $\ge \text{campioni\_min}$ (`3`) logged runs, use its median.
   - Else if `(arm)` across all macros has $\ge 3$ runs, use its median.
   - Otherwise construct a prior $p$:
     1. Rescale another effort $e_2$ of the same profile with $\ge 3$ logged runs by $\frac{\text{moltiplicatore\_effort}[e]}{\text{moltiplicatore\_effort}[e_2]}$ (`low=0.6`, `medium=1.0`, `high=1.6`, `xhigh=2.5`) — skipped if `effort_cambia_modello: true` (e.g., `qwen-locale`, where effort swaps 4B vs. 9B models).
     2. Look up `token_iniziali_k[arm]` (or rescale a sibling effort in `token_iniziali_k`).
     3. Fallback: $T_{\text{prior}} = \text{token\_predefiniti\_k}\;(30) \cdot \text{moltiplicatore\_effort}[e]$, and $t_{\text{prior}} = \text{minuti\_fissi}\;(0.5) + \frac{T \cdot 1000}{\text{velocita} \cdot 60}$.
   - If `1` or `2` samples exist in the same macro (`propri`), blend them with the prior:
     $$\hat{x} = \frac{n \cdot \operatorname{median}(\text{propri}) + \text{campioni\_min} \cdot p}{n + \text{campioni\_min}}$$
3. **Technical failure probability $p_{\text{tech}}$**:
   $$p_{\text{tech}} = \frac{f_t + a_0}{n_t + a_0 + b_0} \qquad ([a_0, b_0] = [0.5, 9.5])$$
   where $n_t$ counts non-`rete`/non-`quota`/non-`occupato`/non-`config`/non-`controllo-rotto` runs of the arm and $f_t$ counts `errore`, `fermo`, `login`.
4. **Single-attempt cost $C_1$**:
   $$c_{\text{tok}} = \lambda_g \cdot \text{peso} \cdot T$$
   $$c_{\text{tempo}} = w_t \cdot t + p_{\text{tech}} \cdot w_t \cdot \text{penalita\_tecnica\_minuti}$$
   $$C_1 = c_{\text{tok}} + c_{\text{tempo}}$$
   with $w_t = 2$ (`w_t_per_minuto`) and `penalita_tecnica_minuti = 3`. `peso` (`instradamento.capacita.<pid>.peso`) models relative quota consumption between models sharing the same provider pool.
5. **Verification cost $c_{\text{ver}}$** (`instradamento.costo.verifica`):
   `script = 0` (`--verify`), `criteri = 3` (`--criteria`), `regista = 12` (manual director review).
6. **Total expected cost $E[C]$**:
   Let $\text{rif}$ be the reference candidate with the highest $q$ (tie-breaking on lowest $C_1$):
   $$E[C] = C_1 + c_{\text{ver}} + (1 - q)\cdot\left(C_{1,\text{rif}} + c_{\text{ver}}\right)$$
   The rework term $(1 - q)(C_{1,\text{rif}} + c_{\text{ver}})$ penalizes cheap, low-$q$ arms by the expected cost of re-running and re-verifying on the most reliable available arm.

### 3.7 Safe Choice, Exploration (P8), and Cascade (P6)

- **Safe arm (`sicuro`)**: the eligible arm ($q \ge q_{\min}$ and not demoted by P10) with minimum $E[C]$. If no arm reaches $q_{\min}$, falls back to the candidate with highest $q$ (tie-break minimum $E[C]$) and emits a warning.
- **Thompson-sampling exploration (P8)**: active only when P7 is active, not forced (`--model`), `difficulty` $\in \{\text{facile}, \text{media}\}$, `ruolo_eff == "normale"`, and an automatic check (`--verify` or `--criteria`) is attached. With probability `0.1` (`esplorazione.probabilita`):
  - Filters candidates with $n_{\text{gruppo}} < 10$, $p_0 \ge 0.6$, and $\lambda_g \le 2$.
  - Samples $q_t \sim \operatorname{Beta}(\alpha, \beta)$ for each; keeps those with $q_t \ge q_{\min} - 0.1$ (`tolleranza_q`).
  - Minimizes $E_t = C_1 + c_{\text{ver}} + (1 - q_t)(C_{1,\text{sicuro}} + c_{\text{ver}})$. If the winner differs from `sicuro`, it runs with `modo = "esplorazione"`.
- **Cascade (P6)**: enabled when an automatic check (`--verify` or `--criteria`) is present, `difficulty != "difficile"`, `ruolo_eff == "normale"`, and not forced:
  - **Cheap start** (if not exploring): among candidates with $q \ge q_{\min} - 0.15$ (`cascata.tolleranza_q`), picks $c$ with minimum $C_1$ and computes:
    $$E_{\text{cascata}} = C_1 + c_{\text{ver}} + (1 - q)\cdot\left(C_{1,\text{sicuro}} + c_{\text{ver}}\right)$$
    If $c \neq \text{sicuro}$ and $E_{\text{cascata}} < E_{\text{sicuro}}$, execution starts on $c$ (`modo = "cascata"`).
  - **Pre-check (`--verify`)**: before launching any worker, the `--verify` command runs once in `cwd` (same shell and timeout). If it exits `126`/`127` or stderr matches a shell syntax / missing-command error (`syntax error`, `unexpected EOF`, `command not found`, missing `sh`/`bash`), delegation aborts without launching any worker, logs `controllo-rotto`, and exits with code `5`. If it already exits `0`, an informational warning is printed and execution continues.
  - **Jump on failed check (`qual == "ko"`)**: `prossimo_salto()` allows up to `salti_max = 2` jumps:
    - If it is the final jump or a failed exploration, jumps straight to `sicuro` (if untried).
    - Otherwise picks the untried candidate with lowest $E[C]$ among those with $q \ge q_{\min} - 0.15$ that either raise quality by at least `salto_q_min` (`q >= q_cur + 0.05`) **or** belong to a different model family (`famiglia != famiglia_cur`).
    - **Identical-output guard (`controllo-sospetto`)**: if a failing `--verify` check produces the same normalized output (numbers, durations, hex addresses, and temp paths stripped) as an earlier `ko` on a different arm, the cascade stops immediately with `esito_qualita = "controllo-sospetto"`, saves the output, invites the user to inspect `--verify`, and exits with code `5`.
    - Prepends a `[CASCATA: ...]` block (wrapped in anti-injection data markers) with the check failure reason, modified files, and the tail of the previous output (up to `max_caratteri_lavoro_parziale // 2`).
    - If jumps are exhausted or cascade is disallowed, saves the output and exits with code `4` (`ESITO: controllo-fallito`).

### 3.8 Technical Handovers, Network Outage, and Fallback Mode

- **CPU-aware idle detection**: every worker runs in its own session (`start_new_session=True`). If `stdout`/`stderr` stay silent past `inattivita_minuti` (`5` min, or `20` min for `remotion`/`3d`), `_cpu_gruppo(pgid)` sums `%cpu` across the process group (`ps -eo pgid=,%cpu=`). If $> 2.0\%$, the timer resets; otherwise `SIGTERM` (3s grace) $\to$ `SIGKILL` terminates the process group and returns `fermo`.
- **Quota exhaustion & pre-launch disk refresh**: detected during streaming or on exit via `pattern_quota` (including `quota reached`, `third-party usage limit`, and `individual quota`). `segna_esaurito()` writes `esaurito_fino` atomically under `quote.lock`, parsing reset timestamps from 4 formats (`|epoch`, ISO-8601, relative `resets in 2h 30m`, clock time `resets at 8:30pm (TZ)`), or applying exponential backoff `base * min(2**consec, 4)` minutes (`base = 60`, cap `4h`). Immediately before every worker launch (initial attempt, handovers, cascades, and retries), `regista` re-reads `quote.json` from disk (zero network calls): if a parallel process marked the chosen provider unavailable, non-forced delegations re-route excluding that provider and forced delegations exit with code `1` without launching.
- **Partial-work handover**: on `fermo`, `quota`, or `timeout`, up to `20000` trailing characters plus the list of modified files in `cwd` (via `git status --short` or depth-3 `mtime` scan, max 40 files) are passed to the next arm in `ordine` wrapped in random-nonce data markers.
- **`config` / `NON_POSSO` / `occupato` / `login`**: invalid model errors (e.g. AGY `invalid model selection`) classify as `config` (checked before `rete`/`errore`), never retry on the same arm, exclude that arm for the remainder of the delegation, and suggest `regista inventory --ping`; a `NON_POSSO` response prefix becomes `errore` and fails over; exit code `75` or `OCCUPATO` (e.g., busy local model or slot wait timeout) returns `occupato` and fails over; `pattern_login` marks `login_scaduto` until `regista probe <provider>` succeeds. Error details saved to `registro.jsonl` prefer lines matching `error|ERROR|usage limit|turn.failed` so startup warnings (such as Codex MCP warnings) do not hide the root cause.
- **Network errors**: matching `esecuzione.pattern_rete` on non-local providers retries on the **same** provider with backoff `attese_rete_secondi` (code default `[60, 120, 240]` s) before exiting with code `3`. Globally, if `rete_giu` triggers ($\ge 3$ `rete` outcomes across $\ge 2$ providers within `10` min), execution stops immediately with exit code `3`.
- **Deterministic fallback (`instradamento.attivo = false`)**: filters profiles with `punteggio >= soglie[d]` (`facile=3`, `media=4`, `difficile=5`), adds `penalita_quota` (`+2` if remaining $< 20\%$, `+1` if $< 40\%$), and sorts available eligible profiles by `(costo, -punteggio, pid)`, appending below-threshold reserves sorted by `(-punteggio, costo, pid)`.

### 3.9 Offline Router Evaluation (`regista report` / `bilancio`)

Implemented in `calcola_confronto_router()` (`scripts/estensioni.py`) and exported via `esporta_bilancio()` (`scripts/regista.py`). Runs entirely offline at zero token cost from `registro.jsonl` (and optional `preferenze.jsonl` when present).

1. **Observed quota cost** per routed delegation $i$ (grouping all worker attempts, cascade jumps, and attached `verificatore` calls by `id`; excluding `prova: true`, `diretta: true`, `controllo-rotto`, `config`-only, pre-router records, orphan verifiers, and—when `misura.escludi_forzati` is `true`—forced `--model` runs, each reported in an explicit exclusion count):
   $$C_{\text{obs}}(i) = \sum_{k \in \text{attempts}(i)} \lambda_{g(k)} \cdot \text{peso}_{b(k)} \cdot T_{\text{eq},k}, \qquad C_{\text{obs,base}}(i) = \sum_{k \in \text{attempts}(i)} \text{base\_lambda}_{g(k)} \cdot \text{peso}_{b(k)} \cdot T_{\text{eq},k}$$
   Comparing $C_{\text{obs}}$ alongside $C_{\text{obs,base}}$ separates routing quality from transient quota scarcity fluctuations.
2. **Counterfactual baselines**:
   - **Strong baseline** (`misura.baseline_forte`, default `"gemini-neon:high"`, overridable per invocation via `--baseline ARM`): uses real tokens and outcome when delegation $i$ ran on the strong arm, otherwise rescales observed tokens via the ratio of `_stima()` token medians between the strong arm and the executed arm in the same macro-category and estimates quality from the current Beta posterior (plus `preferenze.jsonl` when available).
   - **Cheapest eligible baseline**: selects the lowest quota-cost arm passing the delegation's offline hard filters (tools, vision, context cap) with $q \ge q_{\min} - \text{tolleranza\_q}$ (cascade tolerance) and estimates its cost and quality with the same method.
3. **Savings, PGR, and APGR-Q curve**:
   $$\text{Savings vs. strong} = 1 - \frac{\sum_i C_{\text{obs}}(i)}{\sum_i \hat{C}_{\text{forte}}(i)}, \qquad \text{PGR} = \frac{Q_{\text{router}} - Q_{\text{econ}}}{Q_{\text{forte}} - Q_{\text{econ}}}$$
   When $Q_{\text{forte}} - Q_{\text{econ}} < 0.02$, PGR is reported as `N/A (insufficient quality gap)`. Sweeping a virtual quality threshold $\tau$ across 10 grid points from `0.60` to `0.96` simulates offline arm selection on the same $N$ delegations, producing $(c(\tau), \text{PGR}(\tau))$ where $c = \hat{C}/\hat{C}_{\text{forte}} \in [0, 1]$. Integrating with the trapezoidal rule over `misura.apgr_fascia_costo` (default `[0.2, 0.8]`, normalized by band width) yields **APGR-Q** $\in [0, 1]$.
4. **Transparency and CLI flags**: the report prints a 3-row summary table, PGR/APGR-Q, a 5-point curve excerpt, exclusion counts, a low-sample warning below `misura.campioni_min_confronto` (`10`), and a methodology note stating direct vs. counterfactual counts (and that counterfactual quality shares the router's Beta model until empirical benchmark/preference data accumulate). Use `--no-compare` (`--senza-confronto`) to omit the section, `--baseline ARM` to override the strong baseline, and `--json` / `--export md|csv` for structured output.

---

## 4. Configuration Reference

All defaults below come from `config.example.json` (code fallbacks noted in parentheses when different).

| Config key | Default | Description |
|---|---:|---|
| `instradamento.attivo` | `true` | Enable expected-cost routing (`false` = score-based fallback) |
| `instradamento.requisiti.categorie_con_strumenti` | `["codice","remotion","3d","ricerche"]` | Categories requiring `capacita.strumenti == true` |
| `instradamento.requisiti.categorie_con_visione` | `["visione"]` | Categories requiring `capacita.visione == true` |
| `instradamento.requisiti.contesto_frazione_max` | `0.6` | Max fraction of `contesto_k` allowed for input context |
| `instradamento.rubrica.file_soglie` | `[1, 4]` | File-count thresholds for $f \in \{0, 1, 2\}$ |
| `instradamento.rubrica.contesto_soglie_k` | `[20, 100]` | Context thresholds (K tokens) for $c \in \{0, 1, 2\}$ |
| `instradamento.rubrica.facile_max` / `media_max` | `2` / `5` (code fallback `3` / `6`) | Max rubric totals for `facile` and `media` |
| `instradamento.rubrica.difficile_se_giudizio_pieno` | `true` | Promote to `difficile` if $a + d + r = 6$ |
| `instradamento.qualita.delta_effort` | `low:-0.5, medium:0, high:+0.5, xhigh:+0.75` | Score adjustment per effort (Italian aliases identical) |
| `instradamento.qualita.soglie` | `facile:3, media:4, difficile:4.5` | Margin baseline per difficulty |
| `instradamento.qualita.tabella_p0` | `[[1,0.93],[0,0.85],[-0.5,0.75],[-1,0.6],[-2,0.35]]` | Margin $\to$ prior $p_0$ lookup table |
| `instradamento.qualita.p0_altrimenti` | `0.15` | Prior $p_0$ when $m < -2.0$ |
| `instradamento.qualita.priore_n0` | `6` | Pseudo-count strength of Beta prior |
| `instradamento.qualita.decadimento` | `0.98` | Per-event geometric decay factor $\gamma$ |
| `instradamento.qualita.accettazione_implicita_ore` | `24` | Hours before an unrated `ok` run gets implicit credit |
| `instradamento.qualita.accettazione_implicita_peso` | `0.5` | Positive weight of implicit acceptance |
| `instradamento.qualita.peso_controllo_banale` | `0.35` | Information weight $u_{\text{banale}}$ for trivial `exit 0` checks |
| `instradamento.qualita.peso_giudice` | `0.8` | Information weight $u_{\text{giudice}}$ for continuous judge scores |
| `instradamento.qualita.pattern_controllo_banale` | `^\s*(test\s+-[efds]\|ls\b\|true\b\|...)` | Regex matching existence/syntax-only verify commands |
| `instradamento.qualita.output_banale_max_caratteri` | `16` | Max output length for an `exit 0` check to be classified trivial |
| `instradamento.qualita.q_min` | `facile:0.7, media:0.8, difficile:0.88, esame:0.92, finale:0.92` | Minimum eligible quality probability |
| `instradamento.qualita.effort_base` | `{"media": "medium"}` | P10 base-effort cap per difficulty |
| `instradamento.costo.w_t_per_minuto` | `2` | Time cost weight $w_t$ per minute |
| `instradamento.costo.penalita_tecnica_minuti` | `3` | Penalty minutes multiplied by $p_{\text{tech}} \cdot w_t$ |
| `instradamento.costo.verifica` | `script:0, criteri:3, regista:12` | Verification cost $c_{\text{ver}}$ |
| `instradamento.costo.campioni_min` | `3` | Min runs for empirical median (and prior blend weight) |
| `instradamento.costo.token_predefiniti_k` | `30` | Default $T$ (K token-eq) before effort multiplier |
| `instradamento.costo.moltiplicatore_effort` | `low:0.6, medium:1.0, high:1.6, xhigh:2.5` | Effort scaling multipliers for $T$, $t$, and P10 ordering |
| `instradamento.costo.minuti_fissi` | `0.5` | Fixed overhead minutes in speed-based time prior |
| `instradamento.costo.p_tech_priore` | `[0.5, 9.5]` | Beta prior $[a_0, b_0]$ for technical error rate (mean `0.05`) |
| `instradamento.quota.base_lambda` | `locale-qwen:0, codex:0.3, agy-gemini:1, agy-claude:1.5, claude2:4, claude-principale:4` | Base shadow price per provider |
| `instradamento.quota.sigma_min` / `sigma_max` | `0.1` / `5` | Clamp bounds for scarcity multiplier $\sigma_w$ |
| `instradamento.quota.storia_ore` / `storia_ore_min` | `48` / `1` | Burn-rate lookback window and minimum span (hours) |
| `instradamento.quota.soglia_scarsita` / `sigma_scarsita_min` | `20` / `1.0` | Scarcity floor: non-local window below this % remaining gets at least this $\sigma_w$ |
| `instradamento.preferenza_locale` | `attiva:true, margine:0.10` | Among arms meeting `q_min`, prefer a zero-cost local arm whose $E[C] \le (1+\text{margine}) \cdot E[C]_{\min}$; row tagged `(local preference)` |
| `instradamento.quota.ore_finestra` | `5h:5, weekly:168, unica:720` | Default window durations (hours) when reset time is absent |
| `instradamento.quota.quota_per_delega_percento` | `agy-gemini:2, agy-claude:3, claude-*:2, codex:1, locale-qwen:0` | Prior % quota reserved per in-flight worker (P9) |
| `instradamento.riserva_regista` | `finestra:"weekly"`, `claude-principale:25, claude2:25` | Weekly % reserved for the director (P12) |
| `instradamento.esplorazione` | `prob:0.1, lambda_max:2, n_max:10, p0_min:0.6, tolleranza_q:0.1` | Thompson sampling exploration parameters (P8) |
| `instradamento.cascata` | `salti_max:2, tolleranza_q:0.15, salto_q_min:0.05, timeout_verifica_secondi:300` | Cascade and shell verification parameters (P6) |
| `instradamento.apprendimento` | `finestra_deleghe:30, soglia_esiti_percento:80` | Learning gate window and coverage threshold (P7/P8) |
| `instradamento.interruttore` | `errori:3, minuti:30, pausa_minuti:30` | Circuit breaker trigger and pause duration |
| `instradamento.rete_giu` | `esiti:3, minuti:10, fornitori_min:2` | Global network outage stop condition |
| `instradamento.inventario.giorni_validita` | `7` | Days a `KO` ping excludes an arm (`paralleli_ping: 4`) |
| `instradamento.verificatore` | `10 text/code categories, max_caratteri:40000` | Cross-family verifier allowlist and prompt cap (P11) |
| `instradamento.verificatore.campione_probabilita` | `0.2` | Deterministic 1-in-N sampling probability on passing `--verify` runs |
| `instradamento.verificatore.voto_continuo` | `true` | Request continuous `0.0–1.0` judge score instead of binary `OK`/`KO` |
| `instradamento.verificatore.soglia_voto_ok` | `0.6` | Score threshold for explicit `--criteria` `ok` vs `ko` |
| `instradamento.verificatore.cascata_su_campione` | `false` | If `false`, sampled judge is observational only (no cascade) |
| `instradamento.verificatore.budget_campione_giorno` | `10` | Daily cap on sampled judge calls |
| `esecuzione.inattivita_minuti` | `5` (`remotion:20, 3d:20`) | Idle timeout before CPU check and termination |
| `esecuzione.cache_quote_secondi` | `120` | Quota cache TTL in seconds |
| `esecuzione.riprova_quota_senza_orario_minuti` | `60` | Base backoff (minutes) when reset timestamp is missing |
| `esecuzione.max_caratteri_lavoro_parziale` | `20000` | Max partial-output characters passed on handover |
| `misura.confronto_attivo` | `true` | Enable router vs. baseline comparison in `regista report` / `bilancio` |
| `misura.baseline_forte` | `"gemini-neon:high"` | Strong reference arm for counterfactual cost/quality comparison |
| `misura.apgr_fascia_costo` | `[0.2, 0.8]` | Normalized quota-cost interval for APGR-Q trapezoidal integration |
| `misura.escludi_forzati` | `true` | Exclude forced `--model` delegations from router comparison metrics |
| `misura.campioni_min_confronto` | `10` | Minimum routed delegations before suppressing low-significance warning |
| `instradamento.cache.attiva` | `true` | Enable exact response cache for tool-free tasks in `categorie_ammesse` (`--no-cache` bypasses; `regista cache stats\|clear`) |
| `instradamento.cache.ttl_ore` | `168` | Cache entry TTL in hours (7 days); entries are `0600` under `0700` `<data_dir>/cache/` |
| `instradamento.cache.max_mb` | `50` | Maximum cache disk footprint in MB (evicts expired first, then LRU) |
| `instradamento.cache.categorie_ammesse` | `["serie","sintesi","verifica","documenti","dati","email"]` | Categories eligible for exact caching (only when `strumenti == false`) |
| `instradamento.cache.pattern_sensibili` | `(?i)(password\|api[_-]?key\|secret\|bearer\|\.env\|private[_-]?key)` | Regex on task/input/criteria that bypasses cache read and write |
| `instradamento.accorpamento.attivo` | `true` | Enable explicit JSONL batch concatenation via `operaio-agy --batch FILE.jsonl` (`{id, compito, input?, out?}`) |
| `instradamento.accorpamento.categorie` | `["serie"]` | Categories eligible for batch concatenation |
| `instradamento.accorpamento.max_elementi` | `8` | Maximum items packed into a single batch call |
| `instradamento.accorpamento.max_token_elemento` | `1500` | Maximum estimated tokens per batched item (larger items run singly) |
| `instradamento.accorpamento.contesto_frazione_max` | `0.35` | Maximum input context fraction for a concatenated batch |
| `instradamento.accorpamento.riprova_singoli_su_errore` | `true` | Fall back to single execution only for missing/malformed items after batch split |

---

## 5. Worked Numerical Example (`route --demo`)

Running the built-in synthetic demo (zero external CLIs invoked):

```bash
python3 scripts/regista.py route --demo --category codice --rubric 1,1,1
```

Produces the following real output:

```text
[DEMO] dati sintetici da examples/demo/ (nessuna CLI esterna invocata)
Categoria codice (macro codice), difficolta' media [rubrica; rubrica file 0 + contesto 0 + apertura 1 + dominio 1 + rischio 1 = 3], ruolo normale, controllo regista, q_min 0.80
Apprendimento P7/P8: ATTIVO (esiti di qualita' 27/30 = 90.0%; serve >= 80% delle ultime 30)
Lambda (prezzo ombra) per gruppo: agy-claude 0.67 [5h R84 H3 B4.667 s0.19, weekly R74 H86 B0.375 s0.45] | agy-gemini 0.96 [5h R62 H2 B11.333 s0.43, weekly R48 H54 B0.834 s0.96] | claude-principale 5.58 [weekly R58 H90 B0.5 s1.39 ris25, 5h R72 H3 B7.333 s0.29] | claude2 1.71 [weekly R82 H112 B0.209 s0.43 ris25, 5h R91 H4 B2.667 s0.12] | codex 0.21 [unica R78 H320 B0.166 s0.69]
 #  braccio                  fornitore             q   E[C] =  tok*L + tempo + rifac + verif      L  note
 1  sonnet-agy:low           agy-claude         0.85   20.0 =    3.2 +   1.3 +   3.4 +   12   0.67  <- SCELTO (sicuro)
 2  sonnet-agy:medium        agy-claude         0.95   20.5 =    5.4 +   1.9 +   1.2 +   12   0.67  
 3  gemini-hydrogen:high     agy-gemini         0.85   20.9 =    3.6 +   1.8 +   3.4 +   12   0.96  
 4  gemini-neon:low          agy-gemini         0.85   22.1 =    5.2 +   1.5 +   3.4 +   12   0.96  
 5  gemini-neon:medium       agy-gemini         0.95   23.9 =    8.6 +   2.2 +   1.1 +   12   0.96  
 6  gemini-hydrogen:xhigh    agy-gemini         0.85   25.2 =    6.4 +   3.4 +   3.4 +   12   0.96  
 7  gpt-5.6-terra:medium     codex              0.85   35.5 =    6.2 +  13.8 +   3.4 +   12   0.21  
 8  sonnet-claude2:low       claude2            0.85   39.7 =   18.5 +   5.8 +   3.4 +   12   1.71  
 9  opus-agy:low             agy-claude         0.85   47.0 =   20.3 +  11.3 +   3.4 +   12   0.67  
10  sonnet-claude2:medium    claude2            0.93   53.2 =   30.9 +   8.8 +   1.6 +   12   1.71  
11  opus-agy:medium          agy-claude         0.93   65.3 =   33.8 +  17.9 +   1.6 +   12   0.67  
12  opus-claude2:low         claude2            0.85   78.2 =   51.5 +  11.3 +   3.4 +   12   1.71  
    ... altri 26 bracci ammessi o di riserva (regista instrada ... --tutti)
Esclusi: servono strumenti (file, comandi, web): qwen-locale:basso, qwen-locale:alto | profilo disattivato: gpt-6.2-astra:low, gpt-6.2-astra:medium, gpt-6.2-astra:high
```

### Step-by-Step Verification

1. **Rubric & thresholds**:
   - No `--input` files ($f = 0$, $c = 0$), `--rubric 1,1,1` ($a = 1, d = 1, r = 1$) $\implies \text{tot} = 3$.
   - Since $2 < 3 \le 5$, difficulty is `media`, $q_{\min} = 0.80$, macro is `codice`, and without `--verify`/`--criteria` the control mode is `regista` ($c_{\text{ver}} = 12$).
   - `examples/demo/registro.jsonl` has `27/30` (`90.0% >= 80%`) explicit quality outcomes, so the P7/P8 learning gate is **active**.

2. **Hard filters**:
   - `codice` is in `categorie_con_strumenti`, so `qwen-locale:basso` and `qwen-locale:alto` (`strumenti: false`) are excluded.
   - `gpt-6.2-astra` has `attivo: false`, so its 3 arms are excluded.

3. **Shadow prices $\lambda_g$** (with `in_corso = 0`, hence `prenotato = 0`):
   - **`agy-claude`** (`base_lambda = 1.5`, `riserva = 0`):
     - `5h`: $R = 84$, $H = 3.2\text{ h}$, $B = 4.667\%/\text{h} \implies \sigma_{5\text{h}} = \frac{4.667 \times 3.2 + 1}{84} = 0.188$.
     - `weekly`: $R = 74$, $H = 86.0\text{ h}$, $B = 0.375\%/\text{h} \implies \sigma_{\text{weekly}} = \frac{0.375 \times 86.0 + 1}{74} = 0.449$.
     - $\lambda_{\text{agy-claude}} = 1.5 \times \max(0.188, 0.449) = 0.674$ (printed `0.67`).
   - **`agy-gemini`** (`base_lambda = 1.0`, `riserva = 0`):
     - `weekly` dominates: $R = 48$, $H = 54.0\text{ h}$, $B = 0.834\%/\text{h} \implies \sigma_{\text{weekly}} = \frac{0.834 \times 54.0 + 1}{48} = 0.959 \implies \lambda_{\text{agy-gemini}} = 0.959$ (`0.96`).
   - **`claude-principale`** (`base_lambda = 4.0`, `riserva = 25%` on `weekly`):
     - Effective headroom is $R - \text{riserva} = 58 - 25 = 33$, with $H = 90.0\text{ h}$, $B = 0.5\%/\text{h} \implies \sigma_{\text{weekly}} = \frac{0.5 \times 90.0 + 1}{33} = 1.394 \implies \lambda_{\text{claude-principale}} = 4.0 \times 1.394 = 5.576$ (`5.58`).

4. **Reference arm `rif` (for the rework term)**:
   - `gemini-neon:medium` has score `5` on `codice`, $\delta_{\text{medium}} = 0 \implies m = 5 - 4 = +1.0 \implies p_0 = 0.93$, prior $(\alpha_0, \beta_0) = (5.58, 0.42)$.
   - With `3` positive outcomes in `(gemini-neon:medium, codice, media)` and decay $\gamma = 0.98$:
     $$\alpha = 5.58 + 1 + 0.98 + 0.98^2 = 8.5204, \qquad q = \frac{8.5204}{8.5204 + 0.42} = 0.9530$$
   - Empirical medians (`registro codice (3)`): $T = 9.0\text{K}$, $t = 1.017\text{ min}$, $p_{\text{tech}} = 0.0263$, $\text{peso} = 1.0$:
     $$c_{\text{tok}} = 0.959 \times 1.0 \times 9.0 = 8.63, \qquad c_{\text{tempo}} = 2 \times 1.017 + 0.0263 \times 2 \times 3 = 2.19$$
     $$C_{1,\text{rif}} = 10.82, \qquad C_{1,\text{rif}} + c_{\text{ver}} = 10.82 + 12 = 22.82$$
   - Because `gemini-neon:medium` has the highest $q$ (`0.9530`) among all candidates, every arm's rework term uses $22.82$.

5. **Winning arm #1 — `sonnet-agy:low`**:
   - Score `5`, $\delta_{\text{low}} = -0.5 \implies s = 4.5$, $m = 4.5 - 4.0 = +0.5 \implies p_0 = 0.85$. No logged quality outcomes for `(sonnet-agy:low, codice, media)` ($n = 0$), so $q = 0.85 \ge 0.80$.
   - Token & time estimates: rescaled from `sonnet-agy:medium` (`registro (5)`: median $T = 8.0\text{K}$, $t = 0.85\text{ min}$) by $\frac{0.6}{1.0}$:
     $$T = 4.8\text{K}, \qquad t = 0.51\text{ min}$$
   - Technical failure prior ($n_t = 0, f_t = 0$): $p_{\text{tech}} = \frac{0.5}{0.5 + 9.5} = 0.05$.
   - Cost breakdown ($\lambda = 0.674$, $\text{peso} = 1.0$):
     $$c_{\text{tok}} = 0.674 \times 1.0 \times 4.8 = 3.24 \text{ (printed } 3.2\text{)}$$
     $$c_{\text{tempo}} = 2 \times 0.51 + 0.05 \times 2 \times 3 = 1.02 + 0.30 = 1.32 \text{ (printed } 1.3\text{)}$$
     $$\text{rework} = (1 - 0.85) \times 22.82 = 3.42 \text{ (printed } 3.4\text{)}$$
     $$E[C] = 3.24 + 1.32 + 3.42 + 12 = 19.98 \approx \mathbf{20.0}$$

6. **Comparison with runners-up and demotions**:
   - **#2 `sonnet-agy:medium`**: $p_0 = 0.93$, plus `2` positive outcomes $\implies \alpha = 5.58 + 1 + 0.98 = 7.56, \beta = 0.42 \implies q = 0.9474$. Higher token/time cost ($5.39 + 1.90 = 7.29$) is almost offset by lower rework ($0.0526 \times 22.82 = 1.20$), yielding $E[C] = 20.5$.
   - **#3 `gemini-hydrogen:high`**: cheaper `peso = 0.5` keeps $c_{\text{tok}} = 3.6$, yielding $E[C] = 20.9$.
   - **`sonnet:low` on `claude-principale`**: same capability as `sonnet-agy:low`, but $\lambda = 5.576$ (driven by `base_lambda = 4` and the `25%` director reserve) inflates $c_{\text{tok}}$ to `60.2` and $E[C]$ to `81.4` (#13).
   - **`sonnet-agy:high`**: although $q = 0.93$ and $E[C] = 25.2$, P10 demotes it (`sopra l'effort di base`) because `sonnet-agy:medium` is already eligible for a `media` task.
   - Because `controllo == "regista"` (no `--verify` or `--criteria`), both P8 exploration and P6 cascade stay off, and `sonnet-agy:low` is selected as `sicuro`.
