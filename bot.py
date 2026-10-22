import os
import sys
import json
import datetime
from urllib.parse import urlencode
import requests

# Configurazione parametri globali da variabili d'ambiente
TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

# Budget
BUDGET_ITALIA = 50.0
BUDGET_ESTERO = 100.0
SOGLIA_ANDATA_ESTERO = 15.0  # Nuova soglia per notificare solo andata estero

AEROPORTI_ITALIANI = {
    "AHO", "AOI", "BDS", "BGY", "BLQ", "BRI", "CAG", "CIA", "CRV",
    "CTA", "CUF", "FCO", "FLR", "GOA", "LMP", "MXP", "NAP", "OLB",
    "PEG", "PMO", "PNL", "PSA", "PSR", "REG", "SUF", "TRN", "TRS",
    "TSF", "VCE", "VRN"
}

_giorni_min_raw = os.environ.get("GIORNI_RITORNO_MIN", "").strip()
GIORNI_RITORNO_MIN = int(_giorni_min_raw) if _giorni_min_raw else 3

_giorni_max_raw = os.environ.get("GIORNI_RITORNO_MAX", "").strip()
GIORNI_RITORNO_MAX = int(_giorni_max_raw) if _giorni_max_raw else 5

_max_candidati_raw = os.environ.get("MAX_CANDIDATI_ANDATA", "").strip()
MAX_CANDIDATI_ANDATA = int(_max_candidati_raw) if _max_candidati_raw else 5

SCRAPERAPI_KEY = os.environ.get("SCRAPERAPI_KEY")

