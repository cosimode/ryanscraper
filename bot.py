import os
import sys
import json
import datetime
from urllib.parse import urlencode
# Usiamo requests standard: ScraperAPI gestisce lui il fingerprint/TLS e l'IP
import requests

# Configurazione parametri globali da variabili d'ambiente
TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

# SOGLIA_PREZZO ora rappresenta il BUDGET TOTALE andata+ritorno, non più solo l'andata
_soglia_raw = os.environ.get("SOGLIA_PREZZO", "").strip()
BUDGET_TOTALE = float(_soglia_raw) if _soglia_raw else 70.0

# Finestra di ricerca del ritorno rispetto alla data di andata
_giorni_min_raw = os.environ.get("GIORNI_RITORNO_MIN", "").strip()
GIORNI_RITORNO_MIN = int(_giorni_min_raw) if _giorni_min_raw else 3

_giorni_max_raw = os.environ.get("GIORNI_RITORNO_MAX", "").strip()
GIORNI_RITORNO_MAX = int(_giorni_max_raw) if _giorni_max_raw else 5

# Quanti candidati di andata (i più economici) controllare per il ritorno, per città, ad ogni run.
# Ogni candidato costa 1 chiamata API aggiuntiva: tenerlo basso per restare nel piano gratuito ScraperAPI.
_max_candidati_raw = os.environ.get("MAX_CANDIDATI_ANDATA", "").strip()
MAX_CANDIDATI_ANDATA = int(_max_candidati_raw) if _max_candidati_raw else 5

SCRAPERAPI_KEY = os.environ.get("SCRAPERAPI_KEY")

TUTTE_LE_ORIGINI = {"BDS": "Brindisi", "BRI": "Bari"}  # codice IATA -> nome città

_filtro_raw = os.environ.get("FILTRO_ORIGINE", "tutte").strip().lower()
if _filtro_raw == "brindisi":
    ORIGINS = ["BDS"]
elif _filtro_raw == "bari":
    ORIGINS = ["BRI"]
else:
    ORIGINS = ["BDS", "BRI"]

CACHE_FILE = "flight_cache.json"


def send_telegram_message(text: str):
    if not TOKEN or not CHAT_ID:
        print("Errore: Credenziali Telegram non configurate.")
        return
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    try:
        response = requests.post(url, json=payload, timeout=10)
        response.raise_for_status()
    except Exception as e:
        print(f"Errore invio Telegram: {e}", file=sys.stderr)


def send_telegram_digest(entries: list):
    """Invia i round-trip trovati come digest unico, ordinato per prezzo totale,
    spezzando in più messaggi se supera il limite di 4096 caratteri di Telegram."""
    if not entries:
        return

    TELEGRAM_LIMIT = 4000  # margine di sicurezza sotto il limite reale di 4096

    origini_nomi = " e ".join(TUTTE_LE_ORIGINI[o] for o in ORIGINS)
    header = (
        f"✈️ <b>ANDATA+RITORNO TROVATI ({len(entries)})</b>\n"
        f"Da {origini_nomi}, ritorno {GIORNI_RITORNO_MIN}-{GIORNI_RITORNO_MAX} giorni dopo, "
        f"totale ≤ {BUDGET_TOTALE}€\n\n"
    )

    blocks = []
    current_block = header
    for entry in entries:
        tag = "🚨" if entry["is_price_drop"] else "🆕"
        old_price_str = f" (era {entry['cached_total']}€)" if entry["is_price_drop"] else ""

        line = (
            f"{tag} <b>{entry['origin']} → {entry['dest_name']} ({entry['dest_code']})</b>\n"
            f"🛫 Andata: {entry['outbound_date_fmt']} ore {entry['outbound_time']} — {entry['outbound_price']}€\n"
            f"🛬 Ritorno: {entry['inbound_date_fmt']} ore {entry['inbound_time']} — {entry['inbound_price']}€\n"
            f"💰 <b>Totale: {entry['total_price']}€</b>{old_price_str}\n"
            f"👉 <a href='{entry['deep_link']}'>Vedi su Ryanair</a>\n\n"
        )

        if len(current_block) + len(line) > TELEGRAM_LIMIT:
            blocks.append(current_block)
            current_block = line
        else:
            current_block += line

    blocks.append(current_block)

    for block in blocks:
        send_telegram_message(block)


def load_cache() -> dict:
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except json.JSONDecodeError:
            return {}
    return {}


