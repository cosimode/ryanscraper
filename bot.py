import os
import sys
import json
import datetime
import requests

# Configurazione parametri globali da variabili d'ambiente
TOKEN = os.environ.get("8944688951:AAG0L-cIN2F5axb53Dm7sEvhuv3hpEKbpMs")
CHAT_ID = os.environ.get("250383318")
SOGLIA_PREZZO = float(os.environ.get("SOGLIA_PREZZO", "30.0"))

# Tratte da monitorare (Configurazione d'esempio: Milano Bergamo a Valencia)
ORIGIN = "BGY"
DESTINATION = "VLC"

CACHE_FILE = "flight_cache.json"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "application/json"
}

def send_telegram_message(text: str):
    """Invia un messaggio formattato in HTML tramite l'API Telegram bot."""
    if not TOKEN or not CHAT_ID:
        print("Errore: Credenziali Telegram non configurate nell'ambiente.")
        return
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true"
    }
    try:
        response = requests.post(url, json=payload, timeout=10)
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        print(f"Errore invio Telegram: {e}", file=sys.stderr)

def load_cache() -> dict:
    """Carica la cache dei voli locale dal file JSON."""
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except json.JSONDecodeError:
            print("Cache corrotta o vuota. Inizializzazione nuova cache.")
            return {}
    return {}

def save_cache(cache: dict):
    """Salva lo stato attuale della cache su file JSON."""
    try:
        with open(CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump(cache, f, indent=4, ensure_ascii=False)
    except IOError as e:
        print(f"Errore scrittura cache: {e}", file=sys.stderr)

def fetch_ryanair_fares(origin: str, destination: str, out_date_from: str, out_date_to: str) -> list:
    """Interroga l'API interna Fare Finder di Ryanair."""
    url = "https://api.ryanair.com/farefinder/3/roundTripFares"
    params = {
        "departureAirportIataCode": origin,
        "arrivalAirportIataCode": destination,
        "outboundDepartureDateFrom": out_date_from,
        "outboundDepartureDateTo": out_date_to,
        "inboundDepartureDateFrom": out_date_from,
        "inboundDepartureDateTo": out_date_to,
        "durationFrom": "1",
        "durationTo": "7",
        "language": "it",
        "market": "it"
    }

    # Nota: Fare Finder richiede parametri roundTrip, ma estrarremo i segmenti di andata
    response = requests.get(url, params=params, headers=HEADERS, timeout=15)
    response.raise_for_status()
    return response.json().get("fares", [])

def main():
    try:
        today = datetime.date.today()
        date_from = (today + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        date_to = (today + datetime.timedelta(days=90)).strftime("%Y-%m-%d")

        print(f"Esecuzione scraping Ryanair da {date_from} a {date_to}")
        fares = fetch_ryanair_fares(ORIGIN, DESTINATION, date_from, date_to)

        cache = load_cache()
        cache_updated = False

        for item in fares:
            outbound = item.get("outbound", {})
            price_info = outbound.get("price", {})
            price = float(price_info.get("value", float('inf')))

            if price >= SOGLIA_PREZZO:
                continue

            departure_date_str = outbound.get("departureDate") # Formato: YYYY-MM-DDTHH:MM:SS
            flight_number = outbound.get("flightNumber")

            if not departure_date_str or not flight_number:
                continue

            # Generazione chiave univoca per la gestione dello stato
            flight_id = f"{flight_number}_{departure_date_str.split('T')[0]}"

            cached_price = cache.get(flight_id)

            # Condizioni per l'invio della notifica
            should_notify = False
            is_price_drop = False

            if cached_price is None:
                should_notify = True
            elif price < cached_price:
                should_notify = True
                is_price_drop = True

            if should_notify:
                dt = datetime.datetime.fromisoformat(departure_date_str)
                formatted_date = dt.strftime("%d/%m/%Y alle %H:%M")

                # Costruzione del Deep Link Ryanair per la prenotazione diretta
                deep_link = f"https://www.ryanair.com/it/it/trip/v2/flights?homeAirport={ORIGIN}&toAirport={DESTINATION}&outboundDate={dt.strftime('%Y-%m-%d')}&isReturn=false&tpAdults=1"

                status_tag = "🚨 <b>RIBASSO PREZZO!</b>" if is_price_drop else "✈️ <b>NUOVA OFFERTA TROVATA!</b>"
                old_price_str = f" (Precedente: {cached_price}€)" if is_price_drop else ""

                message = (
                    f"{status_tag}\n\n"
                    f"<b>Tratta:</b> {ORIGIN} → {DESTINATION}\n"
                    f"<b>Volo:</b> {flight_number}\n"
                    f"<b>Partenza:</b> {formatted_date}\n"
                    f"<b>Prezzo Attuale:</b> {price}€{old_price_str}\n\n"
                    f"👉 <a href='{deep_link}'>Prenota direttamente su Ryanair</a>"
                )

                send_telegram_message(message)
                cache[flight_id] = price
                cache_updated = True

        if cache_updated:
            save_cache(cache)
            print("Cache aggiornata salvata con successo.")
        else:
            print("Nessuna nuova variazione di prezzo rilevata sotto la soglia.")

    except Exception as e:
        error_message = f"⚠️ <b>ERRORE CRITICO DI RUNTIME:</b>\n<code>{str(e)}</code>"
        print(f"Errore critico: {e}", file=sys.stderr)
        send_telegram_message(error_message)

if __name__ == "__main__":
    main()