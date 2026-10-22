# ✈️ RyanScraper - Telegram Flight Tracker

Un bot in Python progettato per automatizzare la ricerca di voli Ryanair a basso costo e inviare notifiche direttamente su Telegram. Ottimizzato per l'esecuzione serverless (es. GitHub Actions) e dotato di un sistema intelligente di caching e gestione del budget.

## 🌟 Funzionalità Principali

- **Ricerca Round-Trip Intelligente:** Trova combinazioni di andata e ritorno entro un range di giorni prestabilito.
- **Budget Differenziato:** Applica automaticamente limiti di spesa diversi a seconda della destinazione (es. Max 50€ per i voli in Italia, Max 100€ per l'estero).
- **Fallback "Solo Andata" (One-Way Alert):** Se non esiste un ritorno economico, il bot salva e notifica comunque i voli di andata per l'estero super-scontati (≤ 15€).
- **Smart Caching:** Ricorda i voli già notificati salvandoli in `flight_cache.json` e avvisa nuovamente solo in caso di *price drop* (abbassamento del prezzo).
- **Bypass Antibot:** Integrazione nativa con **ScraperAPI** per aggirare i blocchi IP di Cloudflare durante l'esecuzione su datacenter (come GitHub Actions).
- **Ottimizzazione Chiamate API:** Raggruppa i voli per destinazione, minimizzando il consumo dei crediti mensili di ScraperAPI.

## 🛠️ Prerequisiti

Per far funzionare il progetto, hai bisogno di:
1. **Python 3.8+**
2. Le librerie Python indicate nel file `requirements.txt` (principalmente `requests`).
3. Un bot Telegram (creato tramite [@BotFather](https://t.me/BotFather)) e il relativo Token.
4. L'ID della chat Telegram dove vuoi ricevere le notifiche (recuperabile tramite [@getidsbot](https://t.me/getidsbot)).
5. Una API Key gratuita di [ScraperAPI](https://www.scraperapi.com/).

## ⚙️ Variabili d'Ambiente (Configurazione)

Il comportamento dello script è gestito interamente tramite variabili d'ambiente (da impostare localmente o nei **Secrets** di GitHub):

| Variabile | Obbligatoria | Descrizione | Default |
| :--- | :---: | :--- | :--- |
| `TELEGRAM_TOKEN` | ✅ | Il token del tuo bot Telegram. | - |
| `TELEGRAM_CHAT_ID` | ✅ | L'ID numerico della chat Telegram. | - |
| `SCRAPERAPI_KEY` | ✅ | La tua chiave ScraperAPI. | - |
| `SOGLIA_PREZZO` | ❌ | Budget totale di fallback. (Superato dalla logica interna 50€/100€). | `70.0` |
| `GIORNI_RITORNO_MIN` | ❌ | Numero minimo di giorni di permanenza. | `3` |
| `GIORNI_RITORNO_MAX` | ❌ | Numero massimo di giorni di permanenza. | `5` |
| `MAX_CANDIDATI_ANDATA` | ❌ | Numero di voli di andata da indagare per il ritorno. | `5` |
| `FILTRO_ORIGINE` | ❌ | Filtra per aeroporto di partenza (`brindisi`, `bari` o `tutte`). | `tutte` |

## 🚀 Installazione ed Esecuzione Locale

1. **Clona il repository:**
   ```bash
   git clone https://github.com/cosimode/ryanscraper.git
   cd ryanscraper
   ```

2. **Crea un ambiente virtuale e installa le dipendenze:**
   ```bash
   python -m venv .venv
   # Su Windows: .venv\Scripts\activate
   # Su macOS/Linux: source .venv/bin/activate
   pip install -r requirements.txt
   ```

3. **Imposta le credenziali ed esegui:**
   Esporta le variabili d'ambiente necessarie (o inseriscile temporaneamente nel codice per il debug) e avvia lo script:
   ```bash
   python bot.py
   ```

## ☁️ Deploy su GitHub Actions

Il progetto è pensato per girare in modo totalmente automatizzato.

1. Vai nella sezione **Settings > Secrets and variables > Actions** del tuo repository GitHub.
2. Aggiungi `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` e `SCRAPERAPI_KEY` come *Repository secrets*.
3. Il workflow (definito in `.github/workflows/main.yml`) si occuperà di eseguire lo script con la frequenza impostata (si consiglia un'esecuzione a giorni alterni tramite cron per non esaurire i crediti gratuiti).