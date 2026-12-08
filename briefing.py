#!/usr/bin/env python3
"""Briefing: stuurt elke ochtend een AI-briefing van je GitHub-kanbanbord naar je mail.

Flow: GitHub Project (v2) ophalen via GraphQL -> groeperen per status ->
AI laat er een Nederlandse ochtendbriefing van maken -> versturen als HTML-mail.

Gebruik:
    python briefing.py            # briefing maken en mailen
    python briefing.py --dry-run  # briefing alleen in de terminal tonen
"""

from __future__ import annotations

import argparse
import os
import re
import smtplib
import sys
from datetime import date
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import markdown
import requests

# --- Instellingen -----------------------------------------------------------

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
DEFAULT_LLM_BASE_URL = "https://models.github.ai/inference"  # OpenAI-compatibel
DEFAULT_LLM_MODEL = "openai/gpt-4o-mini"

STATUS_FIELD = "Status"
NO_STATUS = "Geen status"

# Rol van elke kolom in de briefing (hoofdletterongevoelig). Kolommen die hier
# niet staan (bv. "Todo" of een nieuwe kolom) komen automatisch in de backlog.
# Hernoem je een van deze kolommen, voeg dan de nieuwe naam hier toe.
PRIORITY_STATUSES = {"priority"}
IN_PROGRESS_STATUSES = {"in progress"}
DONE_STATUSES = {"done"}

GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 465

DAGEN = ["maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag"]
MAANDEN = ["januari", "februari", "maart", "april", "mei", "juni", "juli",
           "augustus", "september", "oktober", "november", "december"]


# --- Hulpfuncties -----------------------------------------------------------

def load_dotenv(path: Path = Path(__file__).with_name(".env")) -> None:
    """Minimale .env-lader (geen extra dependency). Bestaande env-variabelen winnen."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.removeprefix("export ").strip()
        os.environ.setdefault(key, value.strip().strip("'\""))


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        sys.exit(f"Fout: omgevingsvariabele {name} ontbreekt (zie .env.example).")
    return value


def warn(message: str) -> None:
    # In GitHub Actions verschijnt dit als waarschuwing in de run-samenvatting.
    prefix = "::warning::" if os.getenv("GITHUB_ACTIONS") else "Waarschuwing: "
    print(prefix + message, file=sys.stderr)


def dutch_date(d: date) -> str:
    return f"{DAGEN[d.weekday()]} {d.day} {MAANDEN[d.month - 1]}"


# --- 1. Bord ophalen --------------------------------------------------------

PROJECT_QUERY = """
query($owner: String!, $number: Int!, $statusField: String!, $cursor: String) {
  owner: %s(login: $owner) {
    projectV2(number: $number) {
      title
      url
      field(name: $statusField) {
        ... on ProjectV2SingleSelectField { options { name } }
      }
      items(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          isArchived
          status: fieldValueByName(name: $statusField) {
            ... on ProjectV2ItemFieldSingleSelectValue { name }
          }
          content {
            __typename
            ... on DraftIssue { title }
            ... on Issue { title url number repository { nameWithOwner } }
            ... on PullRequest { title url number repository { nameWithOwner } }
          }
        }
      }
    }
  }
}
"""


def fetch_board(token: str, owner: str, owner_type: str, number: int) -> dict:
    """Haalt het project op en geeft {title, url, columns: {status: [items]}} terug.

    De kolommen staan in dezelfde volgorde als op het bord; de statussen worden
    dynamisch uit het veld "Status" gelezen.
    """
    owner_field = {"user": "user", "org": "organization"}.get(owner_type)
    if not owner_field:
        sys.exit("Fout: PROJECT_OWNER_TYPE moet 'user' of 'org' zijn.")

    query = PROJECT_QUERY % owner_field
    headers = {"Authorization": f"Bearer {token}"}
    variables = {"owner": owner, "number": number, "statusField": STATUS_FIELD, "cursor": None}

    project = None
    items: list[dict] = []
    while True:
        resp = requests.post(GITHUB_GRAPHQL_URL, json={"query": query, "variables": variables},
                             headers=headers, timeout=30)
        if resp.status_code == 401:
            sys.exit("Fout: PROJECT_TOKEN is ongeldig of verlopen.")
        resp.raise_for_status()
        payload = resp.json()
        project = ((payload.get("data") or {}).get("owner") or {}).get("projectV2")
        if project is None:
            errors = "; ".join(e.get("message", "") for e in payload.get("errors", []))
            sys.exit(
                f"Fout: project {owner}/{number} niet gevonden ({errors or 'geen details'}).\n"
                "Controleer PROJECT_OWNER, PROJECT_OWNER_TYPE, PROJECT_NUMBER en of "
                "PROJECT_TOKEN de scope 'read:project' heeft."
            )
        page = project["items"]
        items.extend(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        variables["cursor"] = page["pageInfo"]["endCursor"]

    # Kolommen in bordvolgorde, ook als ze (nog) leeg zijn.
    options = (project.get("field") or {}).get("options") or []
    columns: dict[str, list[dict]] = {opt["name"]: [] for opt in options}

    for node in items:
        if node.get("isArchived"):
            continue
        status = (node.get("status") or {}).get("name") or NO_STATUS
        columns.setdefault(status, []).append(parse_item(node.get("content")))

    return {"title": project["title"], "url": project["url"], "columns": columns}


def parse_item(content: dict | None) -> dict:
    if not content:  # bv. issue in een repo waar de token geen toegang toe heeft
        return {"title": "(item zonder toegang)", "url": None, "ref": None}
    ref = None
    if content.get("repository"):
        ref = f"{content['repository']['nameWithOwner']}#{content['number']}"
    return {"title": content.get("title") or "(zonder titel)", "url": content.get("url"), "ref": ref}


# --- 2. Groeperen in de volgorde van de briefing ----------------------------

def arrange(columns: dict[str, list[dict]]) -> dict:
    """Verdeelt de kolommen over de vier blokken van de briefing."""
    sections = {"priority": [], "in_progress": [], "backlog": [], "done": []}
    for status, items in columns.items():
        key = status.casefold()
        if key in PRIORITY_STATUSES:
            sections["priority"].append((status, items))
        elif key in IN_PROGRESS_STATUSES:
            sections["in_progress"].append((status, items))
        elif key in DONE_STATUSES:
            sections["done"].append((status, items))
        else:
            sections["backlog"].append((status, items))
    return sections


def format_item(item: dict) -> str:
    title = f"[{item['title']}]({item['url']})" if item["url"] else item["title"]
    return f"- {title} ({item['ref']})" if item["ref"] else f"- {title}"


def tasks_overview(sections: dict) -> str:
    """Tekstoverzicht van het bord dat we aan het AI-model geven."""
    labels = {
        "priority": "PRIORITY (focus voor vandaag)",
        "in_progress": "IN PROGRESS (waar ik mee bezig ben)",
        "backlog": "BACKLOG",
    }
    lines = []
    for key, label in labels.items():
        lines.append(f"### {label}")
        columns = sections[key]
        if not any(items for _, items in columns):
            lines.append("(geen taken)")
        for status, items in columns:
            if not items:
                continue
            lines.append(f"Kolom '{status}' ({len(items)}):")
            lines.extend(format_item(item) for item in items)
        lines.append("")
    done = sum(len(items) for _, items in sections["done"])
    lines.append(f"### DONE\nAantal afgewerkte taken: {done}")
    return "\n".join(lines)


# --- 3. AI-briefing ---------------------------------------------------------

SYSTEM_PROMPT = """Je bent een vriendelijke persoonlijke assistent die elke ochtend een korte briefing schrijft over het kanbanbord van de gebruiker.

