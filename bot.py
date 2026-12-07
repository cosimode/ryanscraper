"""
RyanScraper: cerca voli Ryanair economici da Bari e Brindisi e li manda su Telegram.

Come funziona, in breve:
1. Per ogni aeroporto di partenza chiede a Ryanair il volo andata+ritorno piu' economico
   verso OGNI destinazione, con una permanenza tra GIORNI_RITORNO_MIN e GIORNI_RITORNO_MAX
   giorni (endpoint roundTripFares). Lo fa per finestre di un mese, cosi' trova piu' date.
2. Cerca anche le sole andate verso l'estero sotto SOGLIA_ANDATA_ESTERO euro.
3. Confronta con la cache: notifica solo i voli nuovi o quelli il cui prezzo e' sceso.

Ogni chiamata prova prima a contattare Ryanair direttamente (gratis) e usa ScraperAPI
solo se Ryanair la blocca: cosi' i crediti si consumano solo quando servono davvero.
"""
import os
import sys
import json
import datetime
import requests

# ---------------------------------------------------------------- configurazione
TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
SCRAPERAPI_KEY = os.environ.get("SCRAPERAPI_KEY")


def env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    return float(raw) if raw else default


BUDGET_ITALIA = env_float("BUDGET_ITALIA", 50.0)          # andata+ritorno in Italia
BUDGET_ESTERO = env_float("BUDGET_ESTERO", 100.0)         # andata+ritorno all'estero
SOGLIA_ANDATA_ESTERO = env_float("SOGLIA_ANDATA_ESTERO", 15.0)  # sola andata all'estero
GIORNI_RITORNO_MIN = env_int("GIORNI_RITORNO_MIN", 3)
GIORNI_RITORNO_MAX = env_int("GIORNI_RITORNO_MAX", 5)
MESI_AVANTI = env_int("MESI_AVANTI", 3)                   # quante finestre di 30 giorni esplorare

AEROPORTI_ITALIANI = {
    "AHO", "AOI", "BDS", "BGY", "BLQ", "BRI", "CAG", "CIA", "CRV",
    "CTA", "CUF", "FCO", "FLR", "GOA", "LMP", "MXP", "NAP", "OLB",
    "PEG", "PMO", "PNL", "PSA", "PSR", "REG", "SUF", "TRN", "TRS",
    "TSF", "VCE", "VRN"
}

TUTTE_LE_ORIGINI = {"BDS": "Brindisi", "BRI": "Bari"}
_filtro = os.environ.get("FILTRO_ORIGINE", "tutte").strip().lower()
ORIGINS = {"brindisi": ["BDS"], "bari": ["BRI"]}.get(_filtro, ["BDS", "BRI"])

CACHE_FILE = "flight_cache.json"
API_BASE = "https://services-api.ryanair.com/farfnd"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "application/json",
    "Accept-Language": "it-IT,it;q=0.9",
}

# Contatori per capire quanto consuma ogni esecuzione
STATS = {"dirette": 0, "scraperapi": 0, "fallite": 0}


# ---------------------------------------------------------------- rete
def get_json(path: str, params: dict):
    """Chiama l'API Ryanair: prima diretta, poi tramite ScraperAPI. Prova v4 e, se non esiste, v3."""
    for version in ("v4", "3"):
        url = f"{API_BASE}/{version}/{path}"

        # 1) Tentativo diretto: non consuma crediti
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=20)
            if r.status_code == 404:
                continue  # questa versione dell'API non esiste: prova la successiva
            if r.ok and r.headers.get("content-type", "").startswith("application/json"):
                STATS["dirette"] += 1
                return r.json()
            if r.status_code == 400:
                # Richiesta sbagliata: passare dal proxy non aiuterebbe e sprecherebbe crediti
                print(f"  Ryanair rifiuta i parametri di {path}: {r.text[:200]}", file=sys.stderr)
                break
            print(f"  diretta bloccata ({r.status_code}) su {path}, provo ScraperAPI")
        except requests.RequestException as e:
            print(f"  diretta fallita su {path}: {e}")

        # 2) Ripiego: ScraperAPI (1 credito per richiesta)
        if not SCRAPERAPI_KEY:
            break
        try:
            full_url = requests.Request("GET", url, params=params).prepare().url
            r = requests.get("https://api.scraperapi.com/",
                             params={"api_key": SCRAPERAPI_KEY, "url": full_url}, timeout=70)
            if r.status_code == 404:
                continue
            r.raise_for_status()
            STATS["scraperapi"] += 1
            return r.json()
        except (requests.RequestException, ValueError) as e:
            print(f"  ScraperAPI fallita su {path}: {e}", file=sys.stderr)
            break

    STATS["fallite"] += 1
    return None


