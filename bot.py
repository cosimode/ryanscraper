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
import html
import re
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
TELEGRAM_OK = True  # diventa False se un invio fallisce: in quel caso non aggiorniamo la cache


def send_telegram_message(text: str):
    global TELEGRAM_OK
    if not TOKEN or not CHAT_ID:
        print("Telegram non configurato: stampo il messaggio.\n" + text)
        return
    try:
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage", timeout=10, json={
            "chat_id": CHAT_ID, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True})
    except requests.RequestException as e:
        print(f"Errore invio Telegram: {e}", file=sys.stderr)
        TELEGRAM_OK = False
        return
    if r.ok:
        return
    descr = r.text[:300]
    if r.status_code == 400 and ("too long" in descr.lower() or "entities" in descr.lower()) and text.count("\n") > 1:
        # Messaggio troppo lungo o con troppi link: lo divido a meta' sulle righe e riprovo
        righe = text.split("\n")
        send_telegram_message("\n".join(righe[:len(righe) // 2]))
        send_telegram_message("\n".join(righe[len(righe) // 2:]))
        return
    print(f"Errore invio Telegram {r.status_code}: {descr}", file=sys.stderr)
    TELEGRAM_OK = False


def visible_len(text: str) -> int:
    """Telegram conta il limite di 4096 caratteri sul testo visibile, senza tag e link."""
    return len(html.unescape(re.sub(r"<[^>]+>", "", text)))


def entities(text: str) -> int:
    """Quanti elementi formattati (grassetti, corsivi, link) contiene il testo."""
    return len(re.findall(r"<(?:b|i|a)[ >]", text))


def links_len(text: str) -> int:
    """Lunghezza totale dei link: Telegram rifiuta i messaggi che la superano (ENTITIES_TOO_LONG)."""
    return sum(len(html.unescape(u)) for u in re.findall(r"href='([^']*)'", text))


def send_in_blocks(header: str, lines: list):
    """Spezza in piu' messaggi se si superano i caratteri o i link che Telegram accetta per messaggio."""
    block = header
    for line in lines:
        if (visible_len(block) + visible_len(line) > 3900 or entities(block) + entities(line) > 80
                or links_len(block) + links_len(line) > 2500):
            send_telegram_message(block)
            block = ""
        block += line
    if block:
        send_telegram_message(block)


GIORNI = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]
MESI = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"]


def euro(x: float) -> str:
    """34 -> '34 €', 35.95 -> '35,95 €'"""
    return (f"{x:.0f}" if float(x).is_integer() else f"{x:.2f}".replace(".", ",")) + " €"


def giorno(d: str, con_mese: bool = True) -> str:
    """'2027-01-15' -> 'ven 15 gen'"""
    dt = datetime.date.fromisoformat(d)
    return f"{GIORNI[dt.weekday()]} {dt.day}" + (f" {MESI[dt.month - 1]}" if con_mese else "")


def periodo(d1: str, d2: str) -> str:
    """'ven 1 → mar 5 gen', oppure 'sab 31 gen → gio 5 feb' se cambia mese"""
    stesso_mese = d1[:7] == d2[:7]
    return f"{giorno(d1, not stesso_mese)} → {giorno(d2)}"


def booking_link(origin: str, dest: str, date_out: str, date_in: str = None) -> str:
    # Versione corta (provata): Ryanair completa da solo gli altri parametri
    link = (f"https://www.ryanair.com/it/it/trip/flights/select?adults=1&dateOut={date_out}"
            f"&originIata={origin}&destinationIata={dest}")
    link += f"&dateIn={date_in}&isReturn=true" if date_in else "&isReturn=false"
    return html.escape(link, quote=True)  # nell'HTML di Telegram le & dei link vanno scritte &amp;


def nome(dest_name: str) -> str:
    """'Roma (Fiumicino)' -> 'Roma Fiumicino', ripulito per l'HTML di Telegram"""
    return html.escape(" ".join(dest_name.replace("(", " ").replace(")", " ").split()))


def blocchi_destinazione(trips: list) -> list:
    """Raggruppa per destinazione e partenza: un titolo e una riga per ogni volo, la data fa da link."""
    gruppi = {}
    for t in trips:
        gruppi.setdefault((t["out"]["dest_code"], t["origin"]), []).append(t)
    out = []
    for (dest, origin), voli in sorted(gruppi.items(), key=lambda g: min(v["total"] for v in g[1])):
        voli.sort(key=lambda v: v["total"])
        righe = [f"<b>{nome(voli[0]['out']['dest_name'])}</b> {dest}, da {TUTTE_LE_ORIGINI[origin]}"]
        for v in voli:
            link = booking_link(origin, dest, v["out"]["date"], v["back"]["date"])
            calato = f"  · <i>calato da {euro(v['old'])}</i>" if v["old"] is not None else ""
            righe.append(f"   {euro(v['total'])}  <a href='{link}'>{periodo(v['out']['date'], v['back']['date'])}</a>{calato}")
        out.append("\n".join(righe) + "\n")
    return out


def notify(trips: list, oneways: list):
    """Un solo messaggio con tutte le novita': prima l'Italia, poi l'estero, poi le sole andate."""
    if not trips and not oneways:
        return
    tutti = trips + oneways
    calati = sum(1 for f in tutti if f["old"] is not None)
    nuovi = len(tutti) - calati
    origini = " e ".join(TUTTE_LE_ORIGINI[o] for o in ORIGINS)
    conteggio = ", ".join(x for x in (
        f"{nuovi} {'nuovo' if nuovi == 1 else 'nuovi'}" if nuovi else "",
        f"{calati} {'sceso' if calati == 1 else 'scesi'} di prezzo" if calati else "") if x)
    header = (f"✈️ <b>{len(tutti)} {'volo' if len(tutti) == 1 else 'voli'} da {origini}</b>\n"
              f"{conteggio} · andata e ritorno in "
              f"{GIORNI_RITORNO_MIN}-{GIORNI_RITORNO_MAX} giorni, fino a {euro(BUDGET_ITALIA)} in Italia "
              f"e {euro(BUDGET_ESTERO)} all'estero. Tocca le date per prenotare.\n\n")
    parti = []
    italia = [t for t in trips if t["is_italia"]]
    estero = [t for t in trips if not t["is_italia"]]
    if italia:
        parti += ["<b>ITALIA</b>\n"] + blocchi_destinazione(italia) + ["\n"]
    if estero:
        parti += ["<b>ESTERO</b>\n"] + blocchi_destinazione(estero) + ["\n"]
    if oneways:
        parti.append(f"<b>SOLO ANDATA SOTTO {euro(SOGLIA_ANDATA_ESTERO)}</b>\n")
        for f in sorted(oneways, key=lambda f: (f["total"], f["out"]["date"])):
            o = f["out"]
            calato = f"  · <i>calato da {euro(f['old'])}</i>" if f["old"] is not None else ""
            parti.append(f"<b>{nome(o['dest_name'])}</b> {o['dest_code']}, da {TUTTE_LE_ORIGINI[f['origin']]}\n"
                         f"   {euro(o['price'])}  <a href='{booking_link(f['origin'], o['dest_code'], o['date'])}'>{giorno(o['date'])}</a>{calato}\n")
    send_in_blocks(header, parti)


# ---------------------------------------------------------------- main
def main():
    today = datetime.date.today()
    print(f"Ricerca da {', '.join(ORIGINS)} per {MESI_AVANTI} mesi, permanenza {GIORNI_RITORNO_MIN}-{GIORNI_RITORNO_MAX} giorni")

    cache = prune_cache(load_cache(), today)
    cache_prima = dict(cache)
    all_trips, all_oneways = [], []

    for origin in ORIGINS:
        trips = search_roundtrips(origin, today)
        all_trips += trips
        all_oneways += search_oneway_abroad(origin, today, {t["out"]["dest_code"] for t in trips})

    new_trips = sorted(select_new(all_trips, cache), key=lambda t: t["total"])
    new_oneways = sorted(select_new(all_oneways, cache), key=lambda f: f["total"])

    notify(new_trips, new_oneways)
    if TELEGRAM_OK:
        save_cache(cache)
    else:
        save_cache(cache_prima)  # invio fallito: non segno i voli come inviati, riproviamo alla prossima
        print("Invio Telegram fallito: la cache non segna questi voli come inviati.", file=sys.stderr)

    chiamate = STATS["dirette"] + STATS["scraperapi"]
    print(f"Fatto: {len(all_trips)} a/r e {len(all_oneways)} solo andata nel budget, "
          f"{len(new_trips) + len(new_oneways)} notificati.")
    print(f"Chiamate: {STATS['dirette']} dirette (gratis), {STATS['scraperapi']} via ScraperAPI, {STATS['fallite']} fallite.")

    # Se non e' andata a buon fine nessuna chiamata, qualcosa non va: meglio saperlo
    if not TELEGRAM_OK:
        sys.exit(1)  # l'esecuzione su GitHub diventa rossa: si vede subito che qualcosa non va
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
