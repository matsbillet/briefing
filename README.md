# Briefing

Een kleine AI-agent die elke werkdagochtend rond 08:50 (Belgische tijd) een briefing van je GitHub-kanbanbord naar je mail stuurt: wat vandaag prioriteit heeft, waar je mee bezig bent, wat er nog in de backlog staat en hoeveel je al hebt afgewerkt.

## Hoe het werkt

```
GitHub Project (v2) ──GraphQL──▶ groeperen per status ──▶ AI-model ──▶ HTML-mail via Gmail
```

1. **Bord ophalen**: `briefing.py` leest alle items van je GitHub Project via de GraphQL API (met paginering; gearchiveerde items worden genegeerd). De kolommen worden dynamisch uit het veld **Status** gelezen, in dezelfde volgorde als op het bord, dus nieuwe kolommen worden automatisch meegenomen.
2. **Groeperen**: de kolommen worden verdeeld in vier blokken:
   - **Priority**: focus voor vandaag, altijd bovenaan
   - **In Progress**: waar je mee bezig bent
   - **Backlog**: "Todo", plus elke andere kolom en items zonder status
   - **Done**: alleen het aantal wordt doorgegeven, geen titels
3. **Briefing schrijven**: het overzicht gaat naar een AI-model via een OpenAI-compatibele API (bv. Gemini, zie [Een ander AI-model gebruiken](#een-ander-ai-model-gebruiken)). Dat maakt er een korte, vriendelijke Nederlandse ochtendbriefing van, met een motiverende slotzin.
   Lukt de AI-call niet, dan maakt het script zelf een eenvoudig basisoverzicht in dezelfde volgorde. Zo komt de mail altijd aan.
4. **Versturen**: de briefing (Markdown) wordt omgezet naar een nette HTML-mail en via Gmail SMTP naar je eigen adres gestuurd.

Een GitHub Actions-workflow ([.github/workflows/briefing.yml](.github/workflows/briefing.yml)) draait dit elke werkdag rond 08:50 Belgische tijd. Je kunt hem ook handmatig starten.

> **Kolom hernoemd?** Items van onbekende kolommen komen gewoon in de backlog. Wil je dat een hernoemde kolom zijn rol behoudt (bv. "Priority" → "Urgent"), voeg dan de nieuwe naam toe aan `PRIORITY_STATUSES`, `IN_PROGRESS_STATUSES` of `DONE_STATUSES` bovenaan `briefing.py`.

## Projectstructuur

```
briefing.py                     # het hele script
requirements.txt                # requests + markdown
.env.example                    # voorbeeldconfiguratie voor lokaal testen
.github/workflows/briefing.yml  # dagelijkse planning
```

## Setup

### 1. Tokens aanmaken

**PROJECT_TOKEN** (om het privébord te lezen)
GitHub → Settings → Developer settings → Personal access tokens → **Tokens (classic)** → Generate new token:
- scope `read:project`
- scope `repo` als je bord issues/PR's uit **privé**-repo's bevat (anders zie je die titels niet)

Gebruik een *classic* token: de GitHub-documentatie over de Projects-API gaat uit van een classic token met `read:project`, en fine-grained tokens hebben geen permissie voor persoonlijke projecten.

**LLM_API_KEY** (voor het AI-model)
Een API-sleutel voor een OpenAI-compatibel model, bv. een gratis Gemini-sleutel. Zie [Een ander AI-model gebruiken](#een-ander-ai-model-gebruiken).

**Gmail-app-wachtwoord**
Zet 2-stapsverificatie aan op je Google-account en maak een app-wachtwoord aan via <https://myaccount.google.com/apppasswords>.

### 2. Lokaal testen

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env    # en vul je tokens in
python briefing.py --dry-run   # toont de briefing in de terminal, stuurt geen mail
python briefing.py             # maakt de briefing en mailt hem
```

Het script leest `.env` zelf in (geen extra dependency). Variabelen die al in je omgeving staan, gaan voor.

### 3. GitHub Actions instellen

Repo → **Settings → Secrets and variables → Actions → New repository secret**:

| Secret               | Waarde                                         |
| -------------------- | ---------------------------------------------- |
| `PROJECT_TOKEN`      | classic PAT met `read:project` (+ `repo`)      |
| `GMAIL_ADDRESS`      | je Gmail-adres (afzender én ontvanger)          |
| `GMAIL_APP_PASSWORD` | het Gmail-app-wachtwoord                       |

Stel daarnaast `LLM_BASE_URL`, `LLM_MODEL` en `LLM_API_KEY` in voor het AI-model (zie [Een ander AI-model gebruiken](#een-ander-ai-model-gebruiken)). De bordgegevens (`matsbillet`, `user`, `6`) staan rechtstreeks in de workflow. Wil je later een organisatiebord, pas dan `PROJECT_OWNER` en `PROJECT_OWNER_TYPE: org` aan.

Testen: tab **Actions → Ochtendbriefing → Run workflow**.

### Over de planning

GitHub cron draait in UTC, en 08:50 in België is 06:50 UTC in de zomer en 07:50 UTC in de winter. De workflow plant daarom beide tijdstippen. Ze vallen bewust niet op het hele uur: op dat drukke moment laat GitHub geplande runs soms vallen. Een kleine "gate"-job controleert of het zomer- of wintertijd is en laat alleen de juiste run door, de andere wordt overgeslagen. Hou er rekening mee dat GitHub geplande runs soms enkele minuten (bij drukte tot een half uur) later start.

## Een ander AI-model gebruiken

Het script praat met elke OpenAI-compatibele API. Gebruik bijvoorbeeld de **gratis Gemini API** (sleutel via <https://aistudio.google.com/apikey>):

| Waar                    | Naam           | Waarde (Gemini)                                            |
| ----------------------- | -------------- | ---------------------------------------------------------- |
| Actions → **Variables** | `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai`  |
| Actions → **Variables** | `LLM_MODEL`    | `gemini-3.8-flash,gemini-flash-lite-latest`                |
| Actions → **Secrets**   | `LLM_API_KEY`  | je Gemini API-sleutel                                      |

`LLM_MODEL` mag een kommagescheiden lijst zijn: is het eerste model overbelast (bij de gratis versie gebeurt dat soms), dan probeert het script het volgende. Voor OpenAI gebruik je `https://api.openai.com/v1` en `gpt-4o-mini`.

Lokaal zet je dezelfde drie variabelen in `.env`. Code aanpassen is niet nodig.

## Voorbeeldbriefing

> **Onderwerp:** ☀️ Ochtendbriefing – dinsdag 8 december
>
> Goeiemorgen! Klaar voor een nieuwe dag? Hier is je overzicht.
>
> **🎯 Focus voor vandaag**
> - Offerte voor ACME afwerken
> - Bug in het loginformulier oplossen
>
> **🔧 Waar je mee bezig bent**
> - Nieuwe landingspagina
> - Onboarding-mail herschrijven
>
> **📋 Backlog**
> - Blogpost over automatisatie
> - Facturen van november nakijken
> - Dashboard voor klanten
>
> **✅ Afgewerkt**
> Je hebt al 14 taken afgewerkt. Mooi tempo, ga zo door!
>
> Eén stap per keer, en vandaag wordt een goeie dag. 💪