# ---------------------------------------------------------------- lettura dei voli
def parse_leg(leg: dict) -> dict:
    """Estrae da una tratta (andata o ritorno) i dati che ci servono."""
    airport_from = leg.get("departureAirport", {})
    airport_to = leg.get("arrivalAirport", {})
    when = leg.get("departureDate", "")
    return {
        "price": float(leg.get("price", {}).get("value", float("inf"))),
        "from_code": airport_from.get("iataCode", "N/D"),
        "dest_code": airport_to.get("iataCode", "N/D"),
        "dest_name": airport_to.get("name") or airport_to.get("city", {}).get("name") or airport_to.get("iataCode", "N/D"),
        "date": when[:10],
        "time": when[11:16],
    }


def windows(today: datetime.date):
    """Finestre di 30 giorni a partire da domani: piu' finestre = piu' date trovate per destinazione."""
    start = today + datetime.timedelta(days=1)
    for i in range(MESI_AVANTI):
        a = start + datetime.timedelta(days=30 * i)
        yield a, a + datetime.timedelta(days=29)


def search_roundtrips(origin: str, today: datetime.date) -> list:
    """Andata+ritorno piu' economico per ogni destinazione, finestra per finestra."""
    trips = {}
    for w_from, w_to in windows(today):
        data = get_json("roundTripFares", {
            "departureAirportIataCode": origin,
            "outboundDepartureDateFrom": w_from.isoformat(),
            "outboundDepartureDateTo": w_to.isoformat(),
            "inboundDepartureDateFrom": (w_from + datetime.timedelta(days=GIORNI_RITORNO_MIN)).isoformat(),
            "inboundDepartureDateTo": (w_to + datetime.timedelta(days=GIORNI_RITORNO_MAX)).isoformat(),
            "durationFrom": GIORNI_RITORNO_MIN,
            "durationTo": GIORNI_RITORNO_MAX,
            "priceValueTo": int(BUDGET_ESTERO) + 1,
            "market": "it-it", "language": "it", "currency": "EUR",
            "adultPaxCount": 1,  # niente limit/offset: questo endpoint li rifiuta ("Invalid limit")
        })
        fares = (data or {}).get("fares", [])
        tenuti = 0
        for fare in fares:
            out, back = parse_leg(fare.get("outbound", {})), parse_leg(fare.get("inbound", {}))
            if not out["date"] or not back["date"]:
                continue
            giorni = (datetime.date.fromisoformat(back["date"]) - datetime.date.fromisoformat(out["date"])).days
            if not GIORNI_RITORNO_MIN <= giorni <= GIORNI_RITORNO_MAX:
                continue  # l'API a volte ignora la durata: la ricontrolliamo noi
            total = round(out["price"] + back["price"], 2)
            is_italia = out["dest_code"] in AEROPORTI_ITALIANI
            if total > (BUDGET_ITALIA if is_italia else BUDGET_ESTERO):
                continue
            key = f"{origin}_{out['dest_code']}_{out['date']}_{back['date']}"
            trips[key] = {"key": key, "origin": origin, "out": out, "back": back,
                          "total": total, "is_italia": is_italia}
            tenuti += 1
        print(f"  {origin} {w_from:%d/%m}-{w_to:%d/%m}: {len(fares)} destinazioni, {tenuti} sotto budget")
    return list(trips.values())


