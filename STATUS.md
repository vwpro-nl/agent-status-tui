# Projectstatus — agent-status-tui

Laatst bijgewerkt: 2026-11-29 (13:45 lokaal).

## Doel

`agent-status-tui` is het centrale lokale terminaldashboard voor de geïnstalleerde
coding agents. Het bevat twee onderdelen die verschillende vragen beantwoorden:

- `./agent-status-tui` — het bestaande AGENT STATUS-dashboard: hoe staan de
  agents er **nu** voor (5h/week-quota, reset, freshness).
- `./agent-status-tui keepalive` (+ `history`/`monitor`) — de standalone
  keepalive: houdt de Claude- en Codex-sessies actief met een activity-aware,
  klokgebonden schema, en legt van iedere cyclusslot chronologisch vast of
  er gepingd of geskipt is, en wat de provider daarna native rapporteert
  voor 5h/week-quota en reset.

De calibrator (probe-kalibratie/boundary-onderzoek) blijft verwijderd/
gearchiveerd; zie "Calibrator (gearchiveerd)" hieronder. Dit document is nu
op zijn tweede substantiële revisie sinds die verwijdering: de eerste
introduceerde de keepalive-history/observe/render-laag bovenop het bestaande
3001s-interval-model; deze revisie vervangt dat interval-model zelf door een
klokgebonden, activity-aware schema (zie hieronder).

## Authority

Gebruik bij een nieuwe werksessie deze volgorde:

1. `AGENTS.md` — permanente repositoryregels en ontwikkelafspraken.
2. `STATUS.md` — actuele projectstatus en overdracht tussen werksessies.
3. `COMMANDS.md` — praktische commando's.
4. `README.md` — productgedrag, architectuur en gebruik.
5. huidige code, tests en git-history — technische authority wanneer
   documentatie achterloopt.

## Z.ai vervangt Grok (2026-11-29)

Grok wordt niet meer gebruikt en is volledig uit het project verwijderd:
dashboard-adapter (`agentstatus/adapters/grok.py`), `agentstatus/grok_billing.py`,
`Env.grok_home`/`AGENT_STATUS_GROK_HOME`, de keepalive-onderdelen
(`GrokKeepalive`, Grok-observatie in `observe.py`, `--grok-command`/
`--grok-home`, de Grok-placeholders in de systemd-template/`install.sh`), de
`n/a`/`5h00m`-placeholder (`UNSUPPORTED_WINDOWS`) in de renderer, en alle
Grok-tests/fixtures. Bestaande Grok-historiebestanden in de keepalive-state
en `~/.grok` zelf zijn niet aangeraakt.

Nieuw: `agentstatus/adapters/zai.py` (GLM Coding Plan, Lite). Leest de
ongedocumenteerde monitoring-endpoints die Z.ai's eigen usage-plugin
gebruikt: `quota/limit` (5h- en weekvenster met percentage en reset, plus
maandelijks MCP-quotum indien aanwezig) en `model-usage` (requests/tokens
vandaag en deze maand, als muted notitieregel onder de rij). Sleutel uit de
GNOME-keyring (`secret-tool lookup service z-ai key api`), alleen op het
moment van de request en alleen in de `Authorization`-header; nooit gelogd,
gecachet of in fouttekst. Maximaal één fetch per 5 minuten, 10 minuten
back-off na HTTP 429, laatste goede waarden blijven zichtbaar (oranje
leeftijd = stale) met de fout op de notitieregel. Geen Z.ai-keepalive: Z.ai
wordt nooit gepingd, keepalive doet geen Z.ai-calls.

Live bevindingen (2026-11-29): de Lite-respons gebruikt `CREDIT_LIMIT` (niet
`TOKENS_LIMIT`) als venstertype — beide worden gelezen; `unit` 3/`number` 5
= 5h, `unit` 6/`number` 1 = week; er was geen MCP-entry. `model-usage`
accepteert een bereik van minstens 31,5 dag (een kalendermaand past), circa
twee maanden wordt geweigerd ("Parameter validation failed"). Geen
saldo/kosten-endpoint.

Keepalive bezoekt nu `claude`, `codex` (0s/5s). De geïnstalleerde
systemd-unit is bijgewerkt (zonder `--grok-command`).