Schrijf in het Nederlands, spreek de lezer aan met "je", en gebruik Markdown met exact deze opbouw:
1. Eén korte, warme begroeting (één zin).
2. "## 🎯 Focus voor vandaag": de PRIORITY-taken als opsomming. Zijn er geen, zeg dat kort en stel voor om iets uit de backlog te kiezen.
3. "## 🔧 Waar je mee bezig bent": de IN PROGRESS-taken als opsomming.
4. "## 📋 Backlog": de BACKLOG-taken, kort opgesomd (enkel de titels, geen uitleg).
5. "## ✅ Afgewerkt": som de afgewerkte taken NIET op; noem enkel het aantal in één zin als kleine motivatie.
6. Sluit af met één korte motiverende zin.

Regels:
- Gebruik alleen taken uit de lijst; verzin niets.
- Behoud de Markdown-links naar de taken zoals ze in de lijst staan.
- Houd het kort, luchtig en scanbaar. Geen codeblokken."""


def generate_briefing(overview: str, today: date) -> str:
    """Vraagt de briefing aan het AI-model.

    LLM_MODEL mag een kommagescheiden lijst zijn (bv. "model-a,model-b"): is het
    eerste model overbelast of onbereikbaar, dan wordt het volgende geprobeerd.
    """
    base_url = os.getenv("LLM_BASE_URL") or DEFAULT_LLM_BASE_URL
    models = [m.strip() for m in (os.getenv("LLM_MODEL") or DEFAULT_LLM_MODEL).split(",") if m.strip()]
    api_key = os.getenv("LLM_API_KEY") or os.getenv("GITHUB_TOKEN")
    if not api_key:
        raise RuntimeError("geen GITHUB_TOKEN (of LLM_API_KEY) ingesteld")

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Vandaag is het {dutch_date(today)}.\n\n{overview}"},
    ]
    errors = []
    for model in models:
        try:
            return chat_completion(base_url, api_key, model, messages)
        except (requests.RequestException, RuntimeError) as exc:
            errors.append(f"{model}: {exc}")
    raise RuntimeError(" | ".join(errors))


def chat_completion(base_url: str, api_key: str, model: str, messages: list[dict]) -> str:
    resp = requests.post(
        f"{base_url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"model": model, "temperature": 0.7, "messages": messages},
        timeout=60,
    )
    if not resp.ok:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
    try:
        text = resp.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise RuntimeError(f"onverwacht antwoord: {resp.text[:300]!r}") from None
    if not text or not text.strip():
        raise RuntimeError("leeg antwoord van het model")
    # Sommige modellen verpakken hun antwoord toch in een codeblok.
    return re.sub(r"^```(?:markdown)?\s*|\s*```$", "", text.strip())


def fallback_briefing(sections: dict, today: date) -> str:
    """Eenvoudige briefing zonder AI, zodat de mail altijd vertrekt."""
    def block(key: str, empty: str) -> list[str]:
        items = [item for _, column in sections[key] for item in column]
        return [format_item(i) for i in items] or [empty]

    done = sum(len(items) for _, items in sections["done"])
    return "\n".join([
        f"Goeiemorgen! Hier is je overzicht voor {dutch_date(today)}.",
        "", "## 🎯 Focus voor vandaag", *block("priority", "Geen prioriteiten: kies iets uit de backlog."),
        "", "## 🔧 Waar je mee bezig bent", *block("in_progress", "Niets in uitvoering."),
        "", "## 📋 Backlog", *block("backlog", "De backlog is leeg."),
        "", "## ✅ Afgewerkt", f"Je hebt al {done} taken afgewerkt. Goed bezig!",
        "", "Maak er een sterke dag van! 💪",
        "", "_(De AI-samenvatting was niet beschikbaar, dit is het basisoverzicht.)_",
    ])


# --- 4. Mail ----------------------------------------------------------------

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="nl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  h2 { font-size: 17px; margin: 24px 0 8px; color: #1f2328; }
  ul { padding-left: 20px; margin: 0; }
  li { margin: 4px 0; }
  a { color: #0969da; text-decoration: none; }
  p { margin: 10px 0; }
</style>
</head>
<body style="margin:0;padding:0;background:#f4f5f7;">
  <div style="max-width:600px;margin:0 auto;padding:24px 16px;">
    <div style="background:#ffffff;border-radius:12px;padding:28px 32px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;font-size:15px;line-height:1.55;color:#1f2328;">
      <div style="font-size:13px;color:#656d76;text-transform:uppercase;letter-spacing:.5px;">Ochtendbriefing · {{date}}</div>
      {{content}}
    </div>
    <div style="text-align:center;font-family:Arial,sans-serif;font-size:12px;color:#8c959f;margin-top:16px;">
      Bekijk je bord: <a href="{{board_url}}">{{board_title}}</a>
    </div>
  </div>
</body>
</html>"""