def search_oneway_abroad(origin: str, today: datetime.date, skip_dest: set) -> list:
    """Sole andate all'estero sotto soglia, per le destinazioni senza un a/r gia' trovato."""
    w_from = today + datetime.timedelta(days=1)
    w_to = today + datetime.timedelta(days=30 * MESI_AVANTI)
    data = get_json("oneWayFares", {
        "departureAirportIataCode": origin,
        "outboundDepartureDateFrom": w_from.isoformat(),
        "outboundDepartureDateTo": w_to.isoformat(),
        "priceValueTo": int(SOGLIA_ANDATA_ESTERO) + 1,
        "market": "it-it", "language": "it", "currency": "EUR",
        "limit": 100, "offset": 0,
    })
    found = []
    for fare in (data or {}).get("fares", []):
        out = parse_leg(fare.get("outbound", {}))
        if out["dest_code"] in AEROPORTI_ITALIANI or out["dest_code"] in skip_dest:
            continue
        if out["price"] <= SOGLIA_ANDATA_ESTERO:
            found.append({"key": f"ONEWAY_{origin}_{out['dest_code']}_{out['date']}",
                          "origin": origin, "out": out, "total": out["price"]})
    print(f"  {origin} solo andata estero: {len(found)} sotto {SOGLIA_ANDATA_ESTERO:g}€")
    return found


# ---------------------------------------------------------------- cache
def load_cache() -> dict:
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_cache(cache: dict):
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(cache.items())), f, indent=4, ensure_ascii=False)


def prune_cache(cache: dict, today: datetime.date) -> dict:
    """Toglie i voli gia' partiti."""
    alive = {}
    for key, price in cache.items():
        parts = key.split("_")
        date_str = parts[3] if parts[0] == "ONEWAY" else parts[2]
        try:
            if datetime.date.fromisoformat(date_str) >= today:
                alive[key] = price
        except ValueError:
            pass
    return alive


def select_new(flights: list, cache: dict) -> list:
    """Tiene solo i voli nuovi o scesi di prezzo e aggiorna la cache."""
    out = []
    for f in flights:
        old = cache.get(f["key"])
        if old is None or f["total"] < old:
            f["old"] = old
            out.append(f)
        cache[f["key"]] = f["total"]
    return out


# ---------------------------------------------------------------- telegram
def send_telegram_message(text: str):
    if not TOKEN or not CHAT_ID:
        print("Telegram non configurato: stampo il messaggio.\n" + text)
        return
    try:
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage", timeout=10, json={
            "chat_id": CHAT_ID, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True})
        r.raise_for_status()
    except requests.RequestException as e:
        print(f"Errore invio Telegram: {e}", file=sys.stderr)


def send_in_blocks(header: str, lines: list):
    """Telegram accetta al massimo 4096 caratteri per messaggio: spezza se serve."""
    block = header
    for line in lines:
        if len(block) + len(line) > 4000:
            send_telegram_message(block)
            block = ""
        block += line
    if block:
        send_telegram_message(block)


def fmt_date(d: str) -> str:
    return datetime.date.fromisoformat(d).strftime("%d/%m")


def booking_link(origin: str, dest: str, date_out: str, date_in: str = None) -> str:
    link = (f"https://www.ryanair.com/it/it/trip/flights/select?adults=1&teens=0&children=0&infants=0"
            f"&dateOut={date_out}&isConnectedFlight=false&discount=0&promoCode="
            f"&originIata={origin}&destinationIata={dest}")
    return link + (f"&dateIn={date_in}&isReturn=true" if date_in else "&isReturn=false")