TUTTE_LE_ORIGINI = {"BDS": "Brindisi", "BRI": "Bari"}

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
    if not entries:
        return

    TELEGRAM_LIMIT = 4000
    origini_nomi = " e ".join(TUTTE_LE_ORIGINI[o] for o in ORIGINS)
    header = (
        f"✈️ <b>ANDATA+RITORNO TROVATI ({len(entries)})</b>\n"
        f"Da {origini_nomi}, ritorno {GIORNI_RITORNO_MIN}-{GIORNI_RITORNO_MAX} giorni dopo\n"
        f"<i>Budget: ≤ {BUDGET_ITALIA}€ (Italia) | ≤ {BUDGET_ESTERO}€ (Estero)</i>\n\n"
    )

    blocks = []
    current_block = header
    for entry in entries:
        tag = "🚨" if entry["is_price_drop"] else "🆕"
        old_price_str = f" (era {entry['cached_total']}€)" if entry["is_price_drop"] else ""
        tipo_volo = "🇮🇹" if entry["is_italia"] else "🌍"

        line = (
            f"{tag} {tipo_volo} <b>{entry['origin']} → {entry['dest_name']} ({entry['dest_code']})</b>\n"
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


def send_telegram_oneway_digest(entries: list):
    """Invia il digest per i voli esteri di sola andata a basso costo."""
    if not entries:
        return

    TELEGRAM_LIMIT = 4000
    header = (
        f"🔥 <b>OCCASIONI SOLO ANDATA ESTERO (≤ {SOGLIA_ANDATA_ESTERO}€)</b>\n"
        f"Trovati {len(entries)} voli super economici senza un ritorno compatibile col budget.\n\n"
    )

    blocks = []
    current_block = header
    for entry in entries:
        tag = "🚨" if entry["is_price_drop"] else "🔥"
        old_price_str = f" (era {entry['cached_price']}€)" if entry["is_price_drop"] else ""

        line = (
            f"{tag} 🌍 <b>{entry['origin']} → {entry['dest_name']} ({entry['dest_code']})</b>\n"
            f"🛫 Andata: {entry['date_fmt']} ore {entry['time_str']}\n"
            f"💰 <b>Prezzo: {entry['price']}€</b>{old_price_str}\n"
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


def fetch_fares(origin: str, date_from: str, date_to: str, destination: str = None, price_cap: float = 100.0) -> list:
    if not SCRAPERAPI_KEY:
        raise RuntimeError("SCRAPERAPI_KEY non configurata nelle variabili d'ambiente/secrets.")

    if price_cap <= 0:
        return []

    target_url = "https://services-api.ryanair.com/farfnd/3/oneWayFares"
    target_params = {
        "market": "it-it",
        "departureAirportIataCode": origin,
        "language": "it",
        "limit": 100,
        "offset": 0,
        "outboundDepartureDateFrom": date_from,
        "outboundDepartureDateTo": date_to,
        "priceValueTo": int(price_cap) + 1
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
        timeout=60
    )
    response.raise_for_status()
    return response.json().get("fares", [])


def parse_outbound_item(item: dict) -> dict:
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

        print(f"Esecuzione scraping Ryanair da {date_from} a {date_to}")
        print(
            f"Ritorno tra {GIORNI_RITORNO_MIN}-{GIORNI_RITORNO_MAX} giorni | Max candidati andata: {MAX_CANDIDATI_ANDATA}")

        cache = load_cache()
        cache_updated = False

        found_flights = []
        found_oneway_flights = []

        # --- PULIZIA CACHE AGGIORNATA ---
        vivi_in_cache = {}
        for flight_id, total_price in cache.items():
            try:
                parti = flight_id.split("_")
                # Se è un ONEWAY_orig_dest_data
                if parti[0] == "ONEWAY":
                    data_andata_str = parti[3]
                # Se è un roundtrip orig_dest_dataAndata_dataRitorno
                else:
                    data_andata_str = parti[2]

                if datetime.date.fromisoformat(data_andata_str) >= today:
                    vivi_in_cache[flight_id] = total_price
                else:
                    cache_updated = True
            except Exception:
                pass
        cache = vivi_in_cache

        for origin in ORIGINS:
            print(f"Ricerca voli di andata da {origin}...")
            try:
                outbound_fares = fetch_fares(origin, date_from, date_to, price_cap=BUDGET_ESTERO)
            except Exception as e:
                print(f"Errore nel recupero voli di andata da {origin}: {e}", file=sys.stderr)
                continue

            candidati = [parse_outbound_item(item) for item in outbound_fares]

            candidati_validi = []
            for c in candidati:
                is_ita = c["dest_code"] in AEROPORTI_ITALIANI
                budget_applicabile = BUDGET_ITALIA if is_ita else BUDGET_ESTERO
                if c["price"] < budget_applicabile:
                    candidati_validi.append(c)

            candidati_validi.sort(key=lambda c: c["price"])
            candidati = candidati_validi[:MAX_CANDIDATI_ANDATA]

            print(f"  Trovate andate sotto budget, controllo ritorni per {len(candidati)} candidati...")

            destinazioni_uniche = list(set(cand["dest_code"] for cand in candidati))
            mappa_ritorni = {}

            for dest in destinazioni_uniche:
                budget_destinazione = BUDGET_ITALIA if dest in AEROPORTI_ITALIANI else BUDGET_ESTERO
                try:
                    fares = fetch_fares(dest, date_from, date_to, destination=origin, price_cap=budget_destinazione)
                    mappa_ritorni[dest] = [parse_outbound_item(item) for item in fares]
                except Exception as e:
                    print(f"  -> Errore fetch ritorni da {dest}: {e}", file=sys.stderr)
                    mappa_ritorni[dest] = []

            for cand in candidati:
                print(
                    f"    Candidato: {origin} → {cand['dest_code']} ({cand['dest_name']}) il {cand['date_str']} — andata {cand['price']}€")

                is_italia = cand["dest_code"] in AEROPORTI_ITALIANI
                budget_applicabile = BUDGET_ITALIA if is_italia else BUDGET_ESTERO
                budget_residuo = budget_applicabile - cand["price"]

                dep_date = datetime.date.fromisoformat(cand["date_str"])
                ritorno_da = dep_date + datetime.timedelta(days=GIORNI_RITORNO_MIN)
                ritorno_a = dep_date + datetime.timedelta(days=GIORNI_RITORNO_MAX)

                ritorni_validi = []
                if budget_residuo > 0:
                    for r in mappa_ritorni.get(cand["dest_code"], []):
                        r_date = datetime.date.fromisoformat(r["date_str"])
                        if ritorno_da <= r_date <= ritorno_a and r["price"] <= budget_residuo:
                            ritorni_validi.append(r)

                # Verifica se troviamo un round-trip valido
                valid_roundtrip = False
                if ritorni_validi:
                    ritorno_migliore = min(ritorni_validi, key=lambda r: r["price"])
                    total_price = round(cand["price"] + ritorno_migliore["price"], 2)
                    if total_price <= budget_applicabile:
                        valid_roundtrip = True

                if valid_roundtrip:
                    print(
                        f"      -> Miglior ritorno: {ritorno_migliore['date_str']} a {ritorno_migliore['price']}€ | Totale: {total_price}€")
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
                            "is_italia": is_italia
                        })

                        cache[flight_id] = total_price
                        cache_updated = True

                else:
                    # NIENTE ROUNDTRIP: Controlliamo l'eccezione per l'andata estero super-economica
                    if not is_italia and cand["price"] <= SOGLIA_ANDATA_ESTERO:
                        print(
                            f"      -> Round-trip non trovato, ma andata estero a {cand['price']}€! Salvo come one-way.")
                        flight_id_oneway = f"ONEWAY_{origin}_{cand['dest_code']}_{cand['date_str']}"
                        cached_price = cache.get(flight_id_oneway)

                        should_notify_oneway = False
                        is_price_drop_oneway = False

                        if cached_price is None:
                            should_notify_oneway = True
                        elif cand["price"] < cached_price:
                            should_notify_oneway = True
                            is_price_drop_oneway = True
                        elif cand["price"] > cached_price:
                            cache[flight_id_oneway] = cand["price"]
                            cache_updated = True

                        if should_notify_oneway:
                            outbound_date_fmt = dep_date.strftime("%d/%m/%Y")
                            # Link modificato per selezionare solo l'andata (isReturn=false)
                            deep_link_oneway = (
                                f"https://www.ryanair.com/it/it/trip/flights/select?"
                                f"adults=1&teens=0&children=0&infants=0"
                                f"&dateOut={cand['date_str']}"
                                f"&isConnectedFlight=false&discount=0&promoCode="
                                f"&isReturn=false&originIata={origin}&destinationIata={cand['dest_code']}"
                            )

                            found_oneway_flights.append({
                                "origin": origin,
                                "dest_code": cand["dest_code"],
                                "dest_name": cand["dest_name"],
                                "date_fmt": outbound_date_fmt,
                                "time_str": cand["time_str"],
                                "price": cand["price"],
                                "is_price_drop": is_price_drop_oneway,
                                "cached_price": cached_price,
                                "deep_link": deep_link_oneway
                            })

                            cache[flight_id_oneway] = cand["price"]
                            cache_updated = True
                    else:
                        print(
                            f"      -> Scartato: Niente ritorno e andata ({cand['price']}€) non si qualifica per alert one-way.")

        found_flights.sort(key=lambda f: f["total_price"])
        found_oneway_flights.sort(key=lambda f: f["price"])

        # Invio notifiche separate per mantenere pulito Telegram
        send_telegram_digest(found_flights)
        send_telegram_oneway_digest(found_oneway_flights)

        if cache_updated:
            save_cache(cache)
            print(
                f"Cache aggiornata e ripulita. {len(found_flights)} a/r e {len(found_oneway_flights)} one-way notificati.")
        else:
            print("Nessuna variazione rilevata nella cache.")

    except Exception as e:
        error_message = f"⚠️ <b>ERRORE CRITICO DI RUNTIME:</b>\n<code>{str(e)}</code>"
        print(f"Errore critico: {e}", file=sys.stderr)
        send_telegram_message(error_message)


if __name__ == "__main__":
    main()