Bijgesteld (2026-11-29, later): Z.AI heeft dezelfde vorm als CLAUDE en CODEX,
één regel (5h, reset, week, reset, data). De notitieregel eronder (requests/
tokens vandaag en deze maand, MCP-quotum, fouttekst) en het veld `note` van
`AgentStatus` zijn weg; `model-usage` wordt niet meer opgevraagd (één GET per
fetch in plaats van drie), het MCP-quotum wordt genegeerd. Een fout toont,
net als bij de andere agents, alleen in de data-kolom (oranje leeftijd of
`ERR`); de tekst staat in `detail`. De beschrijving hierboven van de
notitieregel en `model-usage` is daarmee historisch.

## Z.ai-ping in keepalive (2026-11-30)

Z.ai doet nu mee in keepalive, als derde agent (`claude`, `codex`, `zai`;
0s/5s/10s). "Geen Z.ai-keepalive" hierboven is daarmee historisch.

- **Ping:** één `POST` naar het coding-endpoint van het plan
  (`/api/coding/paas/v4/chat/completions`; het algemene `/api/paas/v4` zou
  het accountsaldo belasten in plaats van het plan) met `glm-5.3-flash`
  (het goedkoopste model van het plan: invoer 1,15, uitvoer 4 per 10.000
  tokens in credits), prompt `OK`, `max_tokens` 1 (het gedocumenteerde
  minimum), `reasoning_effort` low (denken kan bij dit model niet uit),
  zonder systeemprompt, tools of streaming. Alleen de HTTP-uitkomst telt;
  het antwoord wordt niet gelezen. Sleutelbehandeling als in de adapter.
- **Planning:** Z.ai heeft geen lokale sessiebestanden. De activiteit is het
  begin van het lopende 5h-venster volgens het quota-endpoint (reset min
  5 uur), met een activiteitsvenster van 5 uur: de slot slaat over zolang er
  een venster loopt (wie het ook startte) en pingt alleen als er geen
  loopt, dus hooguit één ping per venster. Onleesbaar quotum = onbekende
  activiteit = ping.
- **Documentatie Z.ai:** "5-hour credits: dynamically refreshed; credit quota
  resets 5 hours after consumption" (devpack-overzicht).
- **Live (10:33):** vóór de ping 5h 0% zonder reset (TUI: `ready`); de ping
  kostte 14 tokens (13 prompt, 1 uitvoer, 0 redeneren, 0 cache),
  `finish_reason` `length`, 1,0 s; daarna 5h 1% met reset 15:33:04, precies
  5 uur na de ping; de TUI toont `1%  4h59m`. Het endpoint rondt af: 14
  tokens zijn ongeveer 0,002 van de 2.000 credits van het 5h-venster (Lite).
- `--model`/`--prompt` gelden alleen voor Claude en Codex.
  `AGENT_STATUS_ZAI=0` laat Z.ai ook in keepalive weg. De geïnstalleerde unit
  heeft alleen een nieuwe beschrijving.

## Huidige repository-status (historisch, 2026-09)

Working tree bevat (nog niet gecommit — commit/push is voor deze taken niet
geautoriseerd):

- verwijderd: `agentstatus/calibrator/` (volledig) en
  `tests/test_calibrator*.py` (5 bestanden), plus de `calibrator`-route uit
  `agentstatus/cli.py` en de bijbehorende calibrator-tests in `tests/test_cli.py`.
- nieuw (sinds de eerste keepalive-history-taak): `agentstatus/keepalive/history.py`,
  `agentstatus/keepalive/observe.py`, `agentstatus/keepalive/render.py`,
  `tests/test_keepalive_history.py`, `docs/calibrator-research.md`.
- volledig herschreven (deze taak, klokgebonden scheduler): `agentstatus/keepalive/core.py`
  (nieuw scheduling-model, zie hieronder), `agentstatus/keepalive/cli.py`
  (CycleRunner-integratie i.p.v. drie onafhankelijke per-agent threads),
  `agentstatus/keepalive/render.py` (ACTION/LAST ACTIVITY-kolommen,
  `--agent`-filtering laat de AGENT-kolom weg), `tests/test_keepalive.py`
  (volledig herschreven rond het nieuwe model).
- gewijzigd: `agentstatus/doctor.py` (interval-check vervangen door
  cycle/stagger-check; eerdere keepalive-history-checks blijven ongewijzigd),
  `tests/test_doctor.py`, `README.md`, `COMMANDS.md`, `AGENTS.md`.