def notify_roundtrips(trips: list):
    if not trips:
        return
    origini = " e ".join(TUTTE_LE_ORIGINI[o] for o in ORIGINS)
    header = (f"✈️ <b>{len(trips)} VOLI ANDATA E RITORNO</b>\n"
              f"Da {origini}, {GIORNI_RITORNO_MIN}-{GIORNI_RITORNO_MAX} giorni di permanenza\n"
              f"<i>Budget: fino a {BUDGET_ITALIA:g}€ in Italia, {BUDGET_ESTERO:g}€ all'estero</i>\n\n")
    lines = []
    for t in trips:
        o, b = t["out"], t["back"]
        tag = "🚨 calato" if t["old"] is not None else "🆕"
        was = f" (era {t['old']}€)" if t["old"] is not None else ""
        lines.append(
            f"{tag} {'🇮🇹' if t['is_italia'] else '🌍'} <b>{t['origin']} → {o['dest_name']} ({o['dest_code']})</b>\n"
            f"🛫 {fmt_date(o['date'])} ore {o['time']} — {o['price']:g}€\n"
            f"🛬 {fmt_date(b['date'])} ore {b['time']} — {b['price']:g}€\n"
            f"💰 <b>Totale {t['total']:g}€</b>{was}\n"
            f"👉 <a href='{booking_link(t['origin'], o['dest_code'], o['date'], b['date'])}'>Prenota su Ryanair</a>\n\n")
    send_in_blocks(header, lines)


def notify_oneways(flights: list):
    if not flights:
        return
    header = (f"🔥 <b>SOLO ANDATA ALL'ESTERO SOTTO {SOGLIA_ANDATA_ESTERO:g}€</b>\n"
              f"{len(flights)} voli senza un ritorno nel budget\n\n")
    lines = []
    for f in flights:
        o = f["out"]
        was = f" (era {f['old']}€)" if f["old"] is not None else ""
        lines.append(
            f"{'🚨' if f['old'] is not None else '🔥'} 🌍 <b>{f['origin']} → {o['dest_name']} ({o['dest_code']})</b>\n"
            f"🛫 {fmt_date(o['date'])} ore {o['time']}\n"
            f"💰 <b>{o['price']:g}€</b>{was}\n"
            f"👉 <a href='{booking_link(f['origin'], o['dest_code'], o['date'])}'>Prenota su Ryanair</a>\n\n")
    send_in_blocks(header, lines)


# ---------------------------------------------------------------- main
def main():
    today = datetime.date.today()
    print(f"Ricerca da {', '.join(ORIGINS)} per {MESI_AVANTI} mesi, permanenza {GIORNI_RITORNO_MIN}-{GIORNI_RITORNO_MAX} giorni")

    cache = prune_cache(load_cache(), today)
    all_trips, all_oneways = [], []

    for origin in ORIGINS:
        trips = search_roundtrips(origin, today)
        all_trips += trips
        all_oneways += search_oneway_abroad(origin, today, {t["out"]["dest_code"] for t in trips})

    new_trips = sorted(select_new(all_trips, cache), key=lambda t: t["total"])
    new_oneways = sorted(select_new(all_oneways, cache), key=lambda f: f["total"])

    notify_roundtrips(new_trips)
    notify_oneways(new_oneways)
    save_cache(cache)

    chiamate = STATS["dirette"] + STATS["scraperapi"]
    print(f"Fatto: {len(all_trips)} a/r e {len(all_oneways)} solo andata nel budget, "
          f"{len(new_trips) + len(new_oneways)} notificati.")
    print(f"Chiamate: {STATS['dirette']} dirette (gratis), {STATS['scraperapi']} via ScraperAPI, {STATS['fallite']} fallite.")

    # Se non e' andata a buon fine nessuna chiamata, qualcosa non va: meglio saperlo
    if chiamate == 0 and STATS["fallite"] > 0:
        send_telegram_message(
            "⚠️ <b>RyanScraper non riesce a leggere i voli</b>\n"
            f"Tutte le {STATS['fallite']} richieste sono fallite: Ryanair blocca le chiamate dirette "
            "e ScraperAPI non risponde (crediti finiti?). Controlla il log su GitHub Actions.")
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # qualsiasi errore imprevisto arriva anche su Telegram
        print(f"Errore critico: {e}", file=sys.stderr)
        send_telegram_message(f"⚠️ <b>ERRORE CRITICO</b>\n<code>{e}</code>")
        raise
