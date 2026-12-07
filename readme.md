# RyanScraper

Un bot che cerca da solo i voli Ryanair economici in partenza da **Bari** e **Brindisi** e manda le occasioni su **Telegram**. Gira gratis su GitHub Actions ogni due giorni e avvisa solo quando trova un volo nuovo o un volo il cui prezzo è sceso.

## Cosa cerca

- **Andata e ritorno** verso qualsiasi destinazione Ryanair, con una permanenza di 3-5 giorni, entro un budget di **50 €** per l'Italia e **100 €** per l'estero.
- **Sola andata all'estero** sotto i **15 €**, per le destinazioni senza un ritorno nel budget.
- Nei prossimi **3 mesi**, divisi in finestre di 30 giorni, così per ogni destinazione escono più date.

## Come funziona

```
GitHub Actions (ogni 2 giorni)
   └─ bot.py
        ├─ API fare finder di Ryanair ── roundTripFares (a/r più economico per ogni destinazione)
        │                             └─ oneWayFares   (sole andate sotto soglia)
        ├─ filtri: durata, budget Italia/estero
        ├─ flight_cache.json ── notifica solo voli nuovi o calati di prezzo, scarta quelli passati
        └─ Telegram ── messaggi divisi in blocchi sotto il limite di 4.096 caratteri
```

Alcune scelte:

- **Una chiamata per destinazione non serve.** L'endpoint `roundTripFares` restituisce in una sola risposta il volo andata+ritorno più economico verso *ogni* destinazione, con il vincolo sulla durata. Per due aeroporti e tre mesi bastano 8 chiamate a esecuzione.
- **Prima diretta, poi proxy.** Ogni richiesta prova prima a contattare Ryanair direttamente, gratis. Solo se viene bloccata passa da [ScraperAPI](https://www.scraperapi.com/), così i crediti si consumano solo quando servono. A fine esecuzione il log mostra quante chiamate sono andate in ciascun modo.
- **Doppio controllo.** Durata e budget vengono verificati anche nel codice, perché l'API a volte restituisce combinazioni fuori dai parametri.
- **Allarme.** Se tutte le richieste falliscono (Ryanair blocca e i crediti sono finiti), il bot lo segnala su Telegram invece di restare in silenzio.
- **Cache nel repository.** `flight_cache.json` viene aggiornato e salvato da GitHub Actions a ogni esecuzione.

## Configurazione

Tutto si regola con variabili d'ambiente (in locale, oppure nei *Secrets* di GitHub):

| Variabile | Obbligatoria | Descrizione | Default |
| --- | :---: | --- | --- |
| `TELEGRAM_TOKEN` | sì | Token del bot Telegram (da [@BotFather](https://t.me/BotFather)) | |
| `TELEGRAM_CHAT_ID` | sì | ID della chat che riceve i messaggi | |
| `SCRAPERAPI_KEY` | no | Chiave ScraperAPI, usata solo se Ryanair blocca le chiamate dirette | |
| `BUDGET_ITALIA` | no | Massimo per andata+ritorno in Italia | `50` |
| `BUDGET_ESTERO` | no | Massimo per andata+ritorno all'estero | `100` |
| `SOGLIA_ANDATA_ESTERO` | no | Massimo per la sola andata all'estero | `15` |
| `GIORNI_RITORNO_MIN` / `GIORNI_RITORNO_MAX` | no | Durata del soggiorno in giorni | `3` / `5` |
| `MESI_AVANTI` | no | Quante finestre di 30 giorni esplorare | `3` |
| `FILTRO_ORIGINE` | no | `bari`, `brindisi` o `tutte` | `tutte` |

## Avvio in locale

```bash
python -m venv .venv
.venv\Scripts\activate          # su macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python bot.py
```

Senza le variabili di Telegram il bot stampa i messaggi nel terminale invece di inviarli: comodo per le prove.

## Su GitHub Actions

1. In *Settings → Secrets and variables → Actions* aggiungi `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` e, se serve, `SCRAPERAPI_KEY`.
2. Il workflow `.github/workflows/main.yml` parte ogni due giorni alle 8:00 UTC. Dalla scheda *Actions* si può lanciare anche a mano, scegliendo l'aeroporto.

Progetto di [Cosimo De Pasquale](https://github.com/cosimode).