Oorspronkelijke HEAD vóór al deze taken: `e3a2a49` ("Add standalone agent
keepalive and doctor"), branch `main`.

Git-tag `calibrator-research-archive` (annotated, op `e3a2a49`) bevat de
volledige calibrator-implementatie zoals die bestond vóór verwijdering. Zie
`docs/calibrator-research.md` voor wat erin zit, waarom de calibrator is
losgelaten, en hoe de oude code exact via Git is terug te vinden.

## Dashboard

Ongewijzigd door beide keepalive-taken. Zie `README.md` voor het volledige
gebruikers- en renderingcontract. Regressietests
(`tests/test_render.py`, `test_poll.py`, `test_adapters_*.py`, `test_model.py`,
`test_cli.py`) draaien groen; live `./agent-status-tui --once` is op dit
systeem herhaaldelijk bevestigd correct.

## Keepalive — klokgebonden, activity-aware schema (huidig model)

Het eerdere model (vast interval van 3001s sinds de eigen laatste
ping/activiteit per agent, drie onafhankelijke achtergrondthreads) is
**vervangen**. Het huidige, definitieve operationele model:

### Scheduling

- Vaste cycli op iedere hele en halve klokminuut: `HH:00` en `HH:30`
  (`CYCLE_SECONDS = 1800` in `agentstatus/keepalive/core.py`).
- Iedere cyclusgrens wordt **vers** herberekend uit de werkelijke klok
  (`next_boundary(now)`), nooit additief vanaf een vorige grens — een trage
  cyclus laat de volgende grens dus nooit driften.
- Na (her)start wacht de daemon simpelweg op de eerstvolgende `:00`/`:30`.
  Geen catch-up/backfill van gemiste sloten, geen "meteen pingen bij
  restart"-uitzondering: elk slot is een op zichzelf staande, klokgebonden
  beslissing, dus wachten kost nooit meer dan 30 minuten en is nooit
  schadelijk.
- Vaste agentvolgorde: `claude`, `codex` (sinds 2026-11-29 zonder Grok).
  Iedere cyclus bezoekt ze in exact deze volgorde, met een vaste stagger
  van 5 seconden per agent (`AGENT_STAGGER_SECONDS = 5`): claude op
  `HH:00:00`/`HH:30:00`, codex 5s later. Sequentieel, single-threaded binnen de cyclus (geen
  gelijktijdige providerprocessen), maar één agentfout (ping-fail of een
  onverwachte exceptie) blokkeert nooit de volgende agent in dezelfde
  cyclus, en beïnvloedt nooit de eerstvolgende cyclusgrens (die wordt sowieso
  vers herberekend).

### PING of SKIP

Per agent, per slot: `KeepaliveAgent.decide(now, last_activity)`.

- Onbekende activiteit → altijd `PING`.
- Activiteit binnen `ACTIVITY_WINDOW_SECONDS = 1800` (exact één cyclus, dus
  30 minuten) vóór `now` → `SKIP` (geen ping, geen modelturn, geen
  state-write).
- Activiteit ouder dan dat venster (of ogenschijnlijk in de toekomst — een
  klokscheve/rare bron wordt nooit als "recent actief" gelezen) → `PING`.

Dit venster is bewust vast en simpel — geen calibratorachtige adaptieve
logica. Activiteit van de ene agent kan de beslissing van een andere agent
nooit beïnvloeden: elke `KeepaliveAgent` leest uitsluitend de eigen
provider's `detect_activity()`.

`--once` blijft een geforceerde, directe live/diagnostische ping (bypasst de
SKIP-beslissing volledig, zoals voorheen) — dit is bewust ongewijzigd
gebleven t.o.v. het vorige contract.

### Ieder slot wordt opgeslagen

Elke cyclus levert per agent één history-event op, ongeacht `PING` of
`SKIP`. Per event (uitgebreid t.o.v. de vorige revisie):

- `timestamp`, `agent`, `action` (`"ping"`/`"skip"`);
- `last_activity` — de activiteitstijd waarop de beslissing is gebaseerd, of
  `null`;
- `ping_status` (`"ok"`/`"fail"`/`null` bij SKIP), `ping_error`;
- `five_hour`/`weekly` — provider-native quota/reset, ongeacht PING/SKIP
  (zie hieronder), of `null`;
- `observation_status`/`observation_detail` — vaste, niet-geheime tekst.

### Providerobservatie blijft ongewijzigd van aanpak

`agentstatus/keepalive/observe.py` is niet aangepast door deze taak: nog
steeds zelfstandig (geen import van `agentstatus.env`/`adapters`), en wordt
nu bij **ieder** slot aangeroepen (ook bij SKIP) — nooit een extra
modelturn.

### Weergave

Gezamenlijke geschiedenis:

    TIME  AGENT  ACTION  LAST ACTIVITY  PING  5H  RESET  WEEK  RESET

Per-agent (`--agent ...`) laat de AGENT-kolom volledig weg:

    TIME  ACTION  LAST ACTIVITY  PING  5H  RESET  WEEK  RESET

`PING` toont `OK`/`FAILED`/`--` (`--` bij een SKIP — er is dan geen ping
geweest om te beoordelen). Bij een `FAILED`-ping staat de veilige foutreden
op een aparte detailregel eronder, zoals voorheen. Een `SKIP` toont de reële
`LAST ACTIVITY` (of `--` indien onbekend) en desondanks de
providerobservatie waar beschikbaar.

### CLI

```
./agent-status-tui keepalive history [--agent claude|codex] [--state-dir ...]
./agent-status-tui keepalive monitor [--agent ...] [--once] [--refresh-interval N] [--limit N] [--state-dir ...]
./agent-status-tui keepalive --cycle-now
```

`monitor` blijft structureel read-only (AST-getest: verwijst nergens naar
`ClaudeKeepalive`/`CodexKeepalive`/`KeepaliveAgent`, en
importeert nooit `agentstatus.keepalive.providers`).

### `--cycle-now` (nieuw)

Handmatige productiediagnose: exact één normale, activity-aware cyclus,
via `CycleRunner.run_cycle()` — dezelfde route als de echte `:00`/`:30`-
planning, geen tweede schedulerimplementatie. Boundary = het moment waarop
`--cycle-now` gestart wordt (niet de eerstvolgende `:00`/`:30`). Vaste
agentvolgorde en de bestaande 0/5s-stagger blijven exact behouden —
zelfs wanneer een agent SKIP't (het slot zelf wordt nog steeds op tijd
bezocht) en zelfs wanneer een eerdere agent faalt (elke agentfout wordt
per-slot opgevangen, de volgende agent wordt nog steeds op zijn eigen
staggerslot bezocht). Gebruikt dezelfde `on_event`-callback (dus dezelfde
`_record_history`/providerobservatie) als de normale doorlopende cyclus.
Na de ene cyclus sluit het proces af. Wijzigt of raakt de normale
`:00`/`:30`-productieplanning op geen enkele manier aan (geen aanroep naar
`next_boundary()` in dit codepad — structureel getest).