def save_cache(cache: dict):
    try:
        with open(CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump(cache, f, indent=4, ensure_ascii=False)
    except IOError as e:
        print(f"Errore scrittura cache: {e}", file=sys.stderr)


def fetch_fares(origin: str, date_from: str, date_to: str, destination: str = None, price_cap: float = None) -> list:
    """Interroga l'API Fare Finder v3 passando attraverso ScraperAPI
    per bypassare il blocco IP di Cloudflare sui runner GitHub Actions.
    Se 'destination' è None, cerca verso qualsiasi destinazione.
    Se 'price_cap' è None, usa BUDGET_TOTALE come tetto massimo."""
    if not SCRAPERAPI_KEY:
        raise RuntimeError("SCRAPERAPI_KEY non configurata nelle variabili d'ambiente/secrets.")

    cap = price_cap if price_cap is not None else BUDGET_TOTALE
    if cap <= 0:
        return []  # non ha senso interrogare l'API con budget residuo nullo o negativo

    target_url = "https://services-api.ryanair.com/farfnd/3/oneWayFares"
    target_params = {
        "market": "it-it",
        "departureAirportIataCode": origin,
        "language": "it",
        "limit": 100,
        "offset": 0,
        "outboundDepartureDateFrom": date_from,
        "outboundDepartureDateTo": date_to,
        "priceValueTo": int(cap) + 1  # +1 per includere prezzi con centesimi appena sotto il cap intero
    }
    if destination:
        target_params["arrivalAirportIataCode"] = destination

    full_target_url = f"{target_url}?{urlencode(target_params)}"

    scraperapi_params = {
        "api_key": SCRAPERAPI_KEY,
        "url": full_target_url,
    }

    response = requests.get(
        "https://api.scraperapi.com/",
        params=scraperapi_params,
        timeout=60  # ScraperAPI può impiegare più tempo del solito, essendoci un hop in mezzo
    )
    response.raise_for_status()
    return response.json().get("fares", [])


def parse_outbound_item(item: dict) -> dict:
    """Estrae i campi rilevanti da un elemento della risposta oneWayFares."""
    outbound = item.get("outbound", {})
    price_info = outbound.get("price", {})
    price = float(price_info.get("value", float('inf')))

    arrival_airport = outbound.get("arrivalAirport", {})
    dest_code = arrival_airport.get("iataCode", "N/D")
    dest_name = arrival_airport.get("name") or arrival_airport.get("city", {}).get("name") or dest_code

    departure_time_str = outbound.get("departureDate")
    departure_date_str = departure_time_str.split("T")[0]
    departure_time_only = departure_time_str.split("T")[1][:5]

    return {
        "price": price,
        "dest_code": dest_code,
        "dest_name": dest_name,
        "date_str": departure_date_str,
        "time_str": departure_time_only,
    }


def main():
    try:
        today = datetime.date.today()
        date_from = (today + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        date_to = (today + datetime.timedelta(days=90)).strftime("%Y-%m-%d")

        print(f"Esecuzione scraping Ryanair (round-trip) da {date_from} a {date_to}")
        print(f"Budget totale: {BUDGET_TOTALE}€ | Ritorno tra {GIORNI_RITORNO_MIN}-{GIORNI_RITORNO_MAX} giorni | "
              f"Max candidati andata per città: {MAX_CANDIDATI_ANDATA}")

        cache = load_cache()
        cache_updated = False
        found_flights = []

        # --- 1. PULIZIA VOLI PASSATI ---
        # La chiave cache ora è origine_destinazione_dataAndata_dataRitorno: controlliamo la data di andata (indice 2)
        vivi_in_cache = {}
        for flight_id, total_price in cache.items():
            try:
                parti = flight_id.split("_")
                data_andata_str = parti[2]
                if datetime.date.fromisoformat(data_andata_str) >= today:
                    vivi_in_cache[flight_id] = total_price
                else:
                    cache_updated = True  # rilevata roba vecchia da scartare
            except Exception:
                pass
        cache = vivi_in_cache
        # --------------------------------

        for origin in ORIGINS:
            print(f"Ricerca voli di andata da {origin}...")
            try:
                outbound_fares = fetch_fares(origin, date_from, date_to, price_cap=BUDGET_TOTALE)
            except Exception as e:
                print(f"Errore nel recupero voli di andata da {origin}: {e}", file=sys.stderr)
                continue

            candidati = [parse_outbound_item(item) for item in outbound_fares]
            candidati.sort(key=lambda c: c["price"])
            candidati = candidati[:MAX_CANDIDATI_ANDATA]

            print(f"  {len(outbound_fares)} andate trovate sotto budget, controllo ritorno per i {len(candidati)} più economici...")

            for cand in candidati:
                print(f"    Candidato: {origin} → {cand['dest_code']} ({cand['dest_name']}) il {cand['date_str']} — andata {cand['price']}€")

                budget_residuo = BUDGET_TOTALE - cand["price"]
                if budget_residuo <= 0:
                    print(f"      -> Scartato: andata da sola già >= budget totale ({BUDGET_TOTALE}€)")
                    continue

                dep_date = datetime.date.fromisoformat(cand["date_str"])
                ritorno_da = (dep_date + datetime.timedelta(days=GIORNI_RITORNO_MIN)).strftime("%Y-%m-%d")
                ritorno_a = (dep_date + datetime.timedelta(days=GIORNI_RITORNO_MAX)).strftime("%Y-%m-%d")

                try:
                    return_fares = fetch_fares(
                        cand["dest_code"], ritorno_da, ritorno_a,
                        destination=origin, price_cap=budget_residuo
                    )
                except Exception as e:
                    print(f"      -> Errore nel recupero ritorno {cand['dest_code']}->{origin}: {e}", file=sys.stderr)
                    continue

                if not return_fares:
                    print(f"      -> Nessun ritorno trovato tra {ritorno_da} e {ritorno_a} sotto {budget_residuo:.2f}€ residui")
                    continue

                ritorni_parsati = [parse_outbound_item(item) for item in return_fares]
                ritorno_migliore = min(ritorni_parsati, key=lambda r: r["price"])

                total_price = round(cand["price"] + ritorno_migliore["price"], 2)
                print(f"      -> Miglior ritorno: {ritorno_migliore['date_str']} a {ritorno_migliore['price']}€ | Totale: {total_price}€")

                if total_price > BUDGET_TOTALE:
                    print(f"      -> Scartato: totale {total_price}€ supera il budget di {BUDGET_TOTALE}€")
                    continue

                flight_id = f"{origin}_{cand['dest_code']}_{cand['date_str']}_{ritorno_migliore['date_str']}"
                cached_total = cache.get(flight_id)

                should_notify = False
                is_price_drop = False

                if cached_total is None:
                    should_notify = True
                elif total_price < cached_total:
                    should_notify = True
                    is_price_drop = True
                elif total_price > cached_total:
                    # Prezzo salito: aggiorna la cache in silenzio senza notificare
                    cache[flight_id] = total_price
                    cache_updated = True

                if should_notify:
                    outbound_date_fmt = dep_date.strftime("%d/%m/%Y")
                    inbound_date = datetime.date.fromisoformat(ritorno_migliore["date_str"])
                    inbound_date_fmt = inbound_date.strftime("%d/%m/%Y")

                    deep_link = (
                        f"https://www.ryanair.com/it/it/trip/flights/select?"
                        f"adults=1&teens=0&children=0&infants=0"
                        f"&dateOut={cand['date_str']}&dateIn={ritorno_migliore['date_str']}"
                        f"&isConnectedFlight=false&discount=0&promoCode="
                        f"&isReturn=true&originIata={origin}&destinationIata={cand['dest_code']}"
                    )

                    found_flights.append({
                        "origin": origin,
                        "dest_code": cand["dest_code"],
                        "dest_name": cand["dest_name"],
                        "outbound_date_fmt": outbound_date_fmt,
                        "outbound_time": cand["time_str"],
                        "outbound_price": cand["price"],
                        "inbound_date_fmt": inbound_date_fmt,
                        "inbound_time": ritorno_migliore["time_str"],
                        "inbound_price": ritorno_migliore["price"],
                        "total_price": total_price,
                        "is_price_drop": is_price_drop,
                        "cached_total": cached_total,
                        "deep_link": deep_link,
                    })

                    cache[flight_id] = total_price
                    cache_updated = True

        # Ordina per prezzo totale crescente prima di inviare il digest
        found_flights.sort(key=lambda f: f["total_price"])
        send_telegram_digest(found_flights)

        if cache_updated:
            save_cache(cache)
            print(f"Cache aggiornata e ripulita. {len(found_flights)} combinazioni andata+ritorno notificate.")
        else:
            print("Nessuna variazione rilevata nella cache.")

    except Exception as e:
        error_message = f"⚠️ <b>ERRORE CRITICO DI RUNTIME:</b>\n<code>{str(e)}</code>"
        print(f"Errore critico: {e}", file=sys.stderr)
        send_telegram_message(error_message)


if __name__ == "__main__":
    main()