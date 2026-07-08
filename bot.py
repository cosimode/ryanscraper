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
_soglia_raw = os.environ.get("SOGLIA_PREZZO", "").strip()
SOGLIA_PREZZO = float(_soglia_raw) if _soglia_raw else 30.0
SCRAPERAPI_KEY = os.environ.get("SCRAPERAPI_KEY")

ORIGINS = ["BDS", "BRI"]  # Brindisi, Bari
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

def fetch_fares(origin: str, date_from: str, date_to: str) -> list:
    """Interroga l'API Fare Finder v3 passando attraverso ScraperAPI
    per bypassare il blocco IP di Cloudflare sui runner GitHub Actions.
    Non specifica arrivalAirportIataCode: restituisce voli verso qualsiasi destinazione."""
    if not SCRAPERAPI_KEY:
        raise RuntimeError("SCRAPERAPI_KEY non configurata nelle variabili d'ambiente/secrets.")

    target_url = "https://services-api.ryanair.com/farfinder/3/oneWayFares"
    target_params = {
        "market": "it-it",
        "departureAirportIataCode": origin,
        "language": "it",
        "limit": 100,
        "offset": 0,
        "outboundDepartureDateFrom": date_from,
        "outboundDepartureDateTo": date_to,
        "priceValueTo": int(SOGLIA_PREZZO)
    }

    # Costruiamo l'URL completo del target, che passiamo come parametro a ScraperAPI
    full_target_url = f"{target_url}?{urlencode(target_params)}"

    scraperapi_params = {
        "api_key": SCRAPERAPI_KEY,
        "url": full_target_url,
        "premium": "true",  # Usa proxy residenziali/premium, più efficaci contro Cloudflare
    }

    response = requests.get(
        "https://api.scraperapi.com/",
        params=scraperapi_params,
        timeout=60  # ScraperAPI può impiegare più tempo del solito, essendoci un hop in mezzo
    )
    response.raise_for_status()
    return response.json().get("outboundFares", [])

def main():
    try:
        today = datetime.date.today()
        date_from = (today + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        date_to = (today + datetime.timedelta(days=90)).strftime("%Y-%m-%d")

        print(f"Esecuzione scraping Ryanair da {date_from} a {date_to}")

        cache = load_cache()
        cache_updated = False

        for origin in ORIGINS:
            print(f"Ricerca voli da {origin}...")
            try:
                fares = fetch_fares(origin, date_from, date_to)
            except Exception as e:
                print(f"Errore nel recupero voli da {origin}: {e}", file=sys.stderr)
                continue

            for item in fares:
                flight_info = item.get("flight", {})
                price = float(flight_info.get("price", {}).get("value", float('inf')))

                if price >= SOGLIA_PREZZO:
                    continue

                # Estrazione dati destinazione (con fallback se il campo manca/cambia)
                arrival_airport = item.get("arrivalAirport", {})
                dest_code = arrival_airport.get("iataCode", "N/D")
                dest_name = arrival_airport.get("name") or arrival_airport.get("city", {}).get("name") or dest_code

                departure_time_str = flight_info.get("departureDate")
                departure_date_str = departure_time_str.split("T")[0]
                dep_date = datetime.date.fromisoformat(departure_date_str)

                flight_id = f"{origin}_{dest_code}_{departure_date_str}"
                cached_price = cache.get(flight_id)

                should_notify = False
                is_price_drop = False

                if cached_price is None:
                    should_notify = True
                elif price < cached_price:
                    should_notify = True
                    is_price_drop = True

                if should_notify:
                    formatted_date = dep_date.strftime("%d/%m/%Y")
                    time_str = departure_time_str.split("T")[1][:5]
                    deep_link = f"https://www.ryanair.com/it/it/trip/v2/flights?homeAirport={origin}&toAirport={dest_code}&outboundDate={departure_date_str}&isReturn=false&tpAdults=1"

                    status_tag = "🚨 <b>RIBASSO PREZZO!</b>" if is_price_drop else "✈️ <b>NUOVA OFFERTA TROVATA!</b>"
                    old_price_str = f" (Precedente: {cached_price}€)" if is_price_drop else ""

                    message = (
                        f"{status_tag}\n\n"
                        f"<b>Tratta:</b> {origin} → {dest_name} ({dest_code})\n"
                        f"<b>Data Partenza:</b> {formatted_date} ore {time_str}\n"
                        f"<b>Prezzo Tariffa Base:</b> {price}€{old_price_str}\n\n"
                        f"👉 <a href='{deep_link}'>Visualizza voli su Ryanair</a>"
                    )

                    send_telegram_message(message)
                    cache[flight_id] = price
                    cache_updated = True

        if cache_updated:
            save_cache(cache)
            print("Cache aggiornata salvata con successo.")
        else:
            print("Nessun nuovo volo sotto la soglia o variazione di prezzo rilevata.")

    except Exception as e:
        error_message = f"⚠️ <b>ERRORE CRITICO DI RUNTIME:</b>\n<code>{str(e)}</code>"
        print(f"Errore critico: {e}", file=sys.stderr)
        send_telegram_message(error_message)

if __name__ == "__main__":
    main()