def render_html(briefing_md: str, today: date, board: dict) -> str:
    # Markdown wil een lege regel vóór een lijst; modellen vergeten die soms.
    briefing_md = re.sub(r"(?m)^(?![-*] )(\S.*)\n(?=[-*] )", r"\1\n\n", briefing_md)
    content = markdown.markdown(briefing_md)
    return (HTML_TEMPLATE
            .replace("{{date}}", dutch_date(today).capitalize())
            .replace("{{board_url}}", board["url"])
            .replace("{{board_title}}", board["title"])
            .replace("{{content}}", content))


def send_mail(subject: str, text: str, html: str) -> None:
    address = require_env("GMAIL_ADDRESS")
    password = require_env("GMAIL_APP_PASSWORD").replace(" ", "")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"Briefing <{address}>"
    msg["To"] = address
    msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))

    with smtplib.SMTP_SSL(GMAIL_SMTP_HOST, GMAIL_SMTP_PORT, timeout=30) as smtp:
        smtp.login(address, password)
        smtp.send_message(msg)


# --- Main -------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Ochtendbriefing van je GitHub-kanbanbord.")
    parser.add_argument("--dry-run", action="store_true",
                        help="toon de briefing in de terminal zonder mail te sturen")
    args = parser.parse_args()

    # Windows-terminals gebruiken soms geen UTF-8; voorkom crashes op emoji.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    load_dotenv()
    number = require_env("PROJECT_NUMBER")
    if not number.isdigit():
        sys.exit("Fout: PROJECT_NUMBER moet een getal zijn.")

    board = fetch_board(
        token=require_env("PROJECT_TOKEN"),
        owner=require_env("PROJECT_OWNER"),
        owner_type=(os.getenv("PROJECT_OWNER_TYPE") or "user").strip().lower(),
        number=int(number),
    )
    sections = arrange(board["columns"])
    today = date.today()

    try:
        briefing = generate_briefing(tasks_overview(sections), today)
    except (requests.RequestException, RuntimeError) as exc:
        warn(f"AI-briefing mislukt ({exc}); basisoverzicht wordt gebruikt.")
        briefing = fallback_briefing(sections, today)

    subject = f"☀️ Ochtendbriefing – {dutch_date(today)}"
    if args.dry_run:
        print(f"{subject}\n{'=' * 40}\n{briefing}\n\n(dry-run: geen mail verstuurd)")
        return

    send_mail(subject, briefing, render_html(briefing, today, board))
    print(f"Briefing verstuurd naar {os.environ['GMAIL_ADDRESS']}.")


if __name__ == "__main__":
    main()
