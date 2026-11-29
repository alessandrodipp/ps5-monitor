#!/usr/bin/env python3
"""Monitor di disponibilità per la PS5 Digital Edition 825 GB su playstation.com (it-it).

Solo notifica: non aggiunge al carrello, non acquista, non effettua login.
Una sola richiesta GET per esecuzione, nessun tentativo di aggirare blocchi,
code o CAPTCHA: qualunque risposta inattesa è un errore.

Segnale usato: l'oggetto GameCTA (cache Apollo serializzata nella pagina) associato
allo SKU della console. È il dato che pilota il pulsante d'acquisto visibile
("Non disponibile per l'acquisto" quando type == UNAVAILABLE).
NON vengono usati il JSON-LD schema.org (riporta InStock anche a scorte esaurite)
né il testo descrittivo.

Codici di uscita: 0 = controllo riuscito, 1 = errore di controllo/notifica, 2 = configurazione errata.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

PRODUCT_URL = os.environ.get(
    "PRODUCT_URL", "https://www.playstation.com/it-it/ps5/digital-edition-825-gb/"
)
EXPECTED_SKU = os.environ.get(
    "EXPECTED_SKU", "PSD001-PSDE01916_79-PS5DIGITALKKBAEE-E000623LA"
)
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
NTFY_TOKEN = os.environ.get("NTFY_TOKEN", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
# Una sola notifica silenziosa all'inizio di ogni serie di errori, su tutti i canali.
NOTIFY_ERRORS = (
    os.environ.get("NOTIFY_ERRORS") or os.environ.get("NTFY_NOTIFY_ERRORS") or "false"
).lower() == "true"

# User-Agent onesto: il bot si dichiara come tale, non si finge un browser.
USER_AGENT = "ps5-stock-notifier/1.0 (personal availability check, max 1 req/3min)"
TIMEOUT_S = 30
MAX_BYTES = 10 * 1024 * 1024

AVAILABLE_TYPES = {"ADD_TO_CART", "PREORDER"}
UNAVAILABLE_TYPES = {"UNAVAILABLE"}

# Indizi di pagine di blocco/coda, usati SOLO per rendere più chiaro il messaggio
# d'errore quando il segnale manca (non decidono mai la disponibilità).
BLOCK_MARKERS = {
    "queue-it": "coda virtuale (Queue-it)",
    "captcha": "CAPTCHA",
    "access denied": "accesso negato (probabile blocco anti-bot)",
    "_abck": "challenge anti-bot Akamai",
    "request unsuccessful": "richiesta bloccata",
}


class CheckError(Exception):
    """Segnale mancante/ambiguo o richiesta fallita: mai interpretato come disponibile."""


class ConfigError(Exception):
    pass


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def fetch(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "it-IT,it;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            final = urllib.parse.urlsplit(resp.geturl())
            wanted = urllib.parse.urlsplit(url)
            if (final.netloc, final.path.rstrip("/")) != (wanted.netloc, wanted.path.rstrip("/")):
                raise CheckError(f"redirect inatteso verso {resp.geturl()}")
            if resp.status != 200:
                raise CheckError(f"HTTP {resp.status}")
            ctype = resp.headers.get("Content-Type", "")
            if "text/html" not in ctype:
                raise CheckError(f"Content-Type inatteso: {ctype!r}")
            body = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise CheckError(f"HTTP {e.code} {e.reason}") from None
    except urllib.error.URLError as e:
        raise CheckError(f"richiesta fallita: {e.reason}") from None
    except TimeoutError:
        raise CheckError(f"timeout dopo {TIMEOUT_S}s") from None
    if len(body) > MAX_BYTES:
        raise CheckError("risposta troppo grande")
    return body.decode("utf-8", errors="replace")


def parse_availability(html: str, sku: str = EXPECTED_SKU) -> tuple[str, dict]:
    """Restituisce ("available"|"unavailable", dettagli) oppure solleva CheckError."""
    m = re.search(r'<meta\s+name="skus"\s+content="([^"]*)"', html)
    if not m:
        raise CheckError(_missing_signal_msg(html, "meta 'skus' assente"))
    page_skus = [s.strip() for s in m.group(1).split(",") if s.strip()]
    if sku not in page_skus:
        raise CheckError(f"SKU atteso {sku} non presente nella pagina (trovati: {page_skus})")

    # Il payload RSC contiene JSON con virgolette escapate (\"): normalizziamo.
    normalized = html.replace('\\"', '"')
    ctas = set(re.findall(r'"GameCTA:([A-Z_]+):([A-Z_]+):' + re.escape(sku) + r'"', normalized))
    if not ctas:
        raise CheckError(_missing_signal_msg(html, f"nessun GameCTA per lo SKU {sku}"))

    types = sorted({t for t, _ in ctas})
    details = {"sku": sku, "cta": sorted(f"{t}:{a}" for t, a in ctas)}
    if len(types) > 1:
        raise CheckError(f"segnale ambiguo: tipi CTA discordanti {details['cta']}")
    cta_type = types[0]
    if cta_type in AVAILABLE_TYPES:
        return "available", details
    if cta_type in UNAVAILABLE_TYPES:
        return "unavailable", details
    raise CheckError(f"tipo CTA sconosciuto {cta_type!r} ({details['cta']})")


def _missing_signal_msg(html: str, base: str) -> str:
    low = html.lower()
    hints = [desc for marker, desc in BLOCK_MARKERS.items() if marker in low]
    return f"{base}; possibile {', '.join(hints)}" if hints else base


def load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as e:
        raise ConfigError(f"file di stato illeggibile ({path}): {e}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"file di stato non valido ({path})")
    return data


def save_state(path: str, state: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def notify(title: str, message: str, priority: str, tags: str, click: str | None = None) -> None:
    """Invia a tutti i canali configurati (ntfy e/o Telegram).

    Se anche un solo canale fallisce solleva CheckError: lo stato non viene aggiornato e
    alla prossima esecuzione si ritenta (il canale già riuscito può ricevere un doppione,
    preferibile a una notifica persa).
    """
    errors = []
    if NTFY_TOPIC:
        try:
            send_ntfy(title, message, priority, tags, click)
        except CheckError as e:
            errors.append(str(e))
    if TELEGRAM_BOT_TOKEN:
        try:
            send_telegram(title, message, silent=priority in ("min", "low"))
        except CheckError as e:
            errors.append(str(e))
    if errors:
        raise CheckError("; ".join(errors))


def send_telegram(title: str, message: str, silent: bool = False) -> None:
    payload = json.dumps(
        {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": f"{title}\n\n{message}",
            "disable_notification": silent,
            "link_preview_options": {"is_disabled": True},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # I messaggi d'errore non includono mai l'URL, che contiene il token.
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            body = json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            desc = json.loads(e.read().decode("utf-8")).get("description", "")
        except (ValueError, OSError):
            desc = ""
        raise CheckError(f"invio Telegram fallito: HTTP {e.code} {desc}".strip()) from None
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise CheckError(f"invio Telegram fallito: {type(e).__name__}") from None
    if not body.get("ok"):
        raise CheckError(f"invio Telegram fallito: {body.get('description', 'risposta non ok')}")


def send_ntfy(title: str, message: str, priority: str, tags: str, click: str | None = None) -> None:
    headers = {
        "Title": title,  # solo ASCII: i titoli usati sono fissi
        "Priority": priority,
        "Tags": tags,
    }
    if click:
        headers["Click"] = click
    if NTFY_TOKEN:
        headers["Authorization"] = f"Bearer {NTFY_TOKEN}"
    req = urllib.request.Request(
        f"{NTFY_SERVER}/{NTFY_TOPIC}",
        data=message.encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            if resp.status != 200:
                raise CheckError(f"ntfy ha risposto HTTP {resp.status}")
    except urllib.error.HTTPError as e:
        raise CheckError(f"invio ntfy fallito: HTTP {e.code} {e.reason}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise CheckError(f"invio ntfy fallito: {e}") from None


def check_config() -> None:
    if NTFY_TOPIC and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", NTFY_TOPIC):
        raise ConfigError("NTFY_TOPIC non valido (lettere, numeri, _ e -, max 64)")
    if bool(TELEGRAM_BOT_TOKEN) != bool(TELEGRAM_CHAT_ID):
        raise ConfigError("per Telegram servono sia TELEGRAM_BOT_TOKEN sia TELEGRAM_CHAT_ID")
    if TELEGRAM_BOT_TOKEN and not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", TELEGRAM_BOT_TOKEN):
        raise ConfigError("TELEGRAM_BOT_TOKEN non ha il formato <numero>:<chiave>")
    if not NTFY_TOPIC and not TELEGRAM_BOT_TOKEN:
        raise ConfigError("nessun canale di notifica: imposta NTFY_TOPIC e/o TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID")


def run(state_path: str) -> int:
    check_config()

    prev = load_state(state_path)
    prev_status = prev.get("status")

    try:
        status, details = parse_availability(fetch(PRODUCT_URL))
    except CheckError as e:
        log(f"::error::Controllo fallito: {e}")
        new = dict(prev)
        if not prev.get("error"):
            # Primo errore della serie: registralo (e, se richiesto, notificalo una volta).
            new["error"] = str(e)
            new["error_since"] = now_iso()
            if NOTIFY_ERRORS:
                try:
                    notify("Monitor PS5: errore", f"Controllo fallito: {e}", "low", "warning")
                except CheckError as ne:
                    log(f"::warning::{ne}")
        save_state(state_path, new)
        summary(f"❌ Errore: {e} (ultimo stato noto: {prev_status or 'nessuno'})")
        return 1

    log(f"Stato: {status} {details}")
    if status == "available" and prev_status != "available":
        # Notifica PRIMA di salvare: se ntfy fallisce lo stato resta invariato
        # e la notifica verrà ritentata alla prossima esecuzione.
        try:
            notify(
                "PS5 Digital Edition disponibile!",
                f"La console base (825 GB) risulta acquistabile su playstation.com.\n{PRODUCT_URL}",
                "urgent",
                "rotating_light,video_game",
                click=PRODUCT_URL,
            )
        except CheckError as e:
            log(f"::error::{e}")
            summary(f"❌ Console disponibile ma notifica non inviata: {e}")
            return 1
        log("Notifica di disponibilità inviata.")

    new = {"status": status, "error": None, "error_since": None}
    new["changed_at"] = now_iso() if status != prev_status else prev.get("changed_at")
    save_state(state_path, new)
    summary(f"✅ Stato: **{status}** ({', '.join(details['cta'])})")
    return 0


def log(msg: str) -> None:
    print(msg, flush=True)


def summary(msg: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(msg + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", default=STATE_FILE, help="percorso del file di stato")
    ap.add_argument(
        "--parse-file",
        metavar="HTML",
        help="analizza un file HTML locale e stampa lo stato (nessuna rete, nessuna notifica)",
    )
    args = ap.parse_args()

    if args.parse_file:
        with open(args.parse_file, encoding="utf-8", errors="replace") as f:
            try:
                status, details = parse_availability(f.read())
            except CheckError as e:
                log(f"ERRORE: {e}")
                return 1
        log(f"{status} {details}")
        return 0

    try:
        return run(args.state)
    except ConfigError as e:
        log(f"::error::Configurazione: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