`--once` blijft ongewijzigd: de directe, geforceerde, parallelle
pingdiagnose zonder activity-check.

### Housekeeping (16 dagen) — ongewijzigd

Retentielogica in `agentstatus/keepalive/history.py` is niet aangepast; nog
steeds atomair, 16 dagen, self-healing bij corruptie.

### `LEGACY_INTERVAL_SECONDS` (voorheen `INTERVAL_SECONDS`)

3001 seconden blijft uitsluitend als gedocumenteerde historische constante
in `agentstatus/keepalive/core.py` staan (structureel getest dat niets in
het scheduling-pad er nog naar verwijst). Zie de eerdere revisie van dit
document (git-geschiedenis van `STATUS.md` zelf, indien gewenst) voor de
oorspronkelijke motivatie (`6 * 3001 = 18006s`, 6 keepalive-calls per 5 uur).

### Live validatie (2026-09-20, historisch)

Een reële, activity-aware `run_slot()`-aanroep en daarna meerdere echte
`:00`/`:30`-cycli van de live systemd-service bevestigden destijds het
volledige productiepad end-to-end: systemd → natuurlijke cyclusgrens →
stagger → activity-beslissing (SKIP bij recente activiteit, nul kosten) →
providerobservatie (ook bij SKIP) → persistentie → history/rendering.
De stagger bleek een ondergrens, geen exacte garantie: een echte ping
schuift de volgende slot op (vastgelegd in
`test_stagger_is_a_floor_a_slow_slot_pushes_later_slots_but_never_earlier`).
Die validatie omvatte destijds ook een derde provider die sinds 2026-11-29
verwijderd is.

## Doctor

`agentstatus/doctor.py`'s "Keepalive configuration"-sectie toont nu
`check_cycle_configuration()` (was `check_interval_configuration()`):
valideert `CYCLE_SECONDS == 1800` en `AGENT_STAGGER_SECONDS == 5` rechtstreeks
uit `agentstatus.keepalive.core`, i.p.v. het oude `INTERVAL_SECONDS == 3001`.
De "Keepalive history"-sectie (bestandsvaliditeit/retentie/schrijfbaarheid)
is ongewijzigd t.o.v. de vorige taak.

Live `./agent-status-tui doctor`: alle checks `[OK]`, behalve de drie
Keepalive-history-`[WARN]`s ("no history yet") — verwacht zolang de live
service nog niet herstart is.

## Calibrator (gearchiveerd)

