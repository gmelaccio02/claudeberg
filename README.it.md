*[Read in English](README.md)*

# Steven Claudeberg

**Fai rendere i tuoi abbonamenti AI: ogni compito va al modello più economico che lo svolgerà bene, con prezzi calcolati sulle tue quote reali.**

[![CI](https://github.com/gmelaccio02/claudeberg/actions/workflows/ci.yml/badge.svg)](https://github.com/gmelaccio02/claudeberg/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen.svg)

> Progetto di ricerca open source indipendente. Non affiliato, approvato né sponsorizzato da Anthropic, Google o OpenAI. Claude, Gemini e Codex sono marchi dei rispettivi proprietari. Vedi [Uso responsabile e clausola di esonero](#uso-responsabile-e-clausola-di-esonero).

Steven Claudeberg è un **regista per agenti di programmazione**. È insieme una skill per l'agente principale e una piccola CLI. Il regista (Claude Code, Gemini su Antigravity o Codex CLI) fa domande, divide il lavoro e affida ogni pezzo a un **operaio**: un modello con un livello di ragionamento (effort) scelto da uno dei tuoi abbonamenti, oppure un LLM locale gratuito. Ogni operaio viene scelto per ridurre al minimo il **costo atteso** di portare a termine quel pezzo. Il costo atteso è misurato in ciò che per te è davvero scarso in questo momento: le finestre di quota a 5 ore e settimanali, non i dollari a token.

![route --demo: la tabella delle decisioni](docs/demo.svg)

---

## Il problema

Paghi due o tre abbonamenti AI a tariffa fissa: diciamo Claude Max, Google AI con Antigravity e ChatGPT con Codex. Mercoledì raggiungi un limite. Un altro piano si rinnova domenica con metà quota inutilizzata. Il modello da 4B sul tuo portatile resta fermo. Ogni volta scegli a intuito quale agente fa cosa.

Ogni router LLM esistente (LiteLLM, OpenRouter Auto, RouteLLM, Not Diamond…) ottimizza **le fatture a consumo per token**. Con gli abbonamenti a tariffa fissa l'obiettivo è diverso: non si tratta di spendere meno denaro. Vuoi **spendere la quota che comunque scadrebbe, proteggere quella che sta per esaurirsi e non fermarti a metà settimana.**

## Cosa lo rende diverso

| | |
|---|---|
| **Prezzi ombra delle quote** | Ogni abbonamento ha un prezzo λ che sale con la scarsità e con la velocità di consumo e **scende quando la quota rischia di scadere inutilizzata**. Le quote vengono lette in tempo reale dalle CLI ufficiali. |
| **Routing a costo atteso** | Per ogni coppia (modello, effort): probabilità di successo *q*, token, tempi e rischio di guasto tecnico. Sceglie il minimo di `E[C] = tentativo + verifica + (1 − q) × rifacimento`, quindi l'opzione più economica *in media*, non il tentativo più economico. |
| **Verifica integrata nella scelta** | `--verify "pytest -q"` (uscita 0 = superato), oppure `--criteria FILE`, giudicato da **un modello di una famiglia diversa**. Se un controllo fallisce, il compito **passa in cascata** a un'opzione più forte (al massimo 2 salti). |
| **Apprendimento prudente** | Un prior Beta–Bernoulli per categoria ed esplorazione con Thompson sampling. Entrambi si attivano solo quando almeno l'80 % delle ultime 30 delegazioni ha un esito di qualità. |
| **LLM locale consapevole del carico** | Qwen tramite `llama-server`: il modello piccolo è sempre acceso; quello grande gira solo quando la macchina è libera (nessun render pesante, RAM sufficiente). È gratuito, quindi prende ogni compito semplice. |
| **Regie intercambiabili** | Lo stesso metodo funziona con Claude Code, Gemini (Antigravity) o Codex come regista, con **file di piano condivisi** da cui riprende chi subentra. |

Ogni funzione, con esempi e chiavi di configurazione, è descritta in **[docs/features.md](docs/features.md)** (27 sezioni: failover, cascata, verifica, apprendimento, piani, modello locale, pannello, sicurezza…). Il metodo del regista passo dopo passo è in **[docs/method.md](docs/method.md)**.

Cose che esistono già altrove e che **non** rivendichiamo come nuove: chiamare più modelli da una sola CLI, i ruoli architetto/editor, agenti paralleli in worktree, dashboard di utilizzo. Steven Claudeberg usa queste idee; il suo contributo è l'**economia delle quote a tariffa fissa** e il **metodo** costruito sopra.

## Funziona con quello che hai

Non servono tre abbonamenti. Il regista distribuisce il lavoro su quello che già paghi, più ciò che è gratuito:

| Il tuo setup | Cosa fa il router | Da dove iniziare |
|---|---|---|
| **Solo Claude Pro / Max** | Conserva la quota della sessione principale per ragionare; manda il lavoro meccanico a modelli ed effort più economici e, se ce l'hai, a un modello locale | `regista init --preset claude-only` |
| **Claude + ChatGPT (Codex)** | Usa il piano che si rinnoverebbe con quota inutilizzata; fa verificare il lavoro di una famiglia dall'altra | `regista init --preset claude-codex` |
| **Google AI (Antigravity / Gemini) + modello locale** | Gemini per le parti difficili, il modello locale gratuito per ogni compito semplice | `regista init --preset gemini-local` |
| **Nessun abbonamento** | Solo Ollama, LM Studio, llama.cpp o vLLM: costo zero, routing per dimensione e carico | `regista init --preset local-only` |
| **GitHub Copilot / Cursor + modello locale** | Template pronti per le loro CLI | `regista init --preset copilot-cursor-local` |
| **API a consumo (OpenRouter, Groq, …)** | Un budget mensile diventa una quota con il suo prezzo ombra, così la spesa è distribuita nel mese | template in [`providers/`](providers/) |

`regista init` rileva le CLI installate sul tuo computer, chiede quali piani hai e scrive una configurazione **con solo quei fornitori**. I template pronti coprono Claude Code, Antigravity, Codex, Gemini CLI, GitHub Copilot CLI, Cursor, Qwen Code, Amp, OpenCode, Kimi, Aider, Cline, Kiro, Goose e qualsiasi server compatibile con OpenAI ([providers/README.md](providers/README.md)). Poi `regista bench` esegue una piccola suite di compiti neutri, verificati localmente, sui **tuoi** modelli e propone punteggi di successo calibrati sui tuoi risultati, così il router non deve fidarsi dei nostri valori predefiniti. Tutto è spiegato in **[docs/customization.md](docs/customization.md)**.

## Il pannello

`regista panel` apre un pannello web locale (solo 127.0.0.1, con token per sessione) per vedere quote e conti alla rovescia dei rinnovi, modificare fornitori, modelli, effort, riserve di instradamento e prezzi ombra senza toccare il JSON, simulare una decisione di routing su una bozza non salvata, registrare esiti, ripristinare i backup della configurazione e seguire i piani condivisi. Disponibile in inglese e italiano. Provalo con dati sintetici: `regista panel --demo`.

![Il pannello in modalità demo](docs/img/panel-overview.png)

Un giro di ogni scheda è in **[docs/panel.md](docs/panel.md)**.

## Come decide

```mermaid
flowchart TB
  subgraph choose["1 · Choose"]
    direction LR
    T["Task + rubric<br/>openness · domain · risk"] --> F["Hard filters<br/>tools · vision · context<br/>quota · circuit breaker"]
    F --> Q["q per arm<br/>Beta prior + outcomes"]
    F --> L["λ per subscription<br/>scarcity × burn × reserves"]
    Q --> E["E[C] = C1 + verify<br/>+ (1−q)·redo"]
    L --> E
    E --> S["min E[C]<br/>with q ≥ q_min"]
  end
  subgraph run["2 · Run and verify"]
    direction LR
    W["Worker runs"] --> V{"--verify /<br/>--criteria"}
    V -- pass --> D["Done + outcome logged"]
    V -- fail --> C["Cascade to a stronger arm"] --> W
  end
  choose --> run
```

Tutte le formule, i valori predefiniti e un esempio numerico passo passo sono in **[docs/routing.md](docs/routing.md)**.

## Avvio rapido

Requisiti: **macOS, Linux o Windows**, Python ≥ 3.10 (solo libreria standard), più le CLI degli agenti che usi e, facoltativamente, un server per modelli locali (llama.cpp, Ollama, LM Studio). Su Windows il motore e le delegazioni girano in modo nativo; per il pannello e il modello locale gestito conviene usare WSL ([docs/windows.md](docs/windows.md)).

**macOS / Linux**

```bash
git clone https://github.com/gmelaccio02/claudeberg ~/.claude/skills/claudeberg
cd ~/.claude/skills/claudeberg
./install.sh            # installa i comandi e propone `regista init` e `regista setup`
```

**Windows (PowerShell)**

```powershell
git clone https://github.com/gmelaccio02/claudeberg "$env:USERPROFILE\.claude\skills\claudeberg"
cd "$env:USERPROFILE\.claude\skills\claudeberg"
.\install.ps1          # -Yes per la modalità non interattiva, -SkillLink per collegare la cartella della skill
```

**Poi, su ogni sistema**

```bash
regista route --demo --category codice --difficulty media --explain   # nessun account necessario: dati sintetici
regista panel --demo                                                  # il pannello con dati sintetici
regista init                                                          # crea la configurazione dalle CLI che hai
regista doctor                                                        # controllo di salute senza token
regista setup                                                         # statusline, hook, sotto-agenti, adattatori Antigravity/Codex
worker "Fix slugify() so the tests pass" --category codice --rubric 0,0,0 \
       --cwd examples/code-with-tests --verify "python3 -m pytest -q"
```

Per Codex o Gemini come regista, vedi [adapters/](adapters/). Documentazione completa: **[docs/index.md](docs/index.md)**.

## Comandi

Ogni comando ha un nome italiano e un alias inglese, quindi `regista instrada` e `regista route` sono lo stesso comando.

| Comando | Cosa fa |
|---|---|
| `worker "task" --category C --rubric A,D,R --cwd DIR` | Delega un compito. Opzionali: `--verify CMD`, `--criteria FILE`, `--input FILES`, `--exclude PROVIDERS`, `--model M --effort E` per forzare una scelta, `--dry-run` |
| `regista route` | Mostra la tabella delle decisioni (q, E[C] e sue parti, λ) senza eseguire nulla; `--demo` usa dati sintetici |
| `regista status` / `quotas` | Cruscotto di avvio / quote in tempo reale e orari di rinnovo per abbonamento |
| `regista inventory [--ping]` | Quali modelli risultano verificati come funzionanti |
| `regista outcome ID ok\|rifatto\|scartato` | Registra un esito di qualità (alimenta l'apprendimento) |
| `regista report [--days N]` | Delegazioni, token, token stimati del modello principale risparmiati, qualità per fornitore |
| `regista plan new\|mark …` | Piani Markdown condivisi tra registi |
| `regista measure PATH…` | Stima i token prima di leggere file o cartelle |
| `regista check …` | Sei controlli deterministici a costo zero di token (exists, sections, json, words, links, scope) |
| `regista panel` | Pannello web locale per modelli, effort, fornitori, soglie e riserve |
| `regista probe [PROVIDER]` | Test in tempo reale di un fornitore; azzera un segnale di login scaduto |
| `regista sync-agents` | Allinea i file dei sotto-agenti di Claude Code alla configurazione |
| `regista init [--preset NAME]` | Crea una configurazione dalle CLI trovate sul computer o da un preset |
| `regista doctor` | Diagnostica a costo zero di token: CLI, login, quote, configurazione, statusline, hook, modello locale |
| `regista setup [--hosts claude,agy,codex]` | Installa statusline, hook di promemoria, sotto-agenti e adattatori Antigravity/Codex (con backup, `--dry-run`, `--uninstall`) |
| `regista explain ID` / `route --explain` | Spiega una decisione con parole semplici: parti del costo, pressione sulla quota, secondo classificato, esclusioni |
| `regista bench` | Calibra i punteggi di successo sui tuoi modelli con compiti campione verificati localmente |
| `regista category add\|rename\|remove\|list` | Gestisce le categorie di compito ovunque compaiano nella configurazione |
| `regista report --export csv\|md` | Esporta il report delle delegazioni |
| `regista start [--high]` | Avvia il regista configurato |
| `regista browser-login` | Apre un profilo browser isolato per il primo login degli agenti |
| `qwen-locale "prompt"` | Esegue direttamente l'LLM locale (`qwen-locale stato\|avvia\|ferma` = stato, avvio, arresto; `pull` con controllo sha256, `chat`, `recommend` per RAM) |

**La rubrica** sono i tre giudizi che solo tu puoi dare, ciascuno da 0 a 2: **apertura** (specifica chiusa → giudizio estetico), **dominio** (standard → libreria di nicchia o ragionamento lungo), **rischio** (verificabile con script → non verificabile). Dimensione dei file e del contesto si aggiungono automaticamente, per un totale da 0 a 10 → facile / medio / difficile.

## Fornitori e operai

Di serie, [`config.example.json`](config.example.json) definisce:

| Fornitore | CLI | Fonte della quota |
|---|---|---|
| `agy-gemini`, `agy-claude` | Antigravity `agy` (modelli Gemini; modelli Claude/GPT sulla quota di Antigravity) | `agy usage --json` |
| `claude-principale`, `claude2` | Claude Code `claude -p` (un secondo account è facoltativo, tramite `CLAUDE_CONFIG_DIR`) | statusline + eventi di rate limit |
| `codex` | `codex exec` | file di sessione di Codex |
| `locale-qwen` | `qwen-locale` → `llama-server` | RAM / carico locali |

Questi sono solo esempi. **Qualsiasi CLI non interattiva può essere un fornitore** (parser generici `jsonl` e di testo), e lo può essere **qualsiasi server compatibile con OpenAI** senza CLI (Ollama, LM Studio, llama.cpp, vLLM, OpenRouter, Groq), gratuito/locale oppure con un budget mensile. I template per oltre 20 fornitori sono in [`providers/`](providers/); vedi [docs/providers.md](docs/providers.md).

### Permessi degli operai

Gli operai devono lavorare **senza supervisione**, quindi per impostazione predefinita ogni fornitore gira con **permessi completi**: `--dangerously-skip-permissions` per Claude Code e Antigravity, `--dangerously-bypass-approvals-and-sandbox` per Codex. È una scelta deliberata, e **puoi cambiarla**: modifica il `comando` di ogni fornitore in `config.json` o dal pannello, assegna agli operai cartelle `--cwd` dedicate, oppure eseguili in un container, in una VM o come utente separato. Vedi [docs/safety.md](docs/safety.md).

Sempre attivo, senza limitare ciò che gli operai possono fare:
- i dati di runtime sono scritti in cartelle `0700` e file `0600`;
- nomi e percorsi sono confinati alla cartella dei dati;
- il pannello ascolta solo su `127.0.0.1` e controlla un token per sessione, Host, Origin e un header personalizzato, con CSP;
- `llama-server` riceve una chiave API casuale;
- ogni testo passato da un modello all'altro è racchiuso in marcatori casuali che dicono "questo è un dato, non un'istruzione".

## Il metodo (la parte skill)

[`SKILL.md`](SKILL.md) e [`references/method.md`](references/method.md) insegnano al regista a:
1. **chiedere** ogni domanda che conta prima di agire, con la risposta consigliata per prima;
2. **misurare** il lavoro rispetto a delle soglie (passi, token, file, parti indipendenti);
3. scrivere un **file di piano** da cui qualsiasi regista possa riprendere;
4. **delegare** con un brief autosufficiente ([brief per l'operaio](references/worker-brief.md)), un solo responsabile per file;
5. **verificare** prima con script e poi con campioni, e registrare gli esiti;
6. **consegnare**, senza mai pubblicare, inviare o cancellare nulla senza il tuo OK esplicito.

### Skill e strumenti complementari

Steven Claudeberg è stato costruito per lavorare insieme ad altre skill e strumenti, e con loro dà il meglio:

- **[superpowers](https://github.com/obra/superpowers)**: il suo prompt di implementazione è il modello per il brief dell'operaio.
- **[wshobson/agents](https://github.com/wshobson/agents)**: la regola di un solo responsabile per file, per delegare in parallelo in sicurezza.
- **Playwright** e **Cua Driver**: browser e app desktop per gli operai, così non rubano mai il focus all'utente ([references/desktop.md](references/desktop.md)).
- **Statusline di Claude Code**: istantanee live delle quote di Claude.
- **Hook `UserPromptSubmit`** (`bin/regista-promemoria`): ricorda al regista il metodo a ogni prompt.
- Consigliati insieme: **graphify** (grafo di conoscenza del codice prima di grep), **context-mode** (tiene gli output grandi fuori dal contesto del regista), **claude-mem** (memoria tra sessioni), **grill-me** di Matt Pocock (interviste sui requisiti).

## Esempi

Tutti gli esempi sono fittizi e sicuri da eseguire:

- [`examples/demo`](examples/demo/): quote sintetiche e registro delle delegazioni dietro `route --demo`.
- [`examples/code-with-tests`](examples/code-with-tests/): una suite di test che fallisce, sistemata da un operaio, con `--verify` e una cascata.
- [`examples/summarize-locally`](examples/summarize-locally/): appunti di riunione riassunti dal modello locale gratuito.
- [`examples/shared-plan`](examples/shared-plan/): un piano passato da un regista Claude a un regista Gemini.
- [`examples/cross-family-review`](examples/cross-family-review/): documentazione giudicata da un modello di un'altra famiglia con `--criteria`.

## Lavori precedenti

- **FrugalGPT** (Chen, Zaharia & Zou, 2023): cascate di LLM per ridurre il costo delle API.
- **RouteLLM** (Ong et al., 2024): routing appreso tra un modello forte e uno debole.
- **LiteLLM**, **OpenRouter Auto**, **claude-code-router**: gateway multi-fornitore e routing.
- **ccusage**: analisi dell'uso di Claude Code.

Steven Claudeberg riprende le idee di cascata e routing e le applica a un modello di costo diverso: **quote di abbonamento con finestre temporali** invece dei prezzi a token, più la verifica da parte di una famiglia di modelli diversa e un livello locale gratuito.

## Limiti

- Il supporto a Windows è nuovo: la suite di test gira su Windows in CI, ma non è ancora stata usata ogni giorno su una macchina Windows. Lì si consigliano pannello e modello locale gestito sotto WSL ([docs/windows.md](docs/windows.md)).
- Le quote vengono dalle CLI ufficiali e da file locali i cui formati non sono documentati. La lettura è fatta al meglio; se una quota non si può leggere, il fornitore resta utilizzabile finché non segnala un errore di limite.
- Le probabilità di successo iniziali sono euristiche. Il router parte con prudenza, impara dai **tuoi** esiti, e `regista bench` le calibra sui tuoi modelli.
- I nomi dei modelli cambiano spesso. Considera quelli nella configurazione come esempi e aggiornali con `regista inventory --ping` o dal pannello.
- La CLI e il pannello parlano inglese per impostazione predefinita e italiano su richiesta (`"lingua": "it"`). I commenti nel codice e le chiavi di configurazione sono in italiano; ogni comando e opzione ha un nome inglese.

## Uso responsabile e clausola di esonero

- **Ricerca e uso personale.** Steven Claudeberg è un progetto di ricerca sull'instradamento del lavoro tra agenti AI. È fornito per studio e produttività personale.
- **Responsabilità dell'utente.** Sei solo tu responsabile di come lo usi: del rispetto dei termini di servizio di ogni fornitore la cui CLI automatizzi (incluso l'uso di più account), dei permessi che concedi agli operai e di ogni azione che compiono sulla tua macchina.
- **I permessi sono una tua scelta.** Per impostazione predefinita gli operai girano con permessi completi, per poter lavorare senza supervisione. Verificali e modificali in `config.json` prima dell'uso ([docs/safety.md](docs/safety.md)).
- **Nessuna garanzia né responsabilità.** Gli autori non si assumono alcuna responsabilità per danni, perdita di dati, restrizioni dell'account, costi o usi impropri o illeciti. Il software è fornito "così com'è", senza garanzie di alcun tipo, sotto la [Licenza MIT](LICENSE).
- **Nessuna affiliazione.** Questo è un progetto open source indipendente, non affiliato né approvato da Anthropic, Google, OpenAI o da alcun fornitore di modelli.

## Contributi e sicurezza

I contributi sono benvenuti, soprattutto nuovi adattatori per fornitori e lettori di quote. Vedi [CONTRIBUTING.md](CONTRIBUTING.md). Segnala le vulnerabilità in privato come descritto in [SECURITY.md](SECURITY.md).

## Licenza

[MIT](LICENSE)