Ongewijzigd t.o.v. de vorige taak: volledig uit het actieve product
verwijderd. Zie `docs/calibrator-research.md`.

## Tests

```
python3 -m unittest discover -s tests
```

384 tests, groen (2026-11-30, na de Z.ai-ping in keepalive;
`tests/test_keepalive_zai.py`: het minimale verzoek naar het coding-endpoint,
fouttekst zonder sleutel, quotum lezen, overslaan zolang een 5h-venster
loopt, observatie, agentvolgorde en `AGENT_STATUS_ZAI=0`; keepalive-tests
draaien achter een vangnet dat de echte sleutel weigert).

365 tests, groen (2026-11-29, na de vorm met één regel voor Z.AI;
`tests/test_adapters_zai.py`: parsing van quota/limit (5h + week,
MCP-entry genegeerd, percentage-only, `CREDIT_LIMIT`), één GET per fetch en
geen model-usage, één regel per agent, throttling, 429-back-off,
`success:false`, onbereikbaar, ontbrekende key, en dat de key nergens in
output, exceptions of logrecords verschijnt).

## Projectregels

Zie `AGENTS.md` voor de volledige, bijgewerkte tekst — met name de
keepalive-structuursectie, die nu het klokgebonden model beschrijft i.p.v.
het oude vaste-interval-model.

## Final review (2026-09-20, ~05:05–05:35)

Volledige diff/status/security/documentatie-review vóór de eerste commit
van dit werk. Twee echte, niet-triviale bevindingen zijn gecorrigeerd
(beide met test/regressiedekking):

- **Timing-bug in `_do_ping()`** (`agentstatus/keepalive/core.py`): de
  `finished`-timestamp werd vóór de aanroep van `provider.ping()` gelezen
  in plaats van erna, waardoor `last_ping_finished_at` (persisted state)
  en het `TIME`-veld van een PING-history-event het moment waarop de ping
  *begon* registreerden, niet waarop hij *eindigde* — tot 120s af (de
  ping-timeout) bij een langzame ping. Beïnvloedde de scheduling zelf niet
  (die is zuiver klokgebonden, leest dit veld nooit terug), maar wel de
  nauwkeurigheid van de gerapporteerde tijd. Gefixt: `_do_ping()` leest de
  klok nu pas na `provider.ping()`. Nieuwe test:
  `test_stagger_is_a_floor_a_slow_slot_pushes_later_slots_but_never_earlier`.
- **Verouderde documentatie/comments** die nog verwezen naar de oude
  `KeepaliveAgent._floor()`/`_wait()`/`.ping()`-methoden en
  `INTERVAL_SECONDS` uit het vóór-klokgebonden model (`observe.py`,
  `doctor.py`, een testcomment) — feitelijk onjuist na
  de scheduler-herschrijving. Gecorrigeerd naar de huidige architectuur;
  geen gedragswijziging.
- README.md/COMMANDS.md preciseerden de stagger als "5 seconden" zonder te
  vermelden dat dit een ondergrens is, geen exacte garantie — nu expliciet
  vermeld, mede op basis van de live-geobserveerde 04:30-cyclus (zie
  hierboven).

Geen andere blockers, regressies, of beveiligingsproblemen gevonden. Zie
FINAL REPORT (buiten dit document) voor het volledige overzicht.

## Open / te bewaken

- Langdurig gedrag van het nieuwe :00/:30-schema over een nog langere
  periode (dagen) blijft de moeite waard om te blijven observeren —
  meerdere reële cycli zijn nu bevestigd correct (zie hierboven), maar dit
  is geen vervanging voor voortgezette normale operationele observatie.
- Z.ai-endpoints zijn ongedocumenteerd: bij een gewijzigde respons
  (ander venstertype, ander envelop-formaat) toont de rij `--`/een fout;
  dan `agentstatus/adapters/zai.py` bijwerken.

## NEXT STEP

Dit werk is klaar om gecommit te worden (zie FINAL REPORT). Na de commit:

1. Blijf de live keepalive-geschiedenis periodiek steekproefsgewijs
   controleren (`./agent-status-tui keepalive history`), met name rond
   agents die daadwerkelijk pingen (niet alleen skippen) om te bevestigen
   dat de timestamp-fix zich ook onder reële trage pings correct gedraagt.
2. Bij twijfel over een toekomstige wijziging: `AGENTS.md` → `STATUS.md` →
   code/tests, zoals gebruikelijk.

## Nieuwe werksessie

`AGENTS.md` → `STATUS.md` → `README.md`/`COMMANDS.md` → code/tests/git-history
voor taakspecifieke details